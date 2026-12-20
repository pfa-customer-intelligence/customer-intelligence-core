"""Persistance du Copilot : question du run, verrou d'un run à la fois par utilisateur.

Les runs eux-mêmes vivent dans ``agents.runs`` (T21), créés et lus par ``app.agents.retention.store``.
``agents.copilot_active`` a pour clé primaire ``user_sub`` et est rempli dans la même transaction que
le run : un second lancement concurrent échoue. Un verrou dont le run est resté actif au-delà de
``AGENT_MAX_SECONDS`` (processus interrompu) est repris et ce run est marqué en échec.
"""

from datetime import timedelta
from typing import Any

from app.agents.copilot import KIND
from app.agents.retention.store import create_run, dumps
from app.appdb import CONFLICT_ERRORS, AppDatabase, now

INTERRUPTED = "run_interrupted"
INTERRUPTED_MESSAGE = "Exécution interrompue avant sa fin : relancez la question."


class CopilotBusy(Exception):
    """Un run Copilot de cet utilisateur est déjà en cours."""


def _is_stale(active: dict[str, Any], cutoff) -> bool:
    if active["status"] is None or active["status"] not in ("queued", "running"):
        return True
    started = active["started_at"] if active["status"] == "running" else active["created_at"]
    return started is not None and started < cutoff


def start_run(db: AppDatabase, *, user_sub: str, question: str, previous_run_id: str | None, allowed_sources: list[str],
              limits: dict[str, Any], max_seconds: int) -> str:
    """Crée le run, sa question et le verrou de l'utilisateur dans une transaction ; ``CopilotBusy`` sinon."""
    cutoff = now() - timedelta(seconds=max_seconds)
    try:
        with db.transaction():
            active = db.one("""SELECT a.run_id, r.status, r.started_at, r.created_at FROM agents.copilot_active a
                LEFT JOIN agents.runs r ON r.run_id = a.run_id WHERE a.user_sub = ?""", (user_sub,))
            if active:
                if not _is_stale(active, cutoff):
                    raise CopilotBusy()
                db.execute("""UPDATE agents.runs SET status='failed', error_code=?, error_message=?, finished_at=?
                    WHERE run_id=? AND status IN ('queued', 'running')""", (INTERRUPTED, INTERRUPTED_MESSAGE, now(), active["run_id"]))
                db.execute("DELETE FROM agents.copilot_active WHERE user_sub=? AND run_id=?", (user_sub, active["run_id"]))
            run_id = create_run(db, kind=KIND, user_sub=user_sub, source="", mode="real", limits=limits)
            db.execute("INSERT INTO agents.copilot_requests VALUES (?, ?, ?, ?, ?)",
                       (run_id, question, previous_run_id, ",".join(sorted(allowed_sources)), now()))
            db.execute("INSERT INTO agents.copilot_active VALUES (?, ?, ?)", (user_sub, run_id, now()))
    except CONFLICT_ERRORS as exc:
        raise CopilotBusy() from exc
    return run_id


def get_request(db: AppDatabase, run_id: str) -> dict[str, Any] | None:
    row = db.one("SELECT * FROM agents.copilot_requests WHERE run_id=?", (run_id,))
    if row:
        row["allowed_sources"] = [source for source in row["allowed_sources"].split(",") if source]
    return row


def question_chain(db: AppDatabase, run_id: str, depth: int = 5) -> list[str]:
    """Questions d'un run et de ses précédents (du plus ancien au plus récent), chaîne bornée."""
    questions, current = [], run_id
    while current and len(questions) < depth:
        request = get_request(db, current)
        if request is None:
            break
        questions.insert(0, request["question"])
        current = request["previous_run_id"]
    return questions


def set_source(db: AppDatabase, run_id: str, sources: list[str]) -> None:
    db.execute("UPDATE agents.runs SET source=? WHERE run_id=?", (",".join(sorted(sources)), run_id))


def finish(db: AppDatabase, run_id: str, user_sub: str, status: str, result: dict[str, Any], error_code: str | None,
           error_message: str | None) -> bool:
    """Termine un run encore ``running`` et libère le verrou ; faux si le run a été repris entre-temps."""
    with db.transaction():
        updated = db.rows("""UPDATE agents.runs SET status=?, result=?, error_code=?, error_message=?, finished_at=?
            WHERE run_id=? AND status='running' RETURNING run_id""",
                          (status, dumps(result), error_code, error_message, now(), run_id))
        db.execute("DELETE FROM agents.copilot_active WHERE user_sub=? AND run_id=?", (user_sub, run_id))
    return bool(updated)
