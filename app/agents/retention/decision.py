"""T22 - Décision humaine, engagement budgétaire et ticket CRM unique.

Seul un manager explicite décide. L'accord, l'engagement et la décision sont persistés
dans une transaction unique ; le ticket est créé ensuite avec reprise durable : une
panne entre l'accord et le ticket laisse une décision enregistrée que la reprise
complète sans doublon.
"""

import json
import math
import threading
import uuid
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from typing import Any

from app.agents.retention import store
from app.agents.retention.selection import recheck
from app.agents.retention.text import validate_text
from app.appdb import CONFLICT_ERRORS, FINAL_DECISION_STATUSES, AppDatabase, now

DECISION_RESULT = {"approuvee": "approved", "refusee": "refused", "a_reexaminer": "review_requested"}
DEFAULT_TICKET_DUE_DAYS = 7
DEFAULT_TICKET_PRIORITY = "moyenne"
_duckdb_decision_lock = threading.Lock()


class DecisionError(Exception):
    """Conflit métier de décision, exposé en erreur API explicite."""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _get_decision(db: AppDatabase, proposal_id: str, version: int) -> dict[str, Any] | None:
    return db.one("SELECT * FROM retention.proposal_decisions WHERE proposal_id=? AND proposal_version=?",
                  (proposal_id, version))


def _ticket(db: AppDatabase, proposal_id: str) -> dict[str, Any] | None:
    return db.one("SELECT * FROM retention.tickets WHERE proposal_id=?", (proposal_id,))


def _record_error(db: AppDatabase, decision_id: str, code: str | None, detail: str | None) -> None:
    db.execute("UPDATE retention.proposal_decisions SET error_code=?, error_detail=? WHERE decision_id=?",
               (code, (detail or "")[:500] or None, decision_id))


def _freshness_reasons(proposal: dict[str, Any], reference: datetime, max_age_days: int) -> list[str]:
    scores = proposal["scores"] or {}
    reasons = []
    for field in ("prediction_at", "as_of"):
        value = scores.get(field)
        if not value:
            reasons.append(f"missing_{field}")
            continue
        try:
            day = datetime.fromisoformat(str(value)[:10]).replace(tzinfo=timezone.utc)
        except ValueError:
            reasons.append(f"invalid_{field}")
            continue
        if day.date() > reference.date():
            reasons.append(f"future_{field}")
        elif (reference - day).days > max_age_days:
            reasons.append(f"stale_{field}")
    return reasons


def _offer_reasons(proposal: dict[str, Any], reference: datetime) -> list[str]:
    from models.offers.rules import load_catalog

    offer = next((item for item in load_catalog().offers if item.id == proposal["offer_id"]), None)
    if offer is None:
        return ["offer_not_found"]
    reasons = []
    if offer.version != proposal["offer_version"]:
        reasons.append("offer_version_changed")
    if offer.cost_for(proposal["source"]) != proposal["cost"]:
        reasons.append("offer_cost_changed")
    day = reference.date()
    if offer.valid_from > day:
        reasons.append("offer_not_yet_valid")
    if day > offer.valid_until:
        reasons.append("offer_expired")
    return reasons


def validate_approval(proposal: dict[str, Any], reference: datetime) -> list[str]:
    """Contrôles obligatoires avant approbation : état, texte, fraîcheur, éligibilité, offre."""
    from models.offers.rules import load_rules

    if proposal["status"] != "en_attente":
        return ["proposal_not_awaiting_decision"]
    reasons = []
    if proposal.get("justification") is None or proposal.get("texte_commercial") is None:
        reasons.append("missing_validated_text")
    rules = load_rules()
    max_age = int(rules.eligibility_defaults.get("max_score_age_days", 30))
    reasons.extend(_freshness_reasons(proposal, reference, max_age))
    reasons.extend(_offer_reasons(proposal, reference))
    reasons.extend(recheck({
        "source": proposal["source"],
        "offer_id": proposal["offer_id"],
        "offer_version": proposal["offer_version"],
        "rules_fingerprint": proposal["rules_fingerprint"],
        "input_fingerprint": proposal["input_fingerprint"],
        "input_snapshot": proposal["input_snapshot"],
    }))
    return reasons


def _cap(db: AppDatabase, source: str, *, lock: bool = False) -> float | None:
    query = "SELECT cap_amount FROM retention.budget_caps WHERE source=?"
    if lock and db.postgres:
        query += " FOR UPDATE"
    row = db.one(query, (source,))
    return None if row is None else float(row["cap_amount"])


