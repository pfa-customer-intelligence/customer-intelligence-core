"""Persistance T21 : exécutions (``agents.runs``), propositions, verrou d'unicité et historique.

Une proposition active par client et par usage (RET-02) : ``retention.active_proposals``
a pour clé primaire ``(customer_key, usage)`` et est remplie dans la même transaction
que la proposition ; une insertion concurrente échoue et la proposition existante est
renvoyée. ``budget_engaged`` reste faux : T21 n'engage aucun budget et ne crée aucun ticket.
"""

import json
import uuid
from datetime import timezone
from typing import Any

from app.agents.retention import USAGE
from app.appdb import CONFLICT_ERRORS, AppDatabase, now

AGENT_ACTOR = "agent:retention"
JSON_COLUMNS = ("scores", "rejected_offers", "not_selected", "input_snapshot")


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


# --- Exécutions -----------------------------------------------------------------------------------

def create_run(db: AppDatabase, *, kind: str, user_sub: str, source: str, mode: str, limits: dict[str, Any]) -> str:
    run_id = str(uuid.uuid4())
    db.execute("""INSERT INTO agents.runs (run_id, kind, user_sub, source, mode, status, limits, created_at)
        VALUES (?, ?, ?, ?, ?, 'queued', ?, ?)""", (run_id, kind, user_sub, source, mode, dumps(limits), now()))
    return run_id


def get_run(db: AppDatabase, run_id: str) -> dict[str, Any] | None:
    row = db.one("SELECT * FROM agents.runs WHERE run_id=?", (run_id,))
    if row:
        row["limits"] = json.loads(row["limits"])
        row["result"] = json.loads(row["result"]) if row["result"] else None
    return row


def claim_run(db: AppDatabase, run_id: str, allowed: tuple[str, ...], stale_before=None) -> bool:
    """Passe le run à ``running`` s'il est dans un état autorisé ; faux si un autre traitement l'a pris.

    ``stale_before`` autorise aussi la reprise d'un run resté ``running`` (processus interrompu) démarré avant cette date.
    """
    placeholders = ",".join("?" for _ in allowed)
    stale = " OR (status='running' AND started_at < ?)" if stale_before is not None else ""
    # Mise à jour conditionnelle atomique : deux reprises simultanées ne peuvent pas toutes deux réussir.
    try:
        with db.transaction():
            claimed = db.rows(f"""UPDATE agents.runs SET status='running', started_at=?, finished_at=NULL, error_code=NULL,
                error_message=NULL, executions=executions+1 WHERE run_id=? AND (status IN ({placeholders}){stale}) RETURNING run_id""",
                              (now(), run_id, *allowed, *([stale_before] if stale_before is not None else [])))
    except CONFLICT_ERRORS:
        return False
    return bool(claimed)


def finish_run(db: AppDatabase, run_id: str, status: str, result: dict[str, Any], error_code: str | None = None,
               error_message: str | None = None) -> None:
    db.execute("""UPDATE agents.runs SET status=?, result=?, error_code=?, error_message=?, finished_at=? WHERE run_id=?""",
               (status, dumps(result), error_code, error_message, now(), run_id))


# --- Propositions ---------------------------------------------------------------------------------

def operational_state(db: AppDatabase, source: str) -> dict[str, dict[str, Any]]:
    """Proposition active et dernière action par client de la source (RET-02).

    Une action est une proposition, une décision, un événement de ticket ou un résultat de contact.
    Un client absent du résultat n'a aucune action enregistrée.
    """
    prefix = f"{source}:%"
    last = db.rows("""SELECT customer_key, max(action_at) AS last_action_at FROM (
        SELECT customer_key, created_at AS action_at FROM retention.proposals WHERE source=? AND usage=?
        UNION ALL SELECT p.customer_key, d.decided_at FROM retention.proposal_decisions d
            JOIN retention.proposals p ON p.proposal_id=d.proposal_id WHERE p.source=? AND p.usage=?
        UNION ALL SELECT t.customer_key, e.created_at FROM retention.ticket_events e
            JOIN retention.tickets t ON t.ticket_id=e.ticket_id WHERE t.source=?
        UNION ALL SELECT t.customer_key, r.created_at FROM retention.ticket_results r
            JOIN retention.tickets t ON t.ticket_id=r.ticket_id WHERE t.source=?
        ) AS actions GROUP BY customer_key""", (source, USAGE, source, USAGE, source, source))
    active = {row["customer_key"] for row in db.rows(
        "SELECT customer_key FROM retention.active_proposals WHERE usage=? AND customer_key LIKE ?", (USAGE, prefix))}
    state = {row["customer_key"]: {"active": row["customer_key"] in active,
                                   "last_action_at": row["last_action_at"].astimezone(timezone.utc).date().isoformat()} for row in last}
    for key in active - set(state):
        state[key] = {"active": True, "last_action_at": None}
    return state


