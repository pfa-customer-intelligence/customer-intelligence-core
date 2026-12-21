"""T23 - Campagnes : creation, ciblage par segment, budget et suivi.

Une campagne porte sur une seule source et un segment T15. Son budget est un plafond
de campagne independant du plafond de la source ; les propositions restent preparees
par T21, controlees individuellement et decidees par un manager (T22).
"""

import json
import uuid
from typing import Any

from app.agents.retention.decision import DecisionError
from app.appdb import CONFLICT_ERRORS, AppDatabase, now

CAMPAIGN_STATUSES = ("brouillon", "active", "cloturee")


def _event(db: AppDatabase, campaign_id: str, event_type: str, actor: str, detail: dict[str, Any]) -> None:
    db.execute("""INSERT INTO retention.campaign_events (campaign_event_id, campaign_id, event_type,
        actor, detail, created_at) VALUES (?, ?, ?, ?, ?, ?)""",
        (str(uuid.uuid4()), campaign_id, event_type, actor, json.dumps(detail), now()))


def _row(db: AppDatabase, campaign_id: str) -> dict[str, Any] | None:
    return db.one("SELECT * FROM retention.campaigns WHERE campaign_id=?", (campaign_id,))


def get_campaign(db: AppDatabase, campaign_id: str) -> dict[str, Any] | None:
    campaign = _row(db, campaign_id)
    if campaign is None:
        return None
    campaign["metrics"] = campaign_metrics(db, campaign_id)
    campaign["events"] = db.rows("""SELECT event_type, actor, detail, created_at
        FROM retention.campaign_events WHERE campaign_id=? ORDER BY created_at""", (campaign_id,))
    for event in campaign["events"]:
        event["detail"] = json.loads(event["detail"])
    return campaign


def create_campaign(db: AppDatabase, *, name: str, source: str, segment: str, budget_amount: float,
                    actor: str) -> dict[str, Any]:
    if source not in ("telco", "kkbox"):
        raise DecisionError(422, "source_not_supported", "Source hors perimetre de retention.")
    if budget_amount < 0:
        raise DecisionError(422, "invalid_budget", "Le budget doit etre positif ou nul.")
    campaign_id = str(uuid.uuid4())
    created = now()
    with db.transaction():
        db.execute("""INSERT INTO retention.campaigns (campaign_id, name, source, segment,
            budget_amount, amount_unit, status, created_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'source', 'brouillon', ?, ?, ?)""",
            (campaign_id, name.strip(), source, segment.strip(), float(budget_amount), actor, created, created))
        _event(db, campaign_id, "campaign_created", actor,
               {"name": name, "source": source, "segment": segment, "budget_amount": budget_amount})
    return get_campaign(db, campaign_id)


def list_campaigns(db: AppDatabase, sources: list[str], *, status: str | None,
                   page: int, page_size: int) -> dict[str, Any]:
    placeholders = ",".join("?" for _ in sources)
    where, params = f"source IN ({placeholders})", list(sources)
    if status:
        where += " AND status=?"
        params.append(status)
    total = db.one(f"SELECT count(*) AS n FROM retention.campaigns WHERE {where}", params)["n"]
    rows = db.rows(f"""SELECT * FROM retention.campaigns WHERE {where}
        ORDER BY created_at DESC LIMIT ? OFFSET ?""", [*params, page_size, (page - 1) * page_size])
    for row in rows:
        row["metrics"] = campaign_metrics(db, row["campaign_id"])
    return {"items": rows, "meta": {"page": page, "page_size": page_size, "total": total}}


