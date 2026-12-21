"""T23 - Campagnes : creation, ciblage par segment, budget et suivi.

Une campagne porte sur une seule source et un segment T15. Son budget est un plafond
de campagne independant du plafond de la source ; les propositions restent preparees
par T21, controlees individuellement et decidees par un manager (T22).
"""

import json
import math
import uuid
from contextlib import nullcontext
from typing import Any

from app.agents.retention.decision import DecisionError, _duckdb_decision_lock
from app.appdb import CONFLICT_ERRORS, AppDatabase, now
from models.segmentation.registry import RISK_VALUE_SEGMENTS

CAMPAIGN_STATUSES = ("brouillon", "active", "cloturee")
CAMPAIGN_SEGMENTS = {"telco": RISK_VALUE_SEGMENTS, "kkbox": RISK_VALUE_SEGMENTS}


def _event(db: AppDatabase, campaign_id: str, event_type: str, actor: str, detail: dict[str, Any]) -> None:
    db.execute("""INSERT INTO retention.campaign_events (campaign_event_id, campaign_id, event_type,
        actor, detail, created_at) VALUES (?, ?, ?, ?, ?, ?)""",
        (str(uuid.uuid4()), campaign_id, event_type, actor, json.dumps(detail), now()))


def _row(db: AppDatabase, campaign_id: str) -> dict[str, Any] | None:
    return db.one("SELECT * FROM retention.campaigns WHERE campaign_id=?", (campaign_id,))


def _validate_period(starts_at, ends_at) -> None:
    for value in (starts_at, ends_at):
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise DecisionError(422, "invalid_period", "Les dates de campagne doivent inclure leur fuseau horaire.")
    if starts_at is not None and ends_at is not None and starts_at >= ends_at:
        raise DecisionError(422, "invalid_period", "La date de fin doit suivre la date de début.")


def _validate_offers(source: str, offers) -> None:
    from models.offers.rules import load_catalog
    allowed_offers = {offer.id for offer in load_catalog().offers if source in offer.sources}
    if len(set(offers)) != len(offers) or set(offers) - allowed_offers:
        raise DecisionError(422, "invalid_offers", "Une offre configurée est indisponible pour cette source.")


def get_campaign(db: AppDatabase, campaign_id: str) -> dict[str, Any] | None:
    campaign = _row(db, campaign_id)
    if campaign is None:
        return None
    campaign["metrics"] = campaign_metrics(db, campaign_id)
    campaign["owner"] = campaign["owner"] or campaign["created_by"]
    campaign["eligible_offers"] = json.loads(campaign["eligible_offers"] or "[]")
    campaign["events"] = db.rows("""SELECT event_type, actor, detail, created_at
        FROM retention.campaign_events WHERE campaign_id=? ORDER BY created_at""", (campaign_id,))
    for event in campaign["events"]:
        event["detail"] = json.loads(event["detail"])
    return campaign


