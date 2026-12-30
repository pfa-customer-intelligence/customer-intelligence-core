"""Exécution, limites et reprise d'un run du Retention Agent (checkpoints LangGraph, ``thread_id`` = ``run_id``)."""

import logging
import sqlite3
import threading
import time
from datetime import timedelta
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import duckdb
import psycopg
from fastapi import HTTPException
from langgraph.errors import GraphRecursionError
from psycopg.rows import dict_row

from app import REPOSITORY_ROOT
from app.agents.retention import SUPPORTED, store
from app.agents.retention.graph import AgentLimitReached, Dependencies, build_graph
from app.agents.retention.llm import LLMClient, build_client
from app.appdb import AppUnavailable, connect_app, now
from app.core.config import Settings

logger = logging.getLogger(__name__)

# Messages stables, sans secret ni donnée client.
ERRORS = {
    "llm_unavailable": "Service LLM local injoignable : propositions laissées « preparee ».",
    "llm_timeout": "Service LLM local trop lent : propositions laissées « preparee ».",
    "llm_error": "Réponse du service LLM local inexploitable : propositions laissées « preparee ».",
    "invalid_llm_output": "Texte rédigé invalide après toutes les tentatives : propositions laissées « preparee ».",
    "context_limit": "Données de la proposition trop longues pour la limite de contexte.",
    "checks_failed": "Contrôles métier non satisfaits avant mise en attente.",
    "step_limit": "Limite d'étapes atteinte : exécution arrêtée sans action commerciale.",
    "time_limit": "Limite de durée atteinte : exécution arrêtée sans action commerciale.",
    "gold_unavailable": "Données Gold indisponibles.",
    "app_unavailable": "Base applicative indisponible.",
    "resume_needs_input": "Reprise impossible sans le fichier d'entrée de démonstration.",
    "internal_error": "Erreur interne : exécution arrêtée sans action commerciale.",
}


class SourceNotSupported(ValueError):
    pass


def limits(settings: Settings) -> dict[str, Any]:
    return {"max_steps": settings.agent_max_steps, "max_seconds": settings.agent_max_seconds,
            "max_proposals": settings.agent_max_proposals,
            "max_llm_attempts": settings.agent_max_llm_attempts, "max_context_chars": settings.agent_max_context_chars,
            "llm_model": settings.ollama_model}


def checkpoint_path(settings: Settings) -> Path:
    """Fichier SQLite des checkpoints, toujours hors dépôt."""
    raw = settings.agent_checkpoint_path or (f"{settings.app_duckdb_path}.checkpoints.sqlite" if settings.app_duckdb_path else None)
    if raw is None:
        raise AppUnavailable("app_not_configured")
    path = Path(raw).expanduser().resolve()
    if path.is_relative_to(REPOSITORY_ROOT):
        raise ValueError("Les checkpoints des agents doivent être écrits hors du dépôt Git.")
    return path


# Création des tables de checkpoints une seule fois par processus : deux runs simultanés ne la répètent pas.
_setup_lock = threading.Lock()
_setup_done: set[str] = set()


@contextmanager
def checkpointer(settings: Settings):
    """PostgresSaver (schéma ``agents``) si ``APP_DATABASE_URL``, sinon SqliteSaver sur fichier hors dépôt."""
    if settings.app_database_url:
        from langgraph.checkpoint.postgres import PostgresSaver

        with psycopg.connect(settings.app_database_url, autocommit=True, prepare_threshold=0, row_factory=dict_row,
                             options="-c search_path=agents") as connection:
            saver = PostgresSaver(connection)
            with _setup_lock:
                if settings.app_database_url not in _setup_done:
                    saver.setup()
                    _setup_done.add(settings.app_database_url)
            yield saver
        return
    from langgraph.checkpoint.sqlite import SqliteSaver

    connection = sqlite3.connect(checkpoint_path(settings), check_same_thread=False, timeout=30)
    try:
        yield SqliteSaver(connection)
    finally:
        connection.close()


def create_run(settings: Settings, *, source: str, user_sub: str, mode: str) -> str:
    if source not in SUPPORTED:
        raise SourceNotSupported(source)
    with connect_app(settings) as db:
        return store.create_run(db, kind="retention", user_sub=user_sub, source=source, mode=mode, limits=limits(settings))