def update_campaign(db: AppDatabase, campaign_id: str, *, actor: str, name: str | None = None,
                    segment: str | None = None, budget_amount: float | None = None,
                    status: str | None = None) -> dict[str, Any]:
    campaign = _row(db, campaign_id)
    if campaign is None:
        raise DecisionError(404, "not_found", "Campagne introuvable.")
    if status is not None and status not in CAMPAIGN_STATUSES:
        raise DecisionError(422, "invalid_status", "Statut de campagne invalide.")
    assignments, params, changes = ["updated_at=?"], [now()], {}
    for field, value in (("name", name), ("segment", segment), ("budget_amount", budget_amount),
                         ("status", status)):
        if value is not None:
            assignments.append(f"{field}=?")
            params.append(value)
            changes[field] = value
    params.append(campaign_id)
    try:
        with db.transaction():
            db.execute(f"UPDATE retention.campaigns SET {', '.join(assignments)} WHERE campaign_id=?", tuple(params))
            if budget_amount is not None and campaign_metrics(db, campaign_id)["engaged"] > budget_amount:
                raise DecisionError(409, "campaign_budget_exceeded", "Le plafond est inférieur aux engagements.")
            if status == "active" and not db.one("""SELECT 1 FROM retention.campaign_events
                WHERE campaign_id=? AND event_type='campaign_updated' AND detail LIKE '%"targeting_snapshot"%'""",
                (campaign_id,)):
                changes["targeting_snapshot"] = {"version": 1, "captured_at": now().isoformat(),
                    "source": campaign["source"], "segment": segment or campaign["segment"],
                    "proposals": [{field: row[field] for field in ("proposal_id", "proposal_version",
                                   "customer_key", "offer_id", "offer_version", "provenance")}
                                  for row in targeted_customers(db, campaign_id)]}
            _event(db, campaign_id, "campaign_updated", actor, changes)
    except CONFLICT_ERRORS as exc:
        raise DecisionError(409, "campaign_conflict", "Modification concurrente : rechargez.") from exc
    return get_campaign(db, campaign_id)


def targeted_customers(db: AppDatabase, campaign_id: str) -> list[dict[str, Any]]:
    campaign = _row(db, campaign_id)
    if campaign is None:
        raise DecisionError(404, "not_found", "Campagne introuvable.")
    # Ciblage sur les propositions existantes de la source et du segment (scores T15), sans Gold.
    segment_sql = "CAST(p.scores AS jsonb)->>'segment'" if db.postgres else "json_extract_string(p.scores, '$.segment')"
    return db.rows(f"""SELECT DISTINCT p.customer_key, p.scores, p.is_simulated, p.status,
         p.proposal_id, p.proposal_version, p.offer_id, p.offer_version, p.offer_label, p.cost,
         p.amount_unit, p.provenance
         FROM retention.proposals p
         WHERE p.source=? AND {segment_sql}=?
           AND p.status IN ('preparee', 'en_attente') AND (p.campaign_id IS NULL OR p.campaign_id=?)
         ORDER BY p.customer_key, p.proposal_id""", (campaign["source"], campaign["segment"], campaign_id))