def _engaged(db: AppDatabase, source: str) -> float:
    row = db.one("""SELECT COALESCE(SUM(d.budget_amount), 0) AS total
        FROM retention.proposal_decisions d
        JOIN retention.proposals p ON p.proposal_id = d.proposal_id
        WHERE p.source=? AND d.budget_engaged=true""", (source,))
    return float(row["total"])


def _decision_payload(db: AppDatabase, decision: dict[str, Any], proposal: dict[str, Any], outcome: str) -> dict[str, Any]:
    ticket = _ticket(db, proposal["proposal_id"])
    return {
        "outcome": outcome,
        "decision": DECISION_RESULT[decision["decision"]],
        "decision_id": decision["decision_id"],
        "proposal_id": proposal["proposal_id"],
        "proposal_version": decision["proposal_version"],
        "status": decision["decision"],
        "decided_by": decision["decided_by"],
        "decided_at": decision["decided_at"],
        "budget_engaged": bool(decision["budget_engaged"]),
        "budget_amount": float(decision["budget_amount"]),
        "amount_unit": decision["amount_unit"],
        "ticket_id": ticket["ticket_id"] if ticket else None,
        "error_code": decision.get("error_code"),
    }


def _release_active(db: AppDatabase, proposal_id: str, customer_key: str) -> None:
    db.execute("DELETE FROM retention.active_proposals WHERE proposal_id=? AND customer_key=? AND usage='retention'",
               (proposal_id, customer_key))


def _update_status(db: AppDatabase, proposal: dict[str, Any], status: str, *, reason: str | None,
                   budget_engaged: bool, actor: str, event_type: str, detail: dict[str, Any]) -> None:
    updated = db.rows("""UPDATE retention.proposals SET status=?, status_reason=?, budget_engaged=?, updated_at=?
        WHERE proposal_id=? AND proposal_version=? AND status='en_attente' RETURNING proposal_id""",
                     (status, reason, budget_engaged, now(), proposal["proposal_id"], proposal["proposal_version"]))
    if not updated:
        raise DecisionError(409, "version_conflict", "La proposition a changé : rechargez-la avant de décider.")
    store.add_event(db, proposal["proposal_id"], proposal["proposal_version"], event_type, None, detail, actor=actor)