def _owned_preparee(values: dict[str, Any]) -> list[str]:
    done = set(values.get("held") or [])
    return [proposal_id for proposal_id in values.get("drafts") or {} if proposal_id not in done]


def execute(settings: Settings, run_id: str, *, payload: dict[str, Any] | None = None, resume: bool = False,
            llm: LLMClient | None = None) -> dict[str, Any]:
    """Exécute (ou reprend) un run ; ne lève pas : l'issue est écrite dans ``agents.runs``."""
    stale_before = now() - timedelta(seconds=settings.agent_max_seconds) if resume else None
    try:
        with connect_app(settings) as db:
            run = store.get_run(db, run_id)
            if run is None or not store.claim_run(db, run_id, ("failed",) if resume else ("queued",), stale_before):
                return {"run_id": run_id, "status": run["status"] if run else None, "claimed": False}
    except (AppUnavailable, duckdb.Error, psycopg.Error, OSError):
        logger.exception("Retention run %s: application database unavailable", run_id)
        return {"run_id": run_id, "status": None, "claimed": False, "error_code": "app_unavailable"}
    deps = Dependencies(settings=settings, llm=llm or build_client(settings),
                        deadline=time.monotonic() + settings.agent_max_seconds)
    config = {"configurable": {"thread_id": run_id}, "recursion_limit": settings.agent_max_steps}
    error_code, values = None, {}
    try:
        with checkpointer(settings) as saver:
            graph = build_graph(deps).compile(checkpointer=saver)
            try:
                current = graph.get_state(config) if resume else None
                if current is None or not current.values:
                    if run["mode"] == "demo" and payload is None:
                        raise AgentLimitReached("resume_needs_input")
                    graph.invoke({"run_id": run_id, "source": run["source"], "mode": run["mode"], "payload": payload,
                                  "prepared_by": run["user_sub"]}, config)
                else:
                    if current.values.get("drafts") is not None:
                        # Reprise après l'enregistrement : mêmes propositions, nouvelles tentatives de rédaction.
                        graph.update_state(config, {"attempts": {}, "failures": {}, "feedback": {}, "candidates": {},
                                                    "check_failures": {}}, as_node="enregistrer")
                    graph.invoke(None, config)
            finally:
                values = graph.get_state(config).values
    except GraphRecursionError:
        error_code = "step_limit"
    except AgentLimitReached as exc:
        error_code = exc.code
    except HTTPException as exc:
        error_code = "gold_unavailable" if exc.status_code == 503 else "internal_error"
    except (AppUnavailable, duckdb.Error, psycopg.Error, OSError, sqlite3.Error):
        logger.exception("Retention run %s: database error", run_id)
        error_code = "app_unavailable"
    except Exception:
        logger.exception("Retention run %s failed", run_id)
        error_code = "internal_error"
    return _finish(settings, run, values, error_code)


def _finish(settings: Settings, run: dict[str, Any], values: dict[str, Any], error_code: str | None) -> dict[str, Any]:
    run_id = run["run_id"]
    failures = dict(values.get("failures") or {})
    with connect_app(settings) as db:
        if error_code:
            for proposal_id in _owned_preparee(values):
                if proposal_id not in failures:
                    store.set_reason(db, proposal_id, error_code, "run_stopped", run_id)
                    failures[proposal_id] = error_code
        held = list(values.get("held") or [])
        result = {
            "mode": run["mode"], "source": run["source"], "summary": values.get("summary"),
            "en_attente": sorted(held),
            "preparee": [{"proposal_id": key, "reason": reason, "checks": (values.get("check_failures") or {}).get(key)}
                         for key, reason in sorted(failures.items())],
            "skipped": values.get("skipped") or [],
            "budget_engaged": False,
        }
        if error_code is None and values.get("outcome") is None:
            error_code = "internal_error"
        if error_code is None and values.get("outcome") == "no_eligible":
            status = "no_eligible"
        elif error_code or failures:
            status = "failed"
            error_code = error_code or sorted(failures.values())[0]
        else:
            status = "succeeded"
        store.finish_run(db, run_id, status, result, error_code, ERRORS.get(error_code) if error_code else None)
    return {"run_id": run_id, "status": status, "error_code": error_code, **result}
