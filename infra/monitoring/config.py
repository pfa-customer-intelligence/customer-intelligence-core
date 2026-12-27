"""Parametres de surveillance centralises et versionnes (monitoring_rules_v1)."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

RULES_PATH = Path(__file__).with_name("monitoring_rules.json")
RULE_VERSION = "monitoring_rules_v1"
SUMMARY_SCHEMA_VERSION = "monitoring_summary_v1"
ALERTS_SCHEMA_VERSION = "monitoring_alerts_v1"
ERROR_SCHEMA_VERSION = "monitoring_error_v1"
SEVERITIES = ("haute", "moyenne", "basse")
SEVERITY_RANK = {value: index for index, value in enumerate(SEVERITIES)}
ALERT_STATUS = "active"

REQUIRED_ALERT_RULES = (
    "derive_variable",
    "derive_score",
    "derive_classe_predite",
    "derive_globale",
    "effectif_insuffisant",
    "taux_valeurs_manquantes_depasse",
    "colonne_entierement_nulle",
    "score_absent",
    "degradation_performance",
)
DEGRADATION_EVALUATIONS = ("binary", "regression", "multiclass")
DEGRADATION_DIRECTIONS = ("higher_is_better", "lower_is_better")
DEGRADATION_FORMS = ("absolute", "relative")


def canonical_fingerprint(value: Any) -> str:
    """Empreinte SHA-256 canonique, comme le jeu de regles T24."""
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _require_section(rules: dict[str, Any], section: str, keys: tuple[str, ...]) -> None:
    data = rules.get(section)
    if not isinstance(data, dict):
        raise ValueError(f"Section de parametres absente : {section}.")
    missing = [key for key in keys if key not in data]
    if missing:
        raise ValueError(f"Parametres absents dans {section} : {', '.join(missing)}.")


def load_rules(path: Path | None = None) -> dict[str, Any]:
    source = Path(path) if path is not None else RULES_PATH
    rules = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(rules, dict) or rules.get("schema_version") != RULE_VERSION:
        raise ValueError("Jeu de parametres de surveillance invalide.")
    _require_section(
        rules,
        "drift",
        (
            "numerical", "categorical", "probability",
            "variable_severity", "score_severity", "predicted_label_severity",
            "global_share_threshold", "global_comparison", "global_scope_roles",
            "global_min_evaluated_columns", "global_severity",
        ),
    )
    _require_section(
        rules,
        "quality",
        (
            "min_rows", "min_rows_severity", "max_missing_rate",
            "max_missing_rate_increase", "missing_rate_severity", "all_null_severity",
            "score_absent_severity",
        ),
    )
    increase = rules["quality"]["max_missing_rate_increase"]
    if (not isinstance(increase, (int, float)) or isinstance(increase, bool)
            or not math.isfinite(increase) or increase < 0):
        raise ValueError("Parametre max_missing_rate_increase invalide dans quality.")
    _require_section(
        rules,
        "performance",
        ("min_matured_samples", "default_decision_threshold", "degradation"),
    )
    degradation = rules["performance"].get("degradation")
    if not isinstance(degradation, dict):
        raise ValueError("Parametres de degradation de performance absents.")
    for key in ("rule_id", "enabled", "min_matured_samples", "comparison",
                "metric_direction", "metrics", "severity"):
        if key not in degradation:
            raise ValueError(f"Parametre de degradation absent : {key}.")
    if degradation["rule_id"] != "degradation_performance":
        raise ValueError("Regle de degradation de performance invalide.")
    if degradation["severity"] not in SEVERITIES:
        raise ValueError("Severite de degradation de performance invalide.")
    if degradation["comparison"] != ">=":
        raise ValueError("Comparaison de degradation de performance invalide.")
    if int(degradation["min_matured_samples"]) < 1:
        raise ValueError("Effectif minimal de degradation invalide.")
    metrics = degradation["metrics"]
    if not isinstance(metrics, dict) or not all(name in metrics for name in DEGRADATION_EVALUATIONS):
        raise ValueError("Metriques de degradation incompletes.")
    for evaluation in DEGRADATION_EVALUATIONS:
        block = metrics[evaluation]
        if not isinstance(block, dict) or not block:
            raise ValueError(f"Metriques de degradation absentes : {evaluation}.")
        for name, spec in block.items():
            if not isinstance(spec, dict):
                raise ValueError(f"Metrique de degradation invalide : {name}.")
            if spec.get("direction") not in DEGRADATION_DIRECTIONS:
                raise ValueError(f"Sens de degradation invalide : {name}.")
            if spec.get("form") not in DEGRADATION_FORMS:
                raise ValueError(f"Forme de degradation invalide : {name}.")
            threshold = spec.get("threshold")
            if not isinstance(threshold, (int, float)) or isinstance(threshold, bool) or threshold <= 0:
                raise ValueError(f"Seuil de degradation invalide : {name}.")
    for name in ("numerical", "categorical", "probability"):
        block = rules["drift"].get(name)
        if not isinstance(block, dict) or not all(
            key in block
            for key in (
                "method", "evidently_method", "threshold", "min_samples",
                "comparison", "metric_direction",
            )
        ):
            raise ValueError(f"Parametres de derive incomplets : {name}.")
        if block["comparison"] not in (">=", ">"):
            raise ValueError(f"Comparaison de derive invalide : {name}.")
    alert_rules = rules.get("alert_rules")
    if not isinstance(alert_rules, list) or not alert_rules:
        raise ValueError("Catalogue alert_rules absent ou vide.")
    seen: set[str] = set()
    for entry in alert_rules:
        if not isinstance(entry, dict):
            raise ValueError("Entree alert_rules invalide.")
        for key in ("rule_id", "origin", "severity", "description"):
            if key not in entry:
                raise ValueError(f"Champ alert_rules manquant : {key}.")
        if entry["severity"] not in SEVERITIES:
            raise ValueError(f"Severite inconnue pour {entry['rule_id']}.")
        if entry["rule_id"] in seen:
            raise ValueError(f"Regle d'alerte dupliquee : {entry['rule_id']}.")
        seen.add(entry["rule_id"])
    missing_rules = [rule_id for rule_id in REQUIRED_ALERT_RULES if rule_id not in seen]
    if missing_rules:
        raise ValueError(f"Regles d'alerte obligatoires absentes : {', '.join(missing_rules)}.")
    return rules


RULES = load_rules()
RULES_FINGERPRINT = canonical_fingerprint(RULES)
ALERT_RULE_MAP: dict[str, dict[str, Any]] = {
    entry["rule_id"]: entry for entry in RULES["alert_rules"]
}


def rule_fingerprint(rules: dict[str, Any]) -> str:
    return canonical_fingerprint(rules)