def decide(db: AppDatabase, proposal_id: str, *, decision: str, expected_version: int, actor: str,
           reason: str | None = None, reference: datetime | None = None) -> dict[str, Any]:
    """Décision idempotente d'une proposition en_attente."""
    if decision not in DECISION_RESULT:
        raise DecisionError(422, "invalid_decision", "Décision attendue : approuvee, refusee ou a_reexaminer.")
    reference = reference or now()
    try:
        with (nullcontext() if db.postgres else _duckdb_decision_lock), db.transaction():
            if db.postgres:
                db.one("SELECT proposal_id FROM retention.proposals WHERE proposal_id=? FOR UPDATE", (proposal_id,))
            proposal = store.get_proposal(db, proposal_id)
            if proposal is None:
                raise DecisionError(404, "not_found", "Proposition introuvable.")
            existing = _get_decision(db, proposal_id, expected_version)
            if existing is not None:
                if existing["decision"] == decision and existing["reason"] == reason:
                    return _decision_payload(db, existing, proposal, "replayed")
                raise DecisionError(409, "decision_conflict", "Cette version a déjà reçu une autre décision.")
            if int(proposal["proposal_version"]) != int(expected_version):
                raise DecisionError(409, "version_conflict", "Version de proposition périmée.")
            if proposal["status"] != "en_attente":
                raise DecisionError(409, "invalid_transition", "Seule une proposition en attente peut être décidée.")
            if decision == "approuvee":
                reasons = validate_approval(proposal, reference)
                if reasons:
                    raise DecisionError(409, "approval_preconditions_failed", ",".join(reasons))
                cap = _cap(db, proposal["source"], lock=True)
                if cap is None:
                    raise DecisionError(409, "budget_cap_missing", "Aucun plafond budgétaire n'est défini pour la source.")
                engaged = _engaged(db, proposal["source"])
                if engaged + float(proposal["cost"]) > cap + 1e-9:
                    raise DecisionError(409, "budget_exceeded", "Plafond budgétaire de la source dépassé.")
                campaign_id = proposal.get("campaign_id")
                if campaign_id:
                    query = "SELECT budget_amount, status, starts_at, ends_at FROM retention.campaigns WHERE campaign_id=? AND source=?"
                    if db.postgres:
                        query += " FOR UPDATE"
                    campaign = db.one(query, (campaign_id, proposal["source"]))
                    if campaign is None or campaign["status"] != "active":
                        raise DecisionError(409, "campaign_inactive", "La campagne doit être active pour approuver.")
                    if campaign["starts_at"] is not None and reference < campaign["starts_at"]:
                        raise DecisionError(409, "campaign_not_started", "La campagne n'est pas encore ouverte.")
                    if campaign["ends_at"] is not None and reference >= campaign["ends_at"]:
                        raise DecisionError(409, "campaign_ended", "La campagne est terminée.")
                    committed = db.one("""SELECT COALESCE(SUM(d.budget_amount), 0) AS total
                        FROM retention.proposal_decisions d JOIN retention.proposals p USING (proposal_id)
                        WHERE p.campaign_id=? AND d.budget_engaged=true""", (campaign_id,))["total"]
                    if committed + float(proposal["cost"]) > campaign["budget_amount"] + 1e-9:
                        raise DecisionError(409, "campaign_budget_exceeded", "Plafond de la campagne dépassé.")
                budget_amount, budget_engaged, reason_value = float(proposal["cost"]), True, None
                status, event_type = "approuvee", "decision_approved"
            elif decision == "refusee":
                budget_amount, budget_engaged = 0.0, False
                status, event_type, reason_value = "refusee", "decision_refused", reason
            else:
                budget_amount, budget_engaged = 0.0, False
                status, event_type, reason_value = "a_reexaminer", "decision_review_requested", reason
            _update_status(db, proposal, status, reason=reason_value, budget_engaged=budget_engaged,
                           actor=actor, event_type=event_type, detail={"decision": decision, "reason": reason})
            if decision in FINAL_DECISION_STATUSES:
                _release_active(db, proposal_id, proposal["customer_key"])
            decision_id = str(uuid.uuid4())
            db.execute("""INSERT INTO retention.proposal_decisions (decision_id, proposal_id, proposal_version,
                decision, decided_by, decided_at, reason, budget_amount, amount_unit, budget_engaged,
                idempotency_key, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'source', ?, ?, ?)""",
                (decision_id, proposal_id, expected_version, decision, actor, reference, reason,
                 budget_amount, budget_engaged, f"{proposal_id}:{expected_version}:{decision}", reference))
            record = _get_decision(db, proposal_id, expected_version)
            return _decision_payload(db, record, {**proposal, "status": status}, "created")
    except CONFLICT_ERRORS as exc:
        with db.transaction():
            existing = _get_decision(db, proposal_id, expected_version)
        if existing is not None and existing["decision"] == decision and existing["reason"] == reason:
            proposal = store.get_proposal(db, proposal_id)
            return _decision_payload(db, existing, proposal, "replayed")
        raise DecisionError(409, "decision_conflict", "Décision concurrente : rechargez la proposition.") from exc


def ensure_ticket(db: AppDatabase, proposal_id: str, *, owner: str | None = None, due_at: datetime | None = None,
                  priority: str | None = None, actor: str = "system") -> dict[str, Any]:
    """Crée le ticket unique d'une proposition approuvée ; réutilise l'accord enregistré."""
    existing = _ticket(db, proposal_id)
    if existing:
        return existing
    proposal = store.get_proposal(db, proposal_id)
    if proposal is None:
        raise DecisionError(404, "not_found", "Proposition introuvable.")
    decision = _get_decision(db, proposal_id, proposal["proposal_version"])
    if decision is None or decision["decision"] != "approuvee":
        raise DecisionError(409, "no_approval", "Aucun accord enregistré pour cette proposition.")
    ticket_id = str(uuid.uuid4())
    created = now()
    owner = owner or decision["decided_by"]
    due_at = due_at or created + timedelta(days=DEFAULT_TICKET_DUE_DAYS)
    priority = priority or DEFAULT_TICKET_PRIORITY
    try:
        with db.transaction():
            db.execute("""INSERT INTO retention.tickets (ticket_id, proposal_id, decision_id, source, customer_key,
                owner, due_at, priority, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ouvert', ?, ?)""",
                (ticket_id, proposal_id, decision["decision_id"], proposal["source"], proposal["customer_key"],
                 owner, due_at, priority, created, created))
            db.execute("""INSERT INTO retention.ticket_events (ticket_event_id, ticket_id, event_type, actor, detail,
                created_at) VALUES (?, ?, 'ticket_created', ?, ?, ?)""",
                (str(uuid.uuid4()), ticket_id, actor, store.dumps({"from_decision": decision["decision_id"]}), created))
    except CONFLICT_ERRORS:
        existing = _ticket(db, proposal_id)
        if existing:
            return existing
        raise
    return _ticket(db, proposal_id)


