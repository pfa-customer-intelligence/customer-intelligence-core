"""Graphe LangGraph du Retention Agent.

charger → évaluer → enregistrer « preparee » → rédiger (LLM) ⇄ valider le texte → contrôles métier
→ « en_attente ». Le moteur T16 choisit et classe ; le LLM ne rédige que du texte, validé par
schéma. Aucun nœud ne décide, n'engage de budget ni ne crée de ticket.
"""

import time
from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from app.agents.retention import store
from app.agents.retention.inputs import real_input
from app.agents.retention.llm import LLMClient, LLMUnavailable
from app.agents.retention.selection import apply_operational_state, recheck, select
from app.agents.retention.text import OUTPUT_SCHEMA, PROMPT_VERSION, ContextLimitExceeded, build_messages, validate_text
from app.appdb import connect_app
from app.core.config import Settings
from app.gold import connect as connect_gold


class AgentLimitReached(Exception):
    """Limite d'exécution atteinte (durée) : arrêt sans action commerciale."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class RetentionState(TypedDict, total=False):
    run_id: str
    source: str
    mode: str
    prepared_by: str
    payload: dict[str, Any] | None
    outcome: str | None
    summary: dict[str, Any]
    pending_drafts: list[dict[str, Any]] | None
    drafts: dict[str, dict[str, Any]]
    skipped: list[dict[str, Any]]
    candidates: dict[str, dict[str, Any]]
    feedback: dict[str, list[str]]
    attempts: dict[str, int]
    validated: list[str]
    checked: list[str]
    held: list[str]
    failures: dict[str, str]
    check_failures: dict[str, list[str]]


@dataclass
class Dependencies:
    settings: Settings
    llm: LLMClient
    deadline: float

    def remaining(self) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise AgentLimitReached("time_limit")
        return left


def build_graph(deps: Dependencies) -> StateGraph:
    settings = deps.settings

    def charger(state: RetentionState) -> dict[str, Any]:
        deps.remaining()
        source = state["source"]
        payload = state.get("payload")
        if state["mode"] == "real":
            with connect_gold(settings) as gold:
                payload = real_input(gold, source)
            if payload is None:
                return {"outcome": "no_eligible", "summary": {"evaluated": 0, "reason": "no_published_batch"}}
        with connect_app(settings) as db:
            operational = store.operational_state(db, source)
        return {"payload": apply_operational_state(payload, operational, real=state["mode"] == "real")}

    def evaluer(state: RetentionState) -> dict[str, Any]:
        deps.remaining()
        payload = state["payload"]
        if not payload["churn"]:
            # Aucun score de churn publié : le moteur n'est pas sollicité, aucun score n'est inventé.
            evaluated = payload.get("published_customers", len({row["customer_key"] for row in payload["clv"]}))
            return {"outcome": "no_eligible", "payload": None, "summary": {
                "evaluated": evaluated, "ineligible": {"count": evaluated, "reasons": {"no_churn_score": evaluated}},
                "detail": "Aucun score de churn publié pour cette source dans app_read.model_metrics."}}
        try:
            result = select(payload)
        except ValueError as exc:
            return {"outcome": "no_eligible", "payload": None,
                    "summary": {"evaluated": 0, "input_refused": str(exc)[:500]}}
        drafts = result.pop("drafts")
        summary = {**result, "batch_id": payload.get("batch_id"), "is_simulated": payload.get("is_simulated")}
        # Le LLM local rédige en quelques secondes par texte : les mieux classées d'abord, les autres au run suivant.
        best = sorted(drafts, key=lambda draft: (-draft["rank_score"], draft["customer_key"]))[:settings.agent_max_proposals]
        summary["eligible"], summary["not_prepared"] = len(drafts), len(drafts) - len(best)
        drafts = sorted(best, key=lambda draft: draft["customer_key"])
        if not drafts:
            return {"outcome": "no_eligible", "payload": None, "summary": summary}
        return {"outcome": "prepared", "payload": None, "summary": summary, "pending_drafts": drafts}

    def enregistrer(state: RetentionState) -> dict[str, Any]:
        deps.remaining()
        owned, skipped = dict(state.get("drafts") or {}), list(state.get("skipped") or [])
        with connect_app(settings) as db:
            for draft in state.get("pending_drafts") or []:
                result = store.record_prepared(db, draft, run_id=state["run_id"], prepared_by=state["prepared_by"])
                if result["outcome"] == "created" or result["run_id"] == state["run_id"]:
                    owned[result["proposal_id"]] = draft
                else:
                    reason = "proposal_in_progress" if result["outcome"] == "blocked" else "prepared_by_other_run"
                    skipped.append({"customer_key": draft["customer_key"], "proposal_id": result["proposal_id"],
                                    "reason": reason})
        return {"drafts": owned, "skipped": skipped, "pending_drafts": None}

    def _pending(state: RetentionState) -> list[str]:
        done = set(state.get("validated") or []) | set(state.get("failures") or {}) | set(state.get("held") or [])
        return [proposal_id for proposal_id in sorted(state.get("drafts") or {}) if proposal_id not in done]

    def rediger(state: RetentionState) -> dict[str, Any]:
        attempts, candidates = dict(state.get("attempts") or {}), {}
        failures, validated, held = dict(state.get("failures") or {}), list(state.get("validated") or []), list(state.get("held") or [])
        with connect_app(settings) as db:
            for proposal_id in _pending(state):
                current = store.get_proposal(db, proposal_id)
                if current["status"] == "en_attente":
                    held.append(proposal_id)
                    continue
                if current["texte_commercial"]:
                    validated.append(proposal_id)
                    continue
                attempts[proposal_id] = attempts.get(proposal_id, 0) + 1
                try:
                    messages = build_messages(state["drafts"][proposal_id], settings.agent_max_context_chars,
                                              (state.get("feedback") or {}).get(proposal_id))
                except ContextLimitExceeded:
                    failures[proposal_id] = "context_limit"
                    store.set_reason(db, proposal_id, "context_limit", "llm_failed", state["run_id"])
                    continue
                try:
                    candidates[proposal_id] = {"raw": deps.llm.chat(messages, OUTPUT_SCHEMA, deps.remaining())}
                except LLMUnavailable as exc:
                    candidates[proposal_id] = {"error": exc.code}
        return {"attempts": attempts, "candidates": candidates, "failures": failures, "validated": validated, "held": held}

    def valider(state: RetentionState) -> dict[str, Any]:
        feedback, failures = dict(state.get("feedback") or {}), dict(state.get("failures") or {})
        validated, attempts = list(state.get("validated") or []), state.get("attempts") or {}
        with connect_app(settings) as db:
            for proposal_id, candidate in (state.get("candidates") or {}).items():
                exhausted = attempts.get(proposal_id, 0) >= settings.agent_max_llm_attempts
                if "error" in candidate:
                    if exhausted:
                        failures[proposal_id] = candidate["error"]
                        store.set_reason(db, proposal_id, candidate["error"], "llm_failed", state["run_id"],
                                         {"attempts": attempts.get(proposal_id)})
                    continue
                text, reasons = validate_text(candidate["raw"], state["drafts"][proposal_id])
                if text is not None:
                    store.set_text(db, proposal_id, justification=text.justification, texte_commercial=text.texte_commercial,
                                   llm_model=deps.llm.model, prompt_version=PROMPT_VERSION, run_id=state["run_id"],
                                   attempts=attempts.get(proposal_id, 0))
                    validated.append(proposal_id)
                    continue
                feedback[proposal_id] = reasons
                store.add_event(db, proposal_id, _version(db, proposal_id), "text_rejected", state["run_id"],
                                {"reasons": reasons, "attempt": attempts.get(proposal_id)})
                if exhausted:
                    failures[proposal_id] = "invalid_llm_output"
                    store.set_reason(db, proposal_id, "invalid_llm_output", "llm_failed", state["run_id"],
                                     {"attempts": attempts.get(proposal_id), "reasons": reasons})
        return {"feedback": feedback, "failures": failures, "validated": validated, "candidates": {}}

    def controler(state: RetentionState) -> dict[str, Any]:
        deps.remaining()
        checked, failures = [], dict(state.get("failures") or {})
        check_failures = dict(state.get("check_failures") or {})
        held = set(state.get("held") or [])
        with connect_app(settings) as db:
            for proposal_id in state.get("validated") or []:
                if proposal_id in held or proposal_id in failures:
                    continue
                reasons = recheck(state["drafts"][proposal_id])
                if reasons:
                    failures[proposal_id], check_failures[proposal_id] = "checks_failed", reasons
                    store.set_reason(db, proposal_id, "checks_failed", "checks_failed", state["run_id"], {"checks": reasons})
                else:
                    store.add_event(db, proposal_id, _version(db, proposal_id), "checks_passed", state["run_id"],
                                    {"checks": ["same_snapshot", "same_rules", "offer_still_eligible", "offer_still_best"]})
                    checked.append(proposal_id)
        return {"checked": checked, "failures": failures, "check_failures": check_failures}

    def mettre_en_attente(state: RetentionState) -> dict[str, Any]:
        held = list(state.get("held") or [])
        with connect_app(settings) as db:
            for proposal_id in state.get("checked") or []:
                if store.put_on_hold(db, proposal_id, state["run_id"]) is not None:
                    held.append(proposal_id)
        return {"held": held, "checked": []}

    graph = StateGraph(RetentionState)
    for name, node in (("charger", charger), ("evaluer", evaluer), ("enregistrer", enregistrer), ("rediger", rediger),
                       ("valider", valider), ("controler", controler), ("mettre_en_attente", mettre_en_attente)):
        graph.add_node(name, node)
    graph.add_edge(START, "charger")
    graph.add_conditional_edges("charger", lambda state: END if state.get("outcome") == "no_eligible" else "evaluer")
    graph.add_conditional_edges("evaluer", lambda state: "enregistrer" if state.get("outcome") == "prepared" else END)
    graph.add_conditional_edges("enregistrer", lambda state: "rediger" if state.get("drafts") else END)
    graph.add_edge("rediger", "valider")
    graph.add_conditional_edges("valider", lambda state: "rediger" if _pending(state) else "controler")
    graph.add_edge("controler", "mettre_en_attente")
    graph.add_edge("mettre_en_attente", END)
    return graph


def _version(db, proposal_id: str) -> int:
    return db.one("SELECT proposal_version FROM retention.proposals WHERE proposal_id=?", (proposal_id,))["proposal_version"]
