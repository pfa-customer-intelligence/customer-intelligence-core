"""Alertes de surveillance T26 compatibles avec le format T24.

Chaque alerte reprend les champs du centre d'alertes T24 (``alert_id`` SHA-256
deterministe, ``rule_id``, ``rule_version``, ``rule_fingerprint``, ``severity``,
``status``, ``source``, ``resource_type``, ``resource_id``, ``customer_key``,
``title``, ``message``, ``occurred_at``, ``details``) et ajoute les elements
attendus par T26/T27 : periode, cible variable/score, methode, valeur mesuree,
seuil, comparaison, reference de rapport et action d'investigation.

Aucune alerte n'est nominative : ``customer_key`` reste nul et aucun
identifiant client n'entre dans les details.
"""

from __future__ import annotations

import hashlib
from typing import Any

from .config import (
    ALERT_STATUS,
    RULES,
    RULE_VERSION,
    SEVERITIES,
    SEVERITY_RANK,
    rule_fingerprint,
)
from .inputs import Batch


def alert_id(
    rule_id: str,
    source: str,
    resource_type: str,
    resource_id: str,
    *,
    rule_version: str = RULE_VERSION,
) -> str:
    raw = f"{rule_version}|{rule_id}|{source}|{resource_type}|{resource_id}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _rule_context(rules: dict[str, Any] | None) -> tuple[dict[str, dict[str, Any]], str, str]:
    active = RULES if rules is None else rules
    entries = active.get("alert_rules")
    if not isinstance(entries, list) or not entries:
        raise ValueError("Catalogue alert_rules absent ou vide.")
    rule_map = {str(entry["rule_id"]): entry for entry in entries}
    fingerprint = rule_fingerprint(active)
    rule_version = str(active.get("schema_version") or RULE_VERSION)
    return rule_map, fingerprint, rule_version


def _target(
    finding: dict[str, Any],
    *,
    score_kind: str,
    batch: Batch,
) -> tuple[str, str, str | None]:
    role = str(finding.get("role") or "variable")
    column = finding.get("column")
    if role == "lot":
        return role, f"lot:{batch.batch_id}", None
    if role == "global":
        return role, "global", None
    if role == "score":
        return role, score_kind, None
    if column is None:
        return role, score_kind, None
    return role, str(column), str(column) if role == "variable" else None


def _summary_path(rule_id: str, role: str, batch_role: str, column: str | None) -> str:
    if rule_id == "derive_globale":
        return "/drift/global"
    if rule_id.startswith("derive_"):
        return f"/drift/columns/{column}"
    if rule_id == "effectif_insuffisant":
        return f"/quality/{batch_role}/schema"
    if rule_id == "degradation_performance":
        return f"/performance/degradation/checks/{column}"
    return f"/quality/{batch_role}/columns/{column}"