def record_ticket_failure(db: AppDatabase, proposal_id: str, code: str, *, actor: str) -> None:
    """Conserve la trace de l'échec de création du ticket sur l'accord enregistré."""
    with db.transaction():
        proposal = store.get_proposal(db, proposal_id)
        if proposal is None:
            return
        decision = _get_decision(db, proposal_id, proposal["proposal_version"])
        if decision is not None:
            _record_error(db, decision["decision_id"], code, None)
            store.add_event(db, proposal_id, proposal["proposal_version"], "ticket_creation_failed", None,
                            {"code": code, "decision_id": decision["decision_id"]}, actor=actor)


def recover_ticket(db: AppDatabase, proposal_id: str, *, actor: str, owner: str | None = None,
                   due_at: datetime | None = None, priority: str | None = None) -> dict[str, Any]:
    """Reprise durable après panne entre l'accord et le ticket : même proposition, même accord."""
    try:
        ticket = ensure_ticket(db, proposal_id, actor=actor, owner=owner, due_at=due_at, priority=priority)
    except DecisionError:
        raise
    except Exception as exc:
        record_ticket_failure(db, proposal_id, "ticket_creation_failed", actor=actor)
        raise DecisionError(503, "ticket_creation_failed", "Création du ticket impossible ; réessayez.") from exc
    with db.transaction():
        proposal = store.get_proposal(db, proposal_id)
        decision = _get_decision(db, proposal_id, proposal["proposal_version"])
        if decision:
            _record_error(db, decision["decision_id"], None, None)
            db.execute("""INSERT INTO retention.ticket_events (ticket_event_id, ticket_id, event_type, actor, detail,
                created_at) VALUES (?, ?, 'ticket_recovered', ?, ?, ?)""",
                (str(uuid.uuid4()), ticket["ticket_id"], actor,
                 store.dumps({"reused_decision": decision["decision_id"]}), now()))
    return ticket