def create_campaign(db: AppDatabase, *, name: str, source: str, segment: str, budget_amount: float,
                    actor: str, starts_at=None, ends_at=None, owner=None, offers=()) -> dict[str, Any]:
    if source not in ("telco", "kkbox"):
        raise DecisionError(422, "source_not_supported", "Source hors perimetre de retention.")
    _validate_period(starts_at, ends_at)
    if segment not in CAMPAIGN_SEGMENTS[source]:
        raise DecisionError(422, "invalid_segment", "Segment hors contrat pour cette source.")
    _validate_offers(source, offers)
    if not math.isfinite(budget_amount) or budget_amount < 0:
        raise DecisionError(422, "invalid_budget", "Le budget doit être fini et positif ou nul.")
    campaign_id = str(uuid.uuid4())
    created = now()
    with db.transaction():
        db.execute("""INSERT INTO retention.campaigns (campaign_id, name, source, segment, starts_at,
            ends_at, owner, eligible_offers, budget_amount, amount_unit, status, created_by, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'source', 'brouillon', ?, ?, ?)""",
            (campaign_id, name.strip(), source, segment.strip(), starts_at, ends_at, owner or actor,
             json.dumps(list(offers)), float(budget_amount), actor, created, created))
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
                    status: str | None = None, starts_at=None, ends_at=None, owner=None, offers=None,
                    cleared_dates: frozenset[str] = frozenset()) -> dict[str, Any]:
    """Met à jour une campagne ; ``cleared_dates`` (starts_at, ends_at) efface ces dates en brouillon."""
    if cleared_dates - {"starts_at", "ends_at"}:
        raise DecisionError(422, "invalid_period", "Seules les dates de début et de fin peuvent être effacées.")
    starts_at = None if "starts_at" in cleared_dates else starts_at
    ends_at = None if "ends_at" in cleared_dates else ends_at
    if budget_amount is not None and (not math.isfinite(budget_amount) or budget_amount < 0):
        raise DecisionError(422, "invalid_budget", "Le budget doit être fini et positif ou nul.")
    if status is not None and status not in CAMPAIGN_STATUSES:
        raise DecisionError(422, "invalid_status", "Statut de campagne invalide.")
    assignments, params, changes = ["updated_at=?"], [now()], {}
    for field, value in (("name", name), ("segment", segment), ("budget_amount", budget_amount),
                         ("status", status), ("starts_at", starts_at), ("ends_at", ends_at), ("owner", owner)):
        if value is not None:
            assignments.append(f"{field}=?")
            params.append(value)
            changes[field] = value.isoformat() if hasattr(value, "isoformat") else value
    for field in sorted(cleared_dates):
        assignments.append(f"{field}=NULL")
        changes[field] = None
    try:
        with (nullcontext() if db.postgres else _duckdb_decision_lock), db.transaction():
            campaign = _locked_campaign(db, campaign_id)
            if segment is not None and segment not in CAMPAIGN_SEGMENTS[campaign["source"]]:
                raise DecisionError(422, "invalid_segment", "Segment hors contrat pour cette source.")
            if offers is not None:
                _validate_offers(campaign["source"], offers)
            transitions = {"brouillon": {"brouillon", "active", "cloturee"},
                           "active": {"active", "cloturee"}, "cloturee": {"cloturee"}}
            if status is not None and status not in transitions[campaign["status"]]:
                raise DecisionError(409, "invalid_campaign_transition", "Transition de campagne impossible.")
            effective_starts = starts_at if starts_at is not None or "starts_at" in cleared_dates else campaign["starts_at"]
            effective_ends = ends_at if ends_at is not None or "ends_at" in cleared_dates else campaign["ends_at"]
            _validate_period(effective_starts, effective_ends)
            if (any(value is not None for value in (segment, starts_at, ends_at, offers)) or cleared_dates) \
                    and campaign["status"] != "brouillon":
                raise DecisionError(409, "targeting_frozen", "Le ciblage est figé après activation.")
            if offers is not None:
                assignments.append("eligible_offers=?")
                params.append(json.dumps(list(offers)))
                changes["eligible_offers"] = list(offers)
            params.append(campaign_id)
            db.execute(f"UPDATE retention.campaigns SET {', '.join(assignments)} WHERE campaign_id=?", tuple(params))
            if budget_amount is not None and campaign_metrics(db, campaign_id)["engaged"] > budget_amount:
                raise DecisionError(409, "campaign_budget_exceeded", "Le plafond est inférieur aux engagements.")
            if status == "active" and campaign["status"] == "brouillon":
                changes["targeting_snapshot"] = {"version": 1, "captured_at": now().isoformat(),
                    "source": campaign["source"], "segment": segment or campaign["segment"],
                    "starts_at": effective_starts.isoformat() if effective_starts else None,
                    "ends_at": effective_ends.isoformat() if effective_ends else None,
                    "owner": owner or campaign["owner"] or campaign["created_by"],
                    "eligible_offers": list(offers) if offers is not None else json.loads(campaign["eligible_offers"] or "[]"),
                    "proposals": [{field: row[field] for field in ("proposal_id", "proposal_version",
                                   "customer_key", "offer_id", "offer_version", "provenance")}
                                   for row in targeted_customers(db, campaign_id, respect_snapshot=False)]}
            _event(db, campaign_id, "campaign_updated", actor, changes)
    except CONFLICT_ERRORS as exc:
        raise DecisionError(409, "campaign_conflict", "Modification concurrente : rechargez.") from exc
    return get_campaign(db, campaign_id)


def targeted_customers(db: AppDatabase, campaign_id: str, *, respect_snapshot: bool = True) -> list[dict[str, Any]]:
    campaign = _row(db, campaign_id)
    if campaign is None:
        raise DecisionError(404, "not_found", "Campagne introuvable.")
    # Ciblage sur les propositions existantes de la source et du segment (scores T15), sans Gold.
    segment_sql = "CAST(p.scores AS jsonb)->>'segment'" if db.postgres else "json_extract_string(p.scores, '$.segment')"
    rows = db.rows(f"""SELECT DISTINCT p.customer_key, p.scores, p.is_simulated, p.status,
         p.proposal_id, p.proposal_version, p.offer_id, p.offer_version, p.offer_label, p.cost,
         p.amount_unit, p.provenance, p.campaign_id
         FROM retention.proposals p
         WHERE p.source=? AND {segment_sql}=?
           AND p.status IN ('preparee', 'en_attente') AND (p.campaign_id IS NULL OR p.campaign_id=?)
         ORDER BY p.customer_key, p.proposal_id""", (campaign["source"], campaign["segment"], campaign_id))
    offers = set(json.loads(campaign["eligible_offers"] or "[]"))
    rows = [row for row in rows if not offers or row["offer_id"] in offers]
    if respect_snapshot and campaign["status"] == "active":
        snapshot = _targeting_snapshot(db, campaign_id)
        if snapshot is None:
            return []
        versions = {(item["proposal_id"], item["proposal_version"]) for item in snapshot["proposals"]}
        rows = [row for row in rows if (row["proposal_id"], row["proposal_version"]) in versions]
    return rows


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


