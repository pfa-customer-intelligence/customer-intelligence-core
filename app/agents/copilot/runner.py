"""Exécution d'un run Copilot : limites, issue, persistance du résultat et libération du verrou.

Pas de checkpointer ni de reprise : relancer la question suffit. L'exécution ne lève pas : l'issue est
écrite dans ``agents.runs`` (``succeeded`` avec ``result.outcome``, ou ``failed`` avec un code stable).
"""

import logging
import time
from typing import Any

import duckdb
import psycopg
from langgraph.errors import GraphRecursionError

from app.agents.copilot import store
from app.agents.copilot.graph import MESSAGES, AgentStop, Dependencies, build_graph
from app.agents.retention import store as runs
from app.agents.retention.llm import LLMClient, build_client
from app.agents.retention.runner import ERRORS as AGENT_ERRORS
from app.agents.retention.runner import limits as agent_limits
from app.appdb import AppUnavailable, connect_app
from app.core.config import Settings

logger = logging.getLogger(__name__)

# Messages stables du run en échec, sans chiffre, sans nom de table ni détail technique.
ERRORS = {
    **{code: MESSAGES[code] for code in ("sql_rejected", "answer_unverified", "indicator_unavailable", "amex_has_no_churn", "sql_error", "query_timeout",
                                         "source_unavailable", "gold_unavailable",
                                         "llm_unavailable", "llm_timeout", "llm_error", "invalid_llm_output", "context_limit")},
    "step_limit": "Limite d'étapes atteinte : exécution arrêtée sans résultat.",
    "time_limit": "Limite de durée atteinte : exécution arrêtée sans résultat.",
    "app_unavailable": AGENT_ERRORS["app_unavailable"],
    "internal_error": "Erreur interne : exécution arrêtée sans résultat.",
    store.INTERRUPTED: store.INTERRUPTED_MESSAGE,
}


def limits(settings: Settings) -> dict[str, Any]:
    """Limites T21 et limites Copilot, enregistrées avec le run."""
    return {**agent_limits(settings), "copilot_max_rows": settings.copilot_max_rows,
            "copilot_statement_timeout_seconds": settings.copilot_statement_timeout_seconds,
            "copilot_max_result_bytes": settings.copilot_max_result_bytes,
            "copilot_max_question_chars": settings.copilot_max_question_chars,
            "copilot_reader": bool(settings.copilot_database_url)}


def combined_question(questions: list[str]) -> str:
    """Question d'origine et précisions successives, reprises ensemble."""
    if len(questions) == 1:
        return questions[0]
    return "Question initiale : " + questions[0] + "".join(f"\nPrécision apportée : {text}" for text in questions[1:])


def execute(settings: Settings, run_id: str, *, llm: LLMClient | None = None) -> dict[str, Any]:
    """Exécute un run ``queued`` ; renvoie l'issue écrite dans ``agents.runs``."""
    try:
        with connect_app(settings) as db:
            run = runs.get_run(db, run_id)
            if run is None or not runs.claim_run(db, run_id, ("queued",)):
                return {"run_id": run_id, "status": run["status"] if run else None, "claimed": False}
            request = store.get_request(db, run_id)
            question = combined_question(store.question_chain(db, run_id))
    except (AppUnavailable, duckdb.Error, psycopg.Error, OSError):
        logger.exception("Copilot run %s: application database unavailable", run_id)
        return {"run_id": run_id, "status": None, "claimed": False, "error_code": "app_unavailable"}
    deps = Dependencies(settings=settings, llm=llm or build_client(settings), deadline=time.monotonic() + settings.agent_max_seconds)
    error_code, values = None, {}
    try:
        graph = build_graph(deps).compile()
        values = graph.invoke({"run_id": run_id, "question": question, "allowed": request["allowed_sources"]},
                              {"recursion_limit": settings.agent_max_steps})
    except GraphRecursionError:
        error_code = "step_limit"
    except AgentStop as exc:
        error_code = exc.code
    except Exception:
        logger.exception("Copilot run %s failed", run_id)
        error_code = "internal_error"
    return _finish(settings, run, values, error_code)


def outcome_of(values: dict[str, Any]) -> tuple[str, str | None]:
    """Issue du run : refus, précision, réponse, vide ; sinon code de la première erreur de section."""
    if values.get("outcome") in ("refused", "clarification_needed"):
        return values["outcome"], None
    sections = values.get("sections") or []
    if any(section["status"] == "answered" for section in sections):
        return "answered", None
    errors = [section["code"] for section in sections if section["status"] == "error"]
    if errors:
        return "failed", errors[0]
    return ("empty", None) if sections else ("failed", "internal_error")


def _finish(settings: Settings, run: dict[str, Any], values: dict[str, Any], error_code: str | None) -> dict[str, Any]:
    run_id = run["run_id"]
    outcome, section_error = outcome_of(values) if error_code is None else ("failed", error_code)
    error_code = error_code or section_error
    result: dict[str, Any] = {"outcome": outcome if outcome != "failed" else None}
    if outcome == "refused":
        result["message"] = values.get("message")
    elif outcome == "clarification_needed":
        result.update(clarification_question=values.get("clarification_question"), sources=values.get("sources") or [])
    else:
        period = values.get("period")
        result.update(sources=values.get("sources") or [], sections=values.get("sections") or [],
                      period={"start": period[0].isoformat(), "end": period[1].isoformat()} if period else None)
    sources = [] if outcome == "refused" else (values.get("sources") or [])
    status = "failed" if outcome == "failed" else "succeeded"
    message = ERRORS.get(error_code, ERRORS["internal_error"]) if error_code else None
    try:
        with connect_app(settings) as db:
            store.set_source(db, run_id, sources)
            store.finish(db, run_id, run["user_sub"], status, result, error_code, message)
    except (AppUnavailable, duckdb.Error, psycopg.Error, OSError):
        logger.exception("Copilot run %s: result not saved", run_id)
    return {"run_id": run_id, "status": status, "error_code": error_code, "error_message": message, "result": result}