def revise(db: AppDatabase, proposal_id: str, *, expected_version: int, actor: str, reason: str,
           offer_id: str | None = None, justification: str | None = None,
           texte_commercial: str | None = None) -> dict[str, Any]:
    """Modification substantielle : nouvelle version, retour en attente et nouvel accord requis."""
    from models.offers.rules import load_catalog

    try:
        with db.transaction():
            proposal = store.get_proposal(db, proposal_id)
            if proposal is None:
                raise DecisionError(404, "not_found", "Proposition introuvable.")
            if int(proposal["proposal_version"]) != int(expected_version):
                raise DecisionError(409, "version_conflict", "Version de proposition périmée.")
            if proposal["status"] not in ("a_reexaminer", "en_attente"):
                raise DecisionError(409, "invalid_transition", "Seule une proposition à réexaminer peut être modifiée.")
            assignments = ["status='en_attente'", "status_reason=NULL", "budget_engaged=false",
                           "justification=?", "texte_commercial=?", "updated_at=?"]
            params: list[Any] = [justification or proposal["justification"],
                                 texte_commercial or proposal["texte_commercial"], now()]
            detail: dict[str, Any] = {"reason": reason}
            if offer_id is not None and offer_id != proposal["offer_id"]:
                offer = next((item for item in load_catalog().offers if item.id == offer_id), None)
                if offer is None or proposal["source"] not in offer.sources:
                    raise DecisionError(422, "offer_not_available", "Offre indisponible pour cette source.")
                offer_reasons = recheck({
                    "source": proposal["source"],
                    "offer_id": offer.id,
                    "offer_version": offer.version,
                    "rules_fingerprint": proposal["rules_fingerprint"],
                    "input_fingerprint": proposal["input_fingerprint"],
                    "input_snapshot": proposal["input_snapshot"],
                })
                if offer_reasons:
                    raise DecisionError(409, "offer_not_eligible", ",".join(offer_reasons))
                assignments.extend(["offer_id=?", "offer_version=?", "offer_label=?", "cost=?"])
                params.extend([offer.id, offer.version, offer.label, offer.cost_for(proposal["source"])])
                detail["offer_id"] = offer.id
            if justification is not None or texte_commercial is not None or "offer_id" in detail:
                revised_proposal = dict(proposal)
                if "offer_id" in detail:
                    revised_proposal.update(offer_label=offer.label, cost=offer.cost_for(proposal["source"]),
                                            hypothetical_retention_lift=offer.hypothetical_retention_lift)
                    assignments.extend(["assumption=?", "hypothetical_retention_lift=?"])
                    params.extend([offer.assumption, offer.hypothetical_retention_lift])
                _, issues = validate_text(store.dumps({"justification": params[0],
                                                      "texte_commercial": params[1]}), revised_proposal)
                if issues:
                    raise DecisionError(422, "invalid_proposal_text", ",".join(issues))
            version = int(proposal["proposal_version"]) + 1
            assignments.append("proposal_version=?")
            params.append(version)
            params.extend([proposal_id, proposal["proposal_version"]])
            updated = db.rows(f"""UPDATE retention.proposals SET {', '.join(assignments)}
                WHERE proposal_id=? AND proposal_version=? RETURNING proposal_id""", tuple(params))
            if not updated:
                raise DecisionError(409, "version_conflict", "Version de proposition périmée.")
            active = db.one("""SELECT proposal_id FROM retention.active_proposals
                WHERE customer_key=? AND usage='retention'""", (proposal["customer_key"],))
            if active is None or active["proposal_id"] != proposal_id:
                raise DecisionError(409, "active_proposal_conflict", "La proposition ne détient plus le verrou actif.")
            store.add_event(db, proposal_id, version, "proposal_revised", None,
                            {**detail, "new_version": version, "requires_new_approval": True}, actor=actor)
            return {"proposal_id": proposal_id, "proposal_version": version, "status": "en_attente"}
    except CONFLICT_ERRORS as exc:
        raise DecisionError(409, "version_conflict", "Modification concurrente : rechargez la proposition.") from exc


def list_tickets(db: AppDatabase, sources: list[str], *, owner: str | None, status: str | None,
                 late: bool | None, page: int, page_size: int) -> dict[str, Any]:
    placeholders = ",".join("?" for _ in sources)
    where, params = f"t.source IN ({placeholders})", list(sources)
    if owner:
        where += " AND t.owner=?"
        params.append(owner)
    if status:
        where += " AND t.status=?"
        params.append(status)
    if late is True:
        where += " AND t.status != 'clos' AND t.due_at < ?"
        params.append(now())
    total = db.one(f"SELECT count(*) AS n FROM retention.tickets t WHERE {where}", params)["n"]
    rows = db.rows(f"""SELECT t.*, p.offer_label, p.cost, p.amount_unit, p.is_simulated, p.customer_key AS customer,
        CASE WHEN t.status != 'clos' AND t.due_at < ? THEN true ELSE false END AS late
        FROM retention.tickets t JOIN retention.proposals p ON p.proposal_id=t.proposal_id
        WHERE {where} ORDER BY t.due_at, t.created_at LIMIT ? OFFSET ?""",
                   [now(), *params, page_size, (page - 1) * page_size])
    return {"items": rows, "meta": {"page": page, "page_size": page_size, "total": total}}


def ticket_detail(db: AppDatabase, ticket_id: str) -> dict[str, Any] | None:
    ticket = db.one("""SELECT t.*, p.offer_id, p.offer_label, p.cost, p.amount_unit, p.is_simulated,
        p.proposal_version, p.status AS proposal_status, p.customer_key, p.justification, p.texte_commercial,
        d.decision, d.decided_by, d.decided_at, d.budget_amount, d.budget_engaged, d.error_code, d.error_detail
        FROM retention.tickets t JOIN retention.proposals p ON p.proposal_id=t.proposal_id
        JOIN retention.proposal_decisions d ON d.decision_id=t.decision_id WHERE t.ticket_id=?""", (ticket_id,))
    if ticket is None:
        return None
    ticket["late"] = ticket["status"] != "clos" and ticket["due_at"] < now()
    ticket["events"] = db.rows("""SELECT event_type, actor, detail, created_at FROM retention.ticket_events
        WHERE ticket_id=? ORDER BY created_at""", (ticket_id,))
    for event in ticket["events"]:
        event["detail"] = json.loads(event["detail"])
    ticket["results"] = db.rows("""SELECT result_id, outcome, comment, is_simulated, actor, created_at
        FROM retention.ticket_results WHERE ticket_id=? ORDER BY created_at""", (ticket_id,))
    return ticket


