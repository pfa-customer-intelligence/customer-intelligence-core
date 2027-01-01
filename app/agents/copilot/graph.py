"""Graphe LangGraph du Copilot : cadrer → (par source) préparer → générer SQL ⇄ valider → exécuter → répondre.

Une question simple sur une source (``direct``) passe de préparer à exécuter : le code écrit la requête et le commentaire.

Chaque source demandée suit sa propre branche, avec sa requête et son résultat : les sources ne sont
jamais jointes, additionnées ni comparées par un total. Le seul outil est la lecture SQL contrôlée.
"""

import logging
import time
from dataclasses import dataclass
from typing import Any, TypedDict

from langgraph.graph import END, START, StateGraph

from sqlglot import exp

from app.agents.copilot import direct
from app.agents.copilot.execution import COUNT_PLANNER, PLANNER, QueryFailed, QueryResult, load_exposure, run_query
from app.agents.copilot.exposure import SOURCE_LABELS, Exposure
from app.agents.copilot.results import chart, context_block
from app.agents.copilot.semantics import Requirement, check_meaning, focus_exposure, mentions_period, requested_scores
from app.agents.copilot.sqlcheck import CheckedSql, SqlRejected, check_sql
from app.agents.copilot.text import (COMMENT_SCHEMA, FRAME_SCHEMA, SQL_SCHEMA, Frame, asks_for_action, comment_messages,
                                     focus_question, frame_messages, mentioned_sources, parse_frame, parse_sql, sql_messages,
                                     validate_comment)
from app.agents.retention.llm import LLMClient, LLMUnavailable
from app.agents.retention.text import ContextLimitExceeded
from app.core.config import Settings

logger = logging.getLogger(__name__)

DEFAULT_CLARIFICATION = "Pouvez-vous préciser la mesure souhaitée (comptage, moyenne, répartition ou évolution) et la période ?"

# Messages stables, écrits par le code, sans chiffre, sans nom de table ni détail technique.
MESSAGES = {
    "refused": "Cette question ne peut pas être traitée dans votre périmètre d'analyse : seules des analyses en lecture "
               "sur les données qui vous sont autorisées sont possibles.",
    "empty": "Aucune ligne ne correspond à cette question pour cette source et cette période.",
    "sql_rejected": "La requête proposée a été refusée par le contrôle de sécurité : aucune donnée n'a été lue.",
    "answer_unverified": "Aucune requête fiable n'a pu être construite pour cette question : aucun résultat n'est affiché. "
                         "Reformulez-la avec une seule mesure et une seule répartition.",
    "indicator_unavailable": "L'indicateur demandé n'est pas publié pour cette source : aucun résultat n'est disponible.",
    "amex_has_no_churn": "AmEx ne contient aucun churn : la donnée publiée est le défaut de paiement à 120 jours, qui n'est pas un départ. "
                         "Aucun résultat n'est affiché ; posez la question sur le défaut de paiement si c'est ce que vous cherchez.",
    "sql_error": "La requête n'a pas pu être exécutée : aucun résultat n'est disponible.",
    "query_timeout": "La requête a dépassé la durée maximale autorisée : aucun résultat n'est disponible.",
    "source_unavailable": "Aucun lot publié n'est disponible pour cette source.",
    "gold_unavailable": "Données indisponibles pour le moment : aucun résultat n'est disponible.",
    "llm_unavailable": "Service LLM local injoignable : aucun résultat n'est disponible.",
    "llm_timeout": "Service LLM local trop lent : aucun résultat n'est disponible.",
    "llm_error": "Réponse du service LLM local inexploitable : aucun résultat n'est disponible.",
    "invalid_llm_output": "Réponse du service LLM local invalide après toutes les tentatives : aucun résultat n'est disponible.",
    "comment_unverifiable": "Commentaire non vérifiable : seul le tableau des résultats est affiché.",
    "comment_unavailable": "Commentaire indisponible (service LLM local) : seul le tableau des résultats est affiché.",
    "context_limit": "Question ou données trop longues pour la limite de contexte : aucun résultat n'est disponible.",
    "comment_context_limit": "Résultat trop long pour être commenté : seul le tableau des résultats est affiché.",
}


