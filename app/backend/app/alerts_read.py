"""T24 - Centre d'alertes internes : regles deterministes versionnees.

Les alertes sont calculees a la demande depuis les etats persistes T09 (publication),
T21 (propositions) et T22/T23 (tickets, budgets, campagnes). Aucune alerte n'est
inventee ni stockee : la regle, sa version et l'empreinte sont exposees avec chaque
resultat. Tout est filtre par les sources autorisees par le jeton (scopes).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.appdb import now
from app.gold import is_stale, publications, utc

RULES_PATH = Path(__file__).with_name("alerts_rules.json")
RULE_VERSION = "alerts_rules_v1"
SEVERITIES = ("haute", "moyenne", "basse")
SEVERITY_RANK = {value: index for index, value in enumerate(SEVERITIES)}
ALERT_STATUS = "active"


def load_rules() -> dict[str, Any]:
    rules = json.loads(RULES_PATH.read_text(encoding="utf-8"))
    if rules.get("schema_version") != RULE_VERSION or not isinstance(rules.get("rules"), list):
        raise ValueError("Jeu de regles d'alertes invalide.")
    return rules


def canonical_fingerprint(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


RULES = load_rules()
RULES_FINGERPRINT = canonical_fingerprint(RULES)
RULE_MAP = {rule["rule_id"]: rule for rule in RULES["rules"]}


def rule_definitions() -> list[dict[str, Any]]:
    return [
        {
            "rule_id": rule["rule_id"],
            "severity": rule["severity"],
            "origin": rule["origin"],
            "description": rule["description"],
            **({"threshold_days": rule["threshold_days"]} if "threshold_days" in rule else {}),
        }
        for rule in RULES["rules"]
    ]


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return utc(value).isoformat()
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def _alert_id(rule_id: str, source: str, resource_type: str, resource_id: str) -> str:
    raw = f"{RULE_VERSION}|{rule_id}|{source}|{resource_type}|{resource_id}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _alert(*, rule_id: str, source: str, resource_type: str, resource_id: str,
           title: str, message: str, occurred_at: Any = None,
           customer_key: str | None = None, details: dict[str, Any] | None = None,
           is_simulated: bool | None = None) -> dict[str, Any]:
    rule = RULE_MAP[rule_id]
    item = {
        "alert_id": _alert_id(rule_id, source, resource_type, resource_id),
        "rule_id": rule_id,
        "rule_version": RULE_VERSION,
        "rule_fingerprint": RULES_FINGERPRINT,
        "severity": rule["severity"],
        "status": ALERT_STATUS,
        "source": source,
        "resource_type": resource_type,
        "resource_id": resource_id,
        "customer_key": customer_key,
        "title": title,
        "message": message,
        "occurred_at": _iso(occurred_at),
        "details": details or {},
    }
    if is_simulated is not None:
        item["is_simulated"] = bool(is_simulated)
    return item


def publication_alerts(db_gold, sources: list[str], settings) -> list[dict[str, Any]]:
    published = publications(db_gold, sources)
    items: list[dict[str, Any]] = []
    for source in sources:
        if source not in published:
            items.append(_alert(
                rule_id="publication_missing", source=source, resource_type="source",
                resource_id=source, title=f"Aucun lot publié pour {source}",
                message=f"Aucun lot réussi et publié n'est disponible pour la source {source}.",
                details={"freshness_days": settings.freshness_days},
            ))
            continue
        info = published[source]
        if is_stale(info["published_at"], settings):
            items.append(_alert(
                rule_id="publication_stale", source=source, resource_type="source",
                resource_id=source, title=f"Publication périmée pour {source}",
                message=f"Le lot publié {info['batch_id']} dépasse le seuil de fraîcheur de {settings.freshness_days} jours.",
                occurred_at=info["published_at"],
                details={"batch_id": info["batch_id"], "published_at": _iso(info["published_at"]),
                         "data_origin": info.get("data_origin"), "freshness_days": settings.freshness_days},
            ))
    return items


def application_alerts(db, sources: list[str]) -> list[dict[str, Any]]:
    if not sources:
        return []
    placeholders = ",".join("?" for _ in sources)
    params = list(sources)
    current = now()
    items: list[dict[str, Any]] = []

    tickets = db.rows(f"""SELECT t.ticket_id, t.proposal_id, t.source, t.customer_key, t.owner,
            t.due_at, t.priority, t.status, p.is_simulated
        FROM retention.tickets t
        JOIN retention.proposals p ON p.proposal_id=t.proposal_id
        WHERE t.source IN ({placeholders}) AND t.status <> 'clos' AND t.due_at < ?""",
        [*params, current])
    for row in tickets:
        items.append(_alert(
            rule_id="ticket_overdue", source=row["source"], resource_type="ticket",
            resource_id=row["ticket_id"], customer_key=row["customer_key"],
            title=f"Ticket CRM en retard ({row['source']})",
            message=f"Le ticket {row['ticket_id']} est échu depuis le {_iso(row['due_at'])} et reste {row['status']}.",
            occurred_at=row["due_at"],
            details={"proposal_id": row["proposal_id"], "owner": row["owner"],
                     "priority": row["priority"], "ticket_status": row["status"]},
            is_simulated=row.get("is_simulated"),
        ))

    proposals = db.rows(f"""SELECT proposal_id, customer_key, source, status, status_reason,
            offer_id, updated_at, is_simulated
        FROM retention.proposals WHERE source IN ({placeholders}) AND status='preparee'""", params)
    for row in proposals:
        reason = row["status_reason"]
        items.append(_alert(
            rule_id="proposal_not_ready", source=row["source"], resource_type="proposal",
            resource_id=row["proposal_id"], customer_key=row["customer_key"],
            title=f"Proposition non prête ({row['source']})",
            message=f"La proposition {row['proposal_id']} reste à l'état preparee"
                    + (f" (motif : {reason})." if reason else "."),
            occurred_at=row["updated_at"],
            details={"status_reason": reason, "offer_id": row["offer_id"]},
            is_simulated=row.get("is_simulated"),
        ))

    threshold = int(RULE_MAP["proposal_pending_stale"].get("threshold_days", 7))
    cutoff = current - timedelta(days=threshold)
    pending = db.rows(f"""SELECT proposal_id, customer_key, source, offer_id, updated_at, created_at, is_simulated
        FROM retention.proposals
        WHERE source IN ({placeholders}) AND status='en_attente' AND updated_at < ?""",
        [*params, cutoff])
    for row in pending:
        waiting = max(0, int((utc(current) - utc(row["updated_at"])).total_seconds() // 86400))
        items.append(_alert(
            rule_id="proposal_pending_stale", source=row["source"], resource_type="proposal",
            resource_id=row["proposal_id"], customer_key=row["customer_key"],
            title=f"Décision manager en attente ({row['source']})",
            message=f"La proposition {row['proposal_id']} attend une décision depuis {waiting} jours (seuil {threshold}).",
            occurred_at=row["updated_at"],
            details={"offer_id": row["offer_id"], "waiting_days": waiting, "threshold_days": threshold},
            is_simulated=row.get("is_simulated"),
        ))

    budgets = db.rows(f"""SELECT c.source, c.cap_amount, c.updated_at,
            COALESCE(SUM(CASE WHEN d.budget_engaged=true THEN d.budget_amount ELSE 0 END), 0) AS engaged
        FROM retention.budget_caps c
        JOIN retention.proposals p ON p.source=c.source
        LEFT JOIN retention.proposal_decisions d ON d.proposal_id=p.proposal_id
        WHERE c.source IN ({placeholders})
        GROUP BY c.source, c.cap_amount, c.updated_at""", params)
    for row in budgets:
        cap, engaged = float(row["cap_amount"]), float(row["engaged"])
        if engaged > cap + 1e-9:
            items.append(_alert(
                rule_id="budget_cap_exceeded", source=row["source"], resource_type="source",
                resource_id=row["source"], title=f"Plafond budgétaire dépassé ({row['source']})",
                message=f"Les engagements {engaged:g} dépassent le plafond {cap:g} (unité de la source).",
                occurred_at=row["updated_at"],
                details={"cap_amount": cap, "engaged": engaged, "remaining": cap - engaged,
                         "amount_unit": "source"},
            ))

    campaigns = db.rows(f"""SELECT c.campaign_id, c.name, c.source, c.status, c.budget_amount,
            c.starts_at, c.ends_at, c.updated_at,
            COALESCE(SUM(CASE WHEN p.status='approuvee' THEN p.cost ELSE 0 END), 0) AS engaged
        FROM retention.campaigns c
        LEFT JOIN retention.proposals p ON p.campaign_id=c.campaign_id
        WHERE c.source IN ({placeholders})
        GROUP BY c.campaign_id, c.name, c.source, c.status, c.budget_amount,
                 c.starts_at, c.ends_at, c.updated_at""", params)
    for row in campaigns:
        cap, engaged = float(row["budget_amount"]), float(row["engaged"])
        if engaged > cap + 1e-9:
            items.append(_alert(
                rule_id="campaign_budget_exceeded", source=row["source"], resource_type="campaign",
                resource_id=row["campaign_id"],
                title=f"Budget de campagne dépassé ({row['name']})",
                message=f"Les engagements {engaged:g} dépassent le budget {cap:g} de la campagne {row['campaign_id']}.",
                occurred_at=row["updated_at"],
                details={"campaign_id": row["campaign_id"], "name": row["name"],
                         "budget_amount": cap, "engaged": engaged, "remaining": cap - engaged,
                         "campaign_status": row["status"], "amount_unit": "source"},
            ))
        if row["status"] == "active" and row["ends_at"] is not None and utc(row["ends_at"]) < utc(current):
            items.append(_alert(
                rule_id="campaign_expired_active", source=row["source"], resource_type="campaign",
                resource_id=row["campaign_id"],
                title=f"Campagne active expirée ({row['name']})",
                message=f"La campagne {row['campaign_id']} est encore active alors que sa date de fin ({_iso(row['ends_at'])}) est dépassée.",
                occurred_at=row["ends_at"],
                details={"campaign_id": row["campaign_id"], "name": row["name"],
                         "ends_at": _iso(row["ends_at"]), "campaign_status": row["status"]},
            ))
    return items


def build_alerts(db_gold, db_app, settings, sources: list[str]) -> list[dict[str, Any]]:
    alerts = publication_alerts(db_gold, sources, settings) + application_alerts(db_app, sources)
    alerts.sort(key=lambda item: (
        SEVERITY_RANK.get(item["severity"], len(SEVERITIES)),
        item["source"],
        item["rule_id"],
        item["occurred_at"] is None,
        -(utc(datetime.fromisoformat(item["occurred_at"])).timestamp()) if item["occurred_at"] else 0.0,
        item["alert_id"],
    ))
    return alerts


def filter_alerts(alerts: list[dict[str, Any]], *, source: str | None, severity: str | None,
                  rule: str | None) -> list[dict[str, Any]]:
    if rule is not None and rule not in RULE_MAP:
        raise ValueError("invalid_rule")
    result = alerts
    if source is not None:
        result = [item for item in result if item["source"] == source]
    if severity is not None:
        result = [item for item in result if item["severity"] == severity]
    if rule is not None:
        result = [item for item in result if item["rule_id"] == rule]
    return result


def paginate(items: list[dict[str, Any]], *, page: int, page_size: int) -> dict[str, Any]:
    start = (page - 1) * page_size
    return {
        "items": items[start:start + page_size],
        "meta": {"page": page, "page_size": page_size, "total": len(items)},
    }