def update_ticket(db: AppDatabase, ticket_id: str, *, actor: str, owner: str | None = None,
                  due_at: datetime | None = None, priority: str | None = None, status: str | None = None,
                  comment: str | None = None) -> dict[str, Any] | None:
    current = db.one("SELECT * FROM retention.tickets WHERE ticket_id=?", (ticket_id,))
    if current is None:
        return None
    assignments = ["updated_at=?"]
    params: list[Any] = [now()]
    changes: dict[str, Any] = {}
    for field, value in (("owner", owner), ("due_at", due_at), ("priority", priority), ("status", status)):
        if value is not None:
            assignments.append(f"{field}=?")
            params.append(value)
            changes[field] = value.isoformat() if isinstance(value, datetime) else value
    if comment:
        changes["comment"] = comment
    params.append(ticket_id)
    with db.transaction():
        db.execute(f"UPDATE retention.tickets SET {', '.join(assignments)} WHERE ticket_id=?", tuple(params))
        event_type = "ticket_comment" if comment and set(changes) == {"comment"} else "ticket_updated"
        db.execute("""INSERT INTO retention.ticket_events (ticket_event_id, ticket_id, event_type, actor, detail,
            created_at) VALUES (?, ?, ?, ?, ?, ?)""",
            (str(uuid.uuid4()), ticket_id, event_type, actor, store.dumps(changes), now()))
    return ticket_detail(db, ticket_id)


def add_contact_result(db: AppDatabase, ticket_id: str, *, outcome: str, comment: str | None,
                       actor: str) -> dict[str, Any] | None:
    ticket = db.one("SELECT proposal_id FROM retention.tickets WHERE ticket_id=?", (ticket_id,))
    if ticket is None:
        return None
    result_id = str(uuid.uuid4())
    with db.transaction():
        db.execute("""INSERT INTO retention.ticket_results (result_id, ticket_id, proposal_id, outcome, comment,
            is_simulated, actor, created_at) VALUES (?, ?, ?, ?, ?, true, ?, ?)""",
            (result_id, ticket_id, ticket["proposal_id"], outcome, comment, actor, now()))
        db.execute("""INSERT INTO retention.ticket_events (ticket_event_id, ticket_id, event_type, actor, detail,
            created_at) VALUES (?, ?, 'contact_result_simulated', ?, ?, ?)""",
            (str(uuid.uuid4()), ticket_id, actor, store.dumps({"outcome": outcome, "is_simulated": True}), now()))
    return db.one("SELECT * FROM retention.ticket_results WHERE result_id=?", (result_id,))


def set_budget_cap(db: AppDatabase, source: str, cap_amount: float, actor: str) -> dict[str, Any]:
    if not math.isfinite(cap_amount) or cap_amount < 0:
        raise DecisionError(422, "invalid_cap", "Le plafond doit être positif ou nul.")
    with (nullcontext() if db.postgres else _duckdb_decision_lock), db.transaction():
        db.execute("""INSERT INTO retention.budget_caps (source, cap_amount, amount_unit, updated_by, updated_at)
            VALUES (?, ?, 'source', ?, ?) ON CONFLICT (source) DO UPDATE SET cap_amount=excluded.cap_amount,
            updated_by=excluded.updated_by, updated_at=excluded.updated_at""", (source, cap_amount, actor, now()))
        if _engaged(db, source) > cap_amount:
            raise DecisionError(409, "budget_exceeded", "Le plafond est inférieur aux engagements de la source.")
    return {"source": source, "cap_amount": cap_amount, "amount_unit": "source"}


def budget_state(db: AppDatabase, source: str) -> dict[str, Any]:
    cap = _cap(db, source)
    engaged = _engaged(db, source)
    return {"source": source, "cap_amount": cap, "engaged": engaged,
            "remaining": None if cap is None else cap - engaged, "amount_unit": "source"}