class AgentStop(Exception):
    """Arrêt du run (limite, LLM inexploitable au cadrage) : ``code`` stable."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class CopilotState(TypedDict, total=False):
    run_id: str
    question: str
    allowed: list[str]
    outcome: str | None
    message: str | None
    clarification_question: str | None
    sources: list[str]
    period: tuple | None
    pending: list[str]
    sections: list[dict[str, Any]]
    exposure: Exposure | None
    requirement: Requirement | None
    attempts: int
    feedback: list[str]
    candidate: str | None
    checked: CheckedSql | None
    plan: Any
    direct: bool
    query: QueryResult | None
    llm_error: str | None


@dataclass
class Dependencies:
    settings: Settings
    llm: LLMClient
    deadline: float

    def remaining(self) -> float:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise AgentStop("time_limit")
        return left


def _section(source: str, status: str, code: str | None = None, **values: Any) -> dict[str, Any]:
    return {"source": source, "source_label": SOURCE_LABELS[source], "status": status, "code": code,
            "message": MESSAGES.get(code) if code else None, "sql": None, "columns": [], "rows": [], "context": None,
            "chart": None, "comment": None, "comment_status": None, "query_origin": None, **values}


def _next(state: CopilotState, section: dict[str, Any]) -> dict[str, Any]:
    return {"sections": [*(state.get("sections") or []), section], "pending": (state.get("pending") or [])[1:],
            "exposure": None, "requirement": None, "attempts": 0, "feedback": [], "candidate": None, "checked": None, "query": None, "direct": False, "llm_error": None}


def build_graph(deps: Dependencies) -> StateGraph:
    settings = deps.settings
    attempts_max = settings.agent_max_llm_attempts

    def _frame(question: str) -> Frame:
        feedback, error = [], "invalid_llm_output"
        for _ in range(attempts_max):
            try:
                messages = frame_messages(question, settings.agent_max_context_chars, feedback)
            except ContextLimitExceeded:
                raise AgentStop("context_limit") from None
            try:
                frame = parse_frame(deps.llm.chat(messages, FRAME_SCHEMA, deps.remaining()))
            except LLMUnavailable as exc:
                error = exc.code
                continue
            if frame is not None:
                return frame
            feedback, error = ["invalid_schema"], "invalid_llm_output"
        raise AgentStop(error)

    def cadrer(state: CopilotState) -> dict[str, Any]:
        deps.remaining()
        question, allowed = state["question"], state["allowed"]
        if asks_for_action(question):
            return {"outcome": "refused", "message": MESSAGES["refused"], "sources": []}
        mentioned = mentioned_sources(question)
        single = sorted(mentioned) or list(allowed)
        if settings.copilot_direct_queries and len(single) == 1 and single[0] in allowed:
            plan = direct.parse(question, single[0])
            if plan is not None:
                return {"sources": single, "pending": single, "period": None, "sections": [], "plan": plan}
        if single == ["amex"] and "amex" in allowed and direct.asks_amex_churn(question, question):
            return {"sources": single, "pending": single, "period": None, "sections": []}  # expliqué par ``preparer``
        frame = _frame(question)
        requested = set(frame.sources) | mentioned
        if frame.intention == "hors_perimetre" or requested - set(allowed):
            return {"outcome": "refused", "message": MESSAGES["refused"], "sources": []}
        if not mentioned and len(requested) > 1:
            # Aucune source citée : plusieurs sources supposées par le modèle ne valent pas une demande explicite.
            requested = set()
        sources = sorted(requested) if requested else (list(allowed) if len(allowed) == 1 else [])
        # Un score reconnu par le code n'est pas ambigu, même si le petit modèle hésite.
        ambiguous = frame.intention == "ambigu" and not requested_scores(question).groups
        if ambiguous or not sources:
            text = frame.question_precision if ambiguous and frame.question_precision else None
            if not sources:
                labels = ", ".join(SOURCE_LABELS[source] for source in allowed)
                text = text or f"Sur quelle source souhaitez-vous cette analyse ({labels}) ?"
            text = text or DEFAULT_CLARIFICATION
            if mentioned_sources(text) - set(allowed):
                text = DEFAULT_CLARIFICATION
            return {"outcome": "clarification_needed", "clarification_question": text, "sources": sources}
        period = (frame.periode_debut, frame.periode_fin) if frame.periode_debut and mentions_period(question) else None
        return {"sources": sources, "pending": sources, "period": period, "sections": []}

    def preparer(state: CopilotState) -> dict[str, Any]:
        deps.remaining()
        source = state["pending"][0]
        try:
            exposure = load_exposure(settings, source)
        except QueryFailed as exc:
            return _next(state, _section(source, "error", exc.code))
        if exposure is None or not exposure.columns:
            return _next(state, _section(source, "error", "source_unavailable"))
        question, plan = focus_question(state["question"], source), state.get("plan")
        if source == "amex" and direct.asks_amex_churn(state["question"], question):
            return _next(state, _section(source, "error", "amex_has_no_churn"))
        if plan is not None:
            # Le plan a compris tous les mots : il donne l'indicateur et, pour un comptage, la seule table à lire.
            scoped = direct.focus(focus_exposure(exposure, plan.requirement, question), plan)
            checked = _direct_query(state, scoped, plan.requirement)
            if checked is not None:
                return {"exposure": scoped, "requirement": plan.requirement, "checked": checked, "direct": True}
        requirement = requested_scores(question)
        if any(not set(group) & set(exposure.kinds) for group in requirement.groups):
            return _next(state, _section(source, "error", "indicator_unavailable"))
        exposure = focus_exposure(exposure, requirement, question)
        return {"exposure": exposure, "requirement": requirement, "attempts": 0, "feedback": [], "candidate": None, "llm_error": None}

    def _direct_query(state: CopilotState, exposure: Exposure, requirement: Requirement) -> CheckedSql | None:
        """Requête du code, soumise aux mêmes contrôles que celle du LLM ; refusée, la question part au LLM."""
        sql = direct.build(state["question"], state["plan"], exposure)
        if sql is None:
            return None
        try:
            checked = check_sql(sql, exposure)
            check_meaning(state["question"], checked, exposure, requirement)
            return checked
        except SqlRejected as exc:
            logger.info("Copilot run %s: direct query refused (%s)", state["run_id"], exc.reason)
            return None

    def generer(state: CopilotState) -> dict[str, Any]:
        attempts = state.get("attempts", 0) + 1
        try:
            # Chaque branche ne voit que la partie de la question qui concerne sa source.
            question = focus_question(state["question"], state["pending"][0])
            messages = sql_messages(question, state["exposure"], state.get("period"), settings.agent_max_context_chars,
                                    state.get("feedback"), state["requirement"])
        except ContextLimitExceeded:
            raise AgentStop("context_limit") from None
        try:
            raw = deps.llm.chat(messages, SQL_SCHEMA, deps.remaining())
        except LLMUnavailable as exc:
            return {"attempts": attempts, "candidate": None, "llm_error": exc.code}
        return {"attempts": attempts, "candidate": parse_sql(raw), "llm_error": None}

    def valider(state: CopilotState) -> dict[str, Any]:
        deps.remaining()
        source, exhausted = state["pending"][0], state["attempts"] >= attempts_max
        if state.get("llm_error"):
            return _next(state, _section(source, "error", state["llm_error"])) if exhausted else {}
        if state.get("candidate") is None:
            reasons, safe = ["invalid_schema"], False
        else:
            safe = False
            try:
                checked = check_sql(state["candidate"], state["exposure"])
                safe = True
                check_meaning(focus_question(state["question"], source), checked, state["exposure"], state["requirement"])
                return {"checked": checked}
            except SqlRejected as exc:
                reasons = [f"{exc.reason}:{exc.detail}" if exc.detail else exc.reason]
                # Motif interne (journal et retour au LLM) ; jamais renvoyé à l'utilisateur.
                logger.info("Copilot run %s: SQL refused for %s (%s, attempt %s)", state["run_id"], source, exc.reason, state["attempts"])
                logger.debug("Copilot run %s: refused SQL %s", state["run_id"], state["candidate"])
        if exhausted:
            code = "invalid_llm_output" if reasons == ["invalid_schema"] else "answer_unverified" if safe else "sql_rejected"
            return _next(state, _section(source, "error", code))
        return {"feedback": reasons}

    def executer(state: CopilotState) -> dict[str, Any]:
        deps.remaining()
        source, checked = state["pending"][0], state["checked"]
        sql = checked.render("postgres")
        try:
            planner = COUNT_PLANNER if state.get("direct") and state["plan"].counted != "clients" else PLANNER
            result = run_query(settings, checked, state["exposure"], state.get("period"), planner)
        except QueryFailed as exc:
            return _next(state, _section(source, "error", exc.code, sql=sql))
        return {"query": result}

    def repondre(state: CopilotState) -> dict[str, Any]:
        deps.remaining()
        source, checked, result, exposure = state["pending"][0], state["checked"], state["query"], state["exposure"]
        context = context_block(exposure, checked.objects, checked.filters, state.get("period"), len(result.rows),
                                result.truncation, settings)
        base = {"sql": checked.render("postgres"), "columns": result.columns, "rows": result.rows, "context": context,
                "query_origin": "code" if state.get("direct") else "llm"}
        if not result.rows:
            return _next(state, _section(source, "empty", "empty", **base))
        truncated = result.truncation is not None
        if state.get("direct"):
            comment = None if truncated else direct.comment(result.columns, result.rows)
            section = _section(source, "answered", **base, chart=chart(result.columns, result.rows, result.raw_types, truncated),
                               comment=comment, comment_status="verified" if comment else "context_limit")
            if comment is None:
                section["comment_message"] = MESSAGES["comment_context_limit"]
            return _next(state, section)
        # Colonnes et kinds lus : ils donnent l'unité des durées citées par le commentaire.
        read_names = {column.name.lower() for column in checked.tree.find_all(exp.Column)} | set(state["requirement"].kinds)
        comment, status, feedback = None, "unverifiable", []
        for _ in range(attempts_max):
            try:
                messages = comment_messages(focus_question(state["question"], source), source, result.columns, result.rows, truncated,
                                            settings.agent_max_context_chars, feedback)
            except ContextLimitExceeded:
                status = "context_limit"
                break
            try:
                raw = deps.llm.chat(messages, COMMENT_SCHEMA, deps.remaining())
            except LLMUnavailable:
                status = "unavailable"
                continue
            comment, feedback = validate_comment(raw, result.rows, source, truncated, focus_question(state["question"], source),
                                                 read_names)
            if comment is not None:
                status = "verified"
                break
            status = "unverifiable"
        section = _section(source, "answered", **base, chart=chart(result.columns, result.rows, result.raw_types, truncated),
                           comment=comment, comment_status=status)
        if comment is None:
            section["comment_message"] = MESSAGES[{"unverifiable": "comment_unverifiable", "unavailable": "comment_unavailable",
                                                   "context_limit": "comment_context_limit"}[status]]
        return _next(state, section)

    def after_frame(state: CopilotState) -> str:
        return "preparer" if state.get("pending") else END

    def after_section(state: CopilotState) -> str:
        return "preparer" if state.get("pending") else END

    def after_preparer(state: CopilotState) -> str:
        if state.get("checked") is not None:
            return "executer"
        return "generer" if state.get("exposure") is not None else after_section(state)

    def after_validation(state: CopilotState) -> str:
        if state.get("checked") is not None:
            return "executer"
        if state.get("exposure") is not None:
            return "generer"
        return after_section(state)

    def after_execution(state: CopilotState) -> str:
        return "repondre" if state.get("query") is not None else after_section(state)

    graph = StateGraph(CopilotState)
    for name, node in (("cadrer", cadrer), ("preparer", preparer), ("generer", generer), ("valider", valider),
                       ("executer", executer), ("repondre", repondre)):
        graph.add_node(name, node)
    graph.add_edge(START, "cadrer")
    graph.add_conditional_edges("cadrer", after_frame)
    graph.add_conditional_edges("preparer", after_preparer)
    graph.add_edge("generer", "valider")
    graph.add_conditional_edges("valider", after_validation)
    graph.add_conditional_edges("executer", after_execution)
    graph.add_conditional_edges("repondre", after_section)
    return graph