def build_alert(
    finding: dict[str, Any],
    *,
    reference: Batch,
    current: Batch,
    score_kind: str,
    source: str,
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rule_map, fingerprint, rule_version = _rule_context(rules)
    return _build_alert(
        finding,
        reference=reference,
        current=current,
        score_kind=score_kind,
        source=source,
        rule_map=rule_map,
        fingerprint=fingerprint,
        rule_version=rule_version,
    )


def _build_alert(
    finding: dict[str, Any],
    *,
    reference: Batch,
    current: Batch,
    score_kind: str,
    source: str,
    rule_map: dict[str, dict[str, Any]],
    fingerprint: str,
    rule_version: str,
) -> dict[str, Any]:
    rule_id = str(finding["rule_id"])
    if rule_id not in rule_map:
        raise ValueError(f"Regle d'alerte inconnue : {rule_id}.")
    rule = rule_map[rule_id]
    batch_role = str(finding.get("batch") or "current")
    batch = reference if batch_role == "reference" else current
    severity = str(finding["severity"])
    if severity not in SEVERITIES:
        raise ValueError(f"Severite invalide pour {rule_id} : {severity}.")
    role, target_name, variable = _target(finding, score_kind=score_kind, batch=batch)
    column = finding.get("column")
    resource_type = (
        "monitoring_lot" if role == "lot"
        else "monitoring_derive_globale" if role == "global"
        else "monitoring_performance" if role == "performance"
        else "monitoring_metrique"
    )
    resource_id = f"{batch.batch_id}:{target_name}"
    occurred_at = batch.period_end or current.period_end
    summary_path = _summary_path(rule_id, role, batch_role, str(column) if column is not None else None)
    section = (
        "drift" if rule_id.startswith("derive_")
        else "performance" if rule_id == "degradation_performance"
        else "quality"
    )
    report_ref = {
        "html": "evidently_report.html",
        "summary": "monitoring_summary.json",
        "alerts": "monitoring_alerts.json",
        "section": section,
        "summary_path": summary_path,
        "target": target_name,
    }
    period = {
        "batch_id": batch.batch_id,
        "batch_role": batch_role,
        "start": batch.period_start,
        "end": batch.period_end,
        "reference_batch_id": reference.batch_id,
        "current_batch_id": current.batch_id,
    }
    details = dict(finding.get("details") or {})
    details.setdefault("batch_id", batch.batch_id)
    details.setdefault("batch_role", batch_role)
    details.setdefault("score_kind", score_kind)
    details.setdefault("target_role", role)
    details.setdefault("target_name", target_name)
    details.setdefault("method", finding.get("method"))
    details.setdefault("measured_value", finding.get("measured_value"))
    details.setdefault("threshold", finding.get("threshold"))
    details.setdefault("comparison", finding.get("comparison"))
    details["period"] = period
    details["rule_description"] = rule["description"]
    details["report_ref"] = report_ref
    return {
        # Champs compatibles T24 (memes noms et memes semantiques).
        "alert_id": alert_id(
            rule_id, source, resource_type, resource_id, rule_version=rule_version,
        ),
        "rule_id": rule_id,
        "rule_version": rule_version,
        "rule_fingerprint": fingerprint,
        "severity": severity,
        "status": ALERT_STATUS,
        "source": source,
        "resource_type": resource_type,
        "resource_id": resource_id,
        "customer_key": None,
        "title": str(finding["title"]),
        "message": str(finding["message"]),
        "occurred_at": occurred_at,
        "details": details,
        # Champs T26/T27 explicites.
        "is_simulated": batch.data_origin != "observed",
        "period": period,
        "target_role": role,
        "target_name": target_name,
        "variable": variable,
        "score": score_kind,
        "method": finding.get("method"),
        "measured_value": finding.get("measured_value"),
        "threshold": finding.get("threshold"),
        "comparison": finding.get("comparison"),
        "action": str(finding.get("investigation_action") or ""),
        "report_ref": report_ref,
    }


def build_alerts(
    findings: list[dict[str, Any]],
    *,
    reference: Batch,
    current: Batch,
    score_kind: str,
    source: str,
    rules: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    rule_map, fingerprint, rule_version = _rule_context(rules)
    alerts = [
        _build_alert(
            finding,
            reference=reference,
            current=current,
            score_kind=score_kind,
            source=source,
            rule_map=rule_map,
            fingerprint=fingerprint,
            rule_version=rule_version,
        )
        for finding in findings
    ]
    alerts.sort(
        key=lambda item: (
            SEVERITY_RANK.get(item["severity"], len(SEVERITIES)),
            item["rule_id"],
            item["resource_type"],
            item["resource_id"],
            item["alert_id"],
        )
    )
    return alerts


def alert_counts(alerts: list[dict[str, Any]]) -> dict[str, int]:
    counts = {"total": len(alerts)}
    for severity in SEVERITIES:
        counts[severity] = sum(1 for alert in alerts if alert["severity"] == severity)
    return counts