def _locked_campaign(db: AppDatabase, campaign_id: str) -> dict[str, Any]:
    query = "SELECT * FROM retention.campaigns WHERE campaign_id=?"
    campaign = db.one(query + (" FOR UPDATE" if db.postgres else ""), (campaign_id,))
    if campaign is None:
        raise DecisionError(404, "not_found", "Campagne introuvable.")
    return campaign


def _targeting_snapshot(db: AppDatabase, campaign_id: str) -> dict[str, Any] | None:
    events = db.rows("""SELECT detail FROM retention.campaign_events
        WHERE campaign_id=? AND event_type='campaign_updated' ORDER BY created_at""", (campaign_id,))
    for event in events:
        snapshot = json.loads(event["detail"]).get("targeting_snapshot")
        if snapshot is not None:
            return snapshot
    return None


def attach_campaign(db: AppDatabase, proposal_id: str, campaign_id: str, actor: str) -> dict[str, Any]:
    """Associe une proposition T21 sans déplacer les propositions d'une autre campagne."""
    with (nullcontext() if db.postgres else _duckdb_decision_lock), db.transaction():
        # Comme pour une décision T22, on verrouille la proposition avant la campagne.
        query = "SELECT * FROM retention.proposals WHERE proposal_id=?"
        proposal = db.one(query + (" FOR UPDATE" if db.postgres else ""), (proposal_id,))
        if proposal is None:
            raise DecisionError(404, "not_found", "Proposition introuvable.")
        campaign = _locked_campaign(db, campaign_id)
        if proposal["campaign_id"] == campaign_id:
            if campaign["status"] == "cloturee":
                raise DecisionError(409, "campaign_closed", "La campagne est clôturée.")
            current_time = now()
            if campaign["starts_at"] is not None and current_time < campaign["starts_at"]:
                raise DecisionError(409, "campaign_not_started", "La campagne n'est pas encore ouverte.")
            if campaign["ends_at"] is not None and current_time >= campaign["ends_at"]:
                raise DecisionError(409, "campaign_ended", "La campagne est terminée.")
            if proposal["status"] not in ("preparee", "en_attente"):
                raise DecisionError(409, "invalid_transition", "La proposition ne peut plus rejoindre la campagne.")
            if campaign["status"] == "active":
                snapshot = _targeting_snapshot(db, campaign_id)
                if snapshot is None or not any(
                    row["proposal_id"] == proposal_id and row["proposal_version"] == proposal["proposal_version"]
                    for row in snapshot["proposals"]
                ):
                    raise DecisionError(409, "targeting_frozen", "Cette version est absente de l'instantané de ciblage.")
            return {"proposal_id": proposal_id, "campaign_id": campaign_id, "attached": True}
        if proposal["campaign_id"] is not None:
            raise DecisionError(409, "campaign_conflict", "La proposition appartient déjà à une campagne.")
        if campaign["status"] == "cloturee":
            raise DecisionError(409, "campaign_closed", "La campagne est clôturée.")
        current_time = now()
        if campaign["starts_at"] is not None and current_time < campaign["starts_at"]:
            raise DecisionError(409, "campaign_not_started", "La campagne n'est pas encore ouverte.")
        if campaign["ends_at"] is not None and current_time >= campaign["ends_at"]:
            raise DecisionError(409, "campaign_ended", "La campagne est terminée.")
        if proposal["source"] != campaign["source"]:
            raise DecisionError(422, "source_mismatch", "La proposition ne relève pas de la source de la campagne.")
        eligible_offers = json.loads(campaign["eligible_offers"] or "[]")
        if eligible_offers and proposal["offer_id"] not in eligible_offers:
            raise DecisionError(422, "offer_not_allowed", "L'offre n'est pas autorisée par cette campagne.")
        if json.loads(proposal["scores"]).get("segment") != campaign["segment"]:
            raise DecisionError(422, "segment_mismatch", "La proposition ne relève pas du segment cible.")
        if proposal["status"] not in ("preparee", "en_attente"):
            raise DecisionError(409, "invalid_transition", "La proposition ne peut plus rejoindre la campagne.")
        if campaign["status"] == "active":
            snapshot = _targeting_snapshot(db, campaign_id)
            if snapshot is None or not any(
                row["proposal_id"] == proposal_id and row["proposal_version"] == proposal["proposal_version"]
                for row in snapshot["proposals"]
            ):
                raise DecisionError(409, "targeting_frozen", "Cette version est absente de l'instantané de ciblage.")
        db.execute("UPDATE retention.proposals SET campaign_id=?, updated_at=? WHERE proposal_id=?",
                   (campaign_id, now(), proposal_id))
        _event(db, campaign_id, "proposal_attached", actor, {"proposal_id": proposal_id})
    return {"proposal_id": proposal_id, "campaign_id": campaign_id, "attached": True}