def add_event(db: AppDatabase, proposal_id: str, version: int, event_type: str, run_id: str | None,
              detail: dict[str, Any] | None = None, actor: str = AGENT_ACTOR) -> None:
    db.execute("""INSERT INTO retention.proposal_events VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
               (str(uuid.uuid4()), proposal_id, version, event_type, actor, run_id, dumps(detail or {}), now()))


def _by_idempotency(db: AppDatabase, key: str) -> dict[str, Any] | None:
    return db.one("SELECT proposal_id, run_id FROM retention.proposals WHERE idempotency_key=?", (key,))


def record_prepared(db: AppDatabase, draft: dict[str, Any], *, run_id: str, prepared_by: str) -> dict[str, Any]:
    """Enregistre une proposition « preparee » ; idempotent et sûr en concurrence.

    Renvoie ``{"proposal_id", "outcome"}`` avec ``outcome`` parmi ``created``, ``existing``
    (même clé d'idempotence) ou ``blocked`` (autre proposition active pour ce client).
    """
    existing = _by_idempotency(db, draft["idempotency_key"])
    if existing:
        return {"proposal_id": existing["proposal_id"], "run_id": existing["run_id"], "outcome": "existing"}
    proposal_id, created = str(uuid.uuid4()), now()
    try:
        with db.transaction():
            db.execute("""INSERT INTO retention.proposals (proposal_id, proposal_version, status, customer_key, source,
                usage, idempotency_key, offer_id, offer_version, offer_label, cost, amount_unit, rank_score, scores,
                rejected_offers, not_selected, assumption, hypothetical_retention_lift, lift_is_simulated, rules_version,
                catalog_version, rules_fingerprint, input_fingerprint, input_snapshot, is_simulated, provenance,
                budget_engaged, run_id, prepared_by, created_at, updated_at)
                VALUES (?, 1, 'preparee', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, true, ?, ?, ?, ?, ?, ?, ?, false, ?, ?, ?, ?)""",
                (proposal_id, draft["customer_key"], draft["source"], USAGE, draft["idempotency_key"], draft["offer_id"],
                 draft["offer_version"], draft["offer_label"], draft["cost"], draft["amount_unit"], draft["rank_score"],
                 dumps(draft["scores"]), dumps(draft["rejected_offers"]), dumps(draft["not_selected"]), draft["assumption"],
                 draft["hypothetical_retention_lift"], draft["rules_version"], draft["catalog_version"],
                 draft["rules_fingerprint"], draft["input_fingerprint"], dumps(draft["input_snapshot"]),
                 draft["is_simulated"], draft["provenance"], run_id, prepared_by, created, created))
            db.execute("INSERT INTO retention.active_proposals VALUES (?, ?, ?, ?)",
                       (draft["customer_key"], USAGE, proposal_id, created))
            add_event(db, proposal_id, 1, "prepared", run_id,
                      {"offer_id": draft["offer_id"], "rank_score": draft["rank_score"], "prepared_by": prepared_by})
    except CONFLICT_ERRORS:
        existing = _by_idempotency(db, draft["idempotency_key"])
        if existing:
            return {"proposal_id": existing["proposal_id"], "run_id": existing["run_id"], "outcome": "existing"}
        active = db.one("SELECT proposal_id FROM retention.active_proposals WHERE customer_key=? AND usage=?",
                        (draft["customer_key"], USAGE))
        if not active:
            raise
        return {"proposal_id": active["proposal_id"], "run_id": None, "outcome": "blocked"}
    return {"proposal_id": proposal_id, "run_id": run_id, "outcome": "created"}


def get_proposal(db: AppDatabase, proposal_id: str) -> dict[str, Any] | None:
    row = db.one("SELECT * FROM retention.proposals WHERE proposal_id=?", (proposal_id,))
    if row:
        for column in JSON_COLUMNS:
            row[column] = json.loads(row[column])
    return row


def _update(db: AppDatabase, proposal_id: str, assignments: str, params: tuple, event_type: str, run_id: str,
            detail: dict[str, Any], *, only_status: str = "preparee") -> int | None:
    """Mise à jour versionnée d'une proposition encore dans ``only_status`` ; renvoie la nouvelle version."""
    with db.transaction():
        row = db.one("SELECT proposal_version FROM retention.proposals WHERE proposal_id=? AND status=?",
                     (proposal_id, only_status))
        if not row:
            return None
        version = row["proposal_version"] + 1
        updated = db.rows(f"""UPDATE retention.proposals SET {assignments}, proposal_version=?, updated_at=?
            WHERE proposal_id=? AND proposal_version=? RETURNING proposal_id""", (*params, version, now(), proposal_id, version - 1))
        if not updated:
            return None
        add_event(db, proposal_id, version, event_type, run_id, detail)
    return version


def set_text(db: AppDatabase, proposal_id: str, *, justification: str, texte_commercial: str, llm_model: str,
             prompt_version: str, run_id: str, attempts: int) -> int | None:
    return _update(db, proposal_id, "justification=?, texte_commercial=?, llm_model=?, prompt_version=?, status_reason=NULL",
                   (justification, texte_commercial, llm_model, prompt_version), "text_drafted", run_id,
                   {"llm_model": llm_model, "prompt_version": prompt_version, "attempts": attempts})


def set_reason(db: AppDatabase, proposal_id: str, reason: str, event_type: str, run_id: str,
               detail: dict[str, Any] | None = None) -> int | None:
    """La proposition reste « preparee » avec son motif (panne LLM, texte invalide, contrôle échoué, limite)."""
    return _update(db, proposal_id, "status_reason=?", (reason,), event_type, run_id, {"reason": reason, **(detail or {})})


def put_on_hold(db: AppDatabase, proposal_id: str, run_id: str) -> int | None:
    return _update(db, proposal_id, "status='en_attente', status_reason=NULL", (), "put_on_hold", run_id,
                   {"awaiting": "decision_manager_T22"})


def list_proposals(db: AppDatabase, sources: list[str], *, status: str | None, page: int, page_size: int) -> dict[str, Any]:
    placeholders = ",".join("?" for _ in sources)
    where, params = f"source IN ({placeholders})", list(sources)
    if status:
        where += " AND status=?"
        params.append(status)
    total = db.one(f"SELECT count(*) AS n FROM retention.proposals WHERE {where}", params)["n"]
    items = db.rows(f"""SELECT proposal_id, proposal_version, status, status_reason, customer_key, source, offer_id,
        offer_label, cost, amount_unit, rank_score, is_simulated, run_id, created_at, updated_at
        FROM retention.proposals WHERE {where} ORDER BY created_at DESC, proposal_id LIMIT ? OFFSET ?""",
                        [*params, page_size, (page - 1) * page_size])
    return {"items": items, "meta": {"page": page, "page_size": page_size, "total": total}}


def events(db: AppDatabase, proposal_id: str) -> list[dict[str, Any]]:
    rows = db.rows("""SELECT proposal_version, event_type, actor, run_id, detail, created_at FROM retention.proposal_events
        WHERE proposal_id=? ORDER BY created_at, proposal_version""", (proposal_id,))
    for row in rows:
        row["detail"] = json.loads(row["detail"])
    return rows