def campaign_metrics(db: AppDatabase, campaign_id: str) -> dict[str, Any]:
    campaign = _row(db, campaign_id)
    if campaign is None:
        return {}
    row = db.one("""SELECT count(*) AS proposals,
        count(*) FILTER (WHERE status='en_attente') AS pending,
        count(*) FILTER (WHERE status='approuvee') AS approved,
        count(*) FILTER (WHERE status='refusee') AS refused,
        count(*) FILTER (WHERE status='a_reexaminer') AS review,
        COALESCE(sum(CASE WHEN status='approuvee' THEN cost ELSE 0 END), 0) AS engaged
        FROM retention.proposals WHERE campaign_id=?""", (campaign_id,))
    horizon_end = now()
    segment_sql = "CAST(p.scores AS jsonb)->>'segment'" if db.postgres else "json_extract_string(p.scores, '$.segment')"
    by_offer = db.rows(f"""SELECT p.offer_id, p.offer_version, {segment_sql} AS segment, count(*) AS proposals,
        count(t.ticket_id) AS tickets,
        count(t.ticket_id) FILTER (WHERE EXISTS (
            SELECT 1 FROM retention.ticket_results r
            WHERE r.ticket_id=t.ticket_id AND r.is_simulated=true AND r.created_at<=?
        )) AS tickets_with_simulated_result
        FROM retention.proposals p LEFT JOIN retention.tickets t ON t.proposal_id=p.proposal_id
        WHERE p.campaign_id=? GROUP BY p.offer_id, p.offer_version, {segment_sql}
        ORDER BY p.offer_id, p.offer_version, segment""",
        (horizon_end, campaign_id))
    return {"proposals": row["proposals"], "pending": row["pending"], "approved": row["approved"],
            "refused": row["refused"], "review": row["review"],
            "engaged": float(row["engaged"]), "budget_amount": float(campaign["budget_amount"]),
            "remaining": float(campaign["budget_amount"]) - float(row["engaged"]),
            "amount_unit": "source", "by_offer": by_offer,
            "contact_results": {"is_simulated": True, "provenance": "retention.ticket_results",
                                "unit": "tickets", "denominator": "tickets de la campagne par offre et segment",
                                "from": campaign["created_at"], "through": horizon_end}}


def campaign_proposals(db: AppDatabase, campaign_id: str, *, page: int,
                       page_size: int) -> dict[str, Any]:
    if _row(db, campaign_id) is None:
        raise DecisionError(404, "not_found", "Campagne introuvable.")
    total = db.one("SELECT count(*) AS n FROM retention.proposals WHERE campaign_id=?",
                   (campaign_id,))["n"]
    rows = db.rows("""SELECT proposal_id, customer_key, source, status, offer_id, offer_label,
        cost, amount_unit, is_simulated, proposal_version, created_at
        FROM retention.proposals WHERE campaign_id=? ORDER BY created_at DESC LIMIT ? OFFSET ?""",
        (campaign_id, page_size, (page - 1) * page_size))
    return {"items": rows, "meta": {"page": page, "page_size": page_size, "total": total},
            "metrics": campaign_metrics(db, campaign_id)}


def attach_campaign(db: AppDatabase, proposal_id: str, campaign_id: str, actor: str) -> dict[str, Any]:
    """Associe une proposition existante a une campagne, avec controles T23."""
    campaign = _row(db, campaign_id)
    if campaign is None:
        raise DecisionError(404, "not_found", "Campagne introuvable.")
    proposal = db.one("SELECT * FROM retention.proposals WHERE proposal_id=?", (proposal_id,))
    if proposal is None:
        raise DecisionError(404, "not_found", "Proposition introuvable.")
    if proposal["source"] != campaign["source"]:
        raise DecisionError(422, "source_mismatch", "La proposition n'appartient pas a la source de la campagne.")
    scores = json.loads(proposal["scores"])
    if scores.get("segment") != campaign["segment"]:
        raise DecisionError(422, "segment_mismatch", "La proposition n'appartient pas au segment cible.")
    if proposal["status"] not in ("preparee", "en_attente"):
        raise DecisionError(409, "invalid_transition", "Seule une proposition en attente peut rejoindre une campagne.")
    with db.transaction():
        attached = db.one("""UPDATE retention.proposals SET campaign_id=?, updated_at=?
            WHERE proposal_id=? AND campaign_id IS NULL AND status IN ('preparee', 'en_attente')
            RETURNING proposal_id""", (campaign_id, now(), proposal_id))
        if attached:
            _event(db, campaign_id, "proposal_attached", actor, {"proposal_id": proposal_id})
        else:
            current = db.one("SELECT campaign_id FROM retention.proposals WHERE proposal_id=?", (proposal_id,))
            if current["campaign_id"] != campaign_id:
                raise DecisionError(409, "campaign_conflict", "La proposition ne peut plus rejoindre cette campagne.")
    return {"proposal_id": proposal_id, "campaign_id": campaign_id, "attached": True}
