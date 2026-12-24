"""Orchestration, rapports Evidently HTML et resumes JSON de surveillance T26.

Les sorties sont toujours ecrites dans un dossier hors du depot Git :
``evidently_report.html``, ``monitoring_summary.json`` et
``monitoring_alerts.json``. Le resume JSON est deterministe et ne contient
aucun identifiant client ni ligne brute.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd

from .alerts import alert_counts, build_alerts
from .config import (
    ALERTS_SCHEMA_VERSION,
    RULES,
    RULE_VERSION,
    SUMMARY_SCHEMA_VERSION,
    rule_fingerprint,
)
from .contracts import resolve_score
from .drift import evaluate_drift
from .errors import MonitoringEngineError, MonitoringInputError
from .inputs import (
    batch_metadata,
    check_population_compatibility,
    iso_utc,
    load_batch,
    parse_utc_value,
)
from .performance import evaluate_performance, evaluate_performance_degradation
from .quality import evaluate_quality_and_distributions, monitored_columns
from .registry import verify_registry_model

HTML_FILENAME = "evidently_report.html"
SUMMARY_FILENAME = "monitoring_summary.json"
ALERTS_FILENAME = "monitoring_alerts.json"


def _git_root_from(start: Path) -> Path | None:
    current = start.resolve()
    if current.is_file():
        current = current.parent
    for candidate in (current, *current.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def repository_roots() -> list[Path]:
    roots: list[Path] = []
    for start in (Path(__file__).resolve(), Path.cwd().resolve()):
        root = _git_root_from(start)
        if root is not None and root not in roots:
            roots.append(root)
    return roots


def validate_output_dir(output_dir: Path) -> Path:
    """Refuse tout dossier de sortie situe dans le depot Git."""
    raw = Path(output_dir)
    resolved = raw.resolve(strict=False)
    if resolved.exists() and not resolved.is_dir():
        raise MonitoringInputError(
            "sortie_invalide",
            f"Le chemin de sortie existe et n'est pas un dossier : {raw}.",
            details={"output_dir": str(raw)},
        )
    roots = list(repository_roots())
    nested_root = _git_root_from(resolved)
    if nested_root is not None and nested_root not in roots:
        roots.append(nested_root)
    for root in roots:
        try:
            inside = resolved == root or resolved.is_relative_to(root)
        except ValueError:  # pragma: no cover - lecteurs differents
            inside = False
        if inside:
            raise MonitoringInputError(
                "sortie_dans_depot",
                "Le dossier de sortie ne doit pas se trouver dans le depot Git.",
                details={"output_dir": str(resolved), "repo_root": str(root)},
            )
    return resolved


def _serialize(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def _sample_identifiers(reference: Any, current: Any) -> list[str]:
    """Retourne tous les identifiants clients uniques des deux lots."""
    keys: list[str] = []
    seen: set[str] = set()
    for batch in (reference, current):
        for key in batch.frame["customer_key"].astype(str).tolist():
            if key and key not in seen:
                seen.add(key)
                keys.append(key)
    return keys


def _assert_no_identifiers(text: str, identifiers: list[str], *, target: str) -> None:
    if not identifiers or not text:
        return
    unique = list(dict.fromkeys(identifiers))
    keys = set(unique)
    lengths = sorted({len(key) for key in unique})
    prefixed = [key for key in unique if ":" in key]
    plain = [key for key in unique if ":" not in key]
    prefixes = sorted({key.split(":", 1)[0] + ":" for key in prefixed})
    found = False
    if prefixed and len(prefixes) <= 64:
        # Verification exhaustive de tous les identifiants : chaque occurrence
        # d'un prefixe source est confrontee aux cles connues de longueur fixee.
        for prefix in prefixes:
            start = 0
            while True:
                position = text.find(prefix, start)
                if position < 0:
                    break
                for length in lengths:
                    if text[position:position + length] in keys:
                        found = True
                        break
                if found:
                    break
                start = position + 1
            if found:
                break
    else:
        for identifier in prefixed:
            if identifier in text:
                found = True
                break
    if not found:
        for identifier in plain:
            if identifier in text:
                found = True
                break
    if found:
        raise MonitoringEngineError(
            "fuite_identifiant_client",
            f"Un identifiant client a ete detecte dans la sortie {target} ; ecriture refusee.",
            details={"output": target, "identifiers_checked": len(unique)},
        )


def _write_text(path: Path, text: str) -> None:
    try:
        path.write_text(text, encoding="utf-8", newline="\n")
    except OSError as exc:
        raise MonitoringEngineError(
            "ecriture_impossible",
            f"Impossible d'ecrire le fichier {path.name} ({type(exc).__name__}).",
            details={"file": path.name, "error": type(exc).__name__},
        ) from exc


def _rules_snapshot(rules: dict[str, Any]) -> dict[str, Any]:
    quality = rules["quality"]
    performance = rules["performance"]
    return {
        "schema_version": rules["schema_version"],
        "fingerprint": rule_fingerprint(rules),
        "drift": {
            key: {
                "method": rules["drift"][key]["method"],
                "evidently_method": rules["drift"][key]["evidently_method"],
                "threshold": rules["drift"][key]["threshold"],
                "min_samples": rules["drift"][key]["min_samples"],
                "comparison": rules["drift"][key]["comparison"],
                "metric_direction": rules["drift"][key]["metric_direction"],
            }
            for key in ("numerical", "categorical", "probability")
        },
        "quality": {
            "min_rows": quality["min_rows"],
            "min_rows_comparison": quality.get("min_rows_comparison", "<"),
            "max_missing_rate": quality["max_missing_rate"],
            "missing_rate_comparison": quality.get("missing_rate_comparison", ">"),
            "all_null_rate": quality.get("all_null_rate", 1.0),
        },
        "performance": {
            "min_matured_samples": performance["min_matured_samples"],
            "default_decision_threshold": performance["default_decision_threshold"],
            "classification_min_classes": performance.get("classification_min_classes", 2),
            "degradation": {
                "rule_id": performance["degradation"]["rule_id"],
                "enabled": bool(performance["degradation"].get("enabled", True)),
                "min_matured_samples": int(performance["degradation"]["min_matured_samples"]),
                "comparison": performance["degradation"]["comparison"],
                "metric_direction": performance["degradation"]["metric_direction"],
                "severity": performance["degradation"]["severity"],
                "metrics": performance["degradation"]["metrics"],
            },
        },
    }


def run_monitoring(
    *,
    reference: Path,
    current: Path,
    source: str,
    score_kind: str,
    output_dir: Path,
    reference_scores: Path | None = None,
    current_scores: Path | None = None,
    score_column: str | None = None,
    reference_batch_id: str | None = None,
    current_batch_id: str | None = None,
    labels: Path | None = None,
    as_of: Any = None,
    data_origin: str | None = None,
    model_version: str | None = None,
    registry_uri: str | Path | None = None,
    registry_model: str | None = None,
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute la surveillance complete et ecrit les trois sorties hors depot."""
    active_rules = RULES if rules is None else rules
    rules_fingerprint = rule_fingerprint(active_rules)
    rules_version = str(active_rules.get("schema_version") or RULE_VERSION)
    out_dir = validate_output_dir(output_dir)
    score = resolve_score(score_kind, source)

    as_of_timestamp: pd.Timestamp | None = None
    if as_of is not None:
        as_of_timestamp = parse_utc_value(as_of, role="surveillance", field_name="as_of")

    default_threshold = float(active_rules["performance"]["default_decision_threshold"])
    reference_batch = load_batch(
        role="reference",
        path=Path(reference),
        batch_id=reference_batch_id,
        source=source,
        score_kind=score_kind,
        score_column=score_column,
        scores_path=Path(reference_scores) if reference_scores is not None else None,
        data_origin=data_origin,
        model_version=model_version,
        default_decision_threshold=default_threshold,
    )
    current_batch = load_batch(
        role="current",
        path=Path(current),
        batch_id=current_batch_id,
        source=source,
        score_kind=score_kind,
        score_column=score_column,
        scores_path=Path(current_scores) if current_scores is not None else None,
        data_origin=data_origin,
        model_version=model_version,
        default_decision_threshold=default_threshold,
    )
    compatibility = check_population_compatibility(reference_batch, current_batch)
    registry_block = verify_registry_model(
        registry_uri=registry_uri,
        registry_model=registry_model,
        model_version=reference_batch.model_version,
        source=reference_batch.source,
        feature_version=reference_batch.feature_version,
        data_origin=reference_batch.data_origin,
        decision_version=reference_batch.decision_version,
    )

    columns = monitored_columns(reference_batch, current_batch)
    quality, distributions, quality_findings = evaluate_quality_and_distributions(
        reference_batch, current_batch, score, active_rules
    )
    drift_evaluation = evaluate_drift(
        reference_batch, current_batch, columns, score, active_rules
    )
    performance = evaluate_performance(
        reference_batch,
        current_batch,
        labels_path=Path(labels) if labels is not None else None,
        as_of=as_of_timestamp,
        score=score,
        rules=active_rules,
    )
    degradation_block, degradation_findings = evaluate_performance_degradation(
        performance,
        reference=reference_batch,
        current=current_batch,
        score=score,
        rules=active_rules,
    )
    performance["degradation"] = degradation_block
    findings = [*quality_findings, *drift_evaluation.findings, *degradation_findings]
    alerts = build_alerts(
        findings,
        reference=reference_batch,
        current=current_batch,
        score_kind=score.kind,
        source=source,
        rules=active_rules,
    )
    counts = alert_counts(alerts)
    status = "alerte" if alerts else "sans_alerte"

    summary: dict[str, Any] = {
        "schema_version": SUMMARY_SCHEMA_VERSION,
        "status": status,
        "rule_version": rules_version,
        "rule_fingerprint": rules_fingerprint,
        "source": source,
        "score_kind": score.kind,
        "data_origin": reference_batch.data_origin,
        "model_version": reference_batch.model_version,
        "feature_version": reference_batch.feature_version,
        "period": {
            "reference": {
                "batch_id": reference_batch.batch_id,
                "start": reference_batch.period_start,
                "end": reference_batch.period_end,
            },
            "current": {
                "batch_id": current_batch.batch_id,
                "start": current_batch.period_start,
                "end": current_batch.period_end,
            },
        },
        "population": compatibility,
        "batches": {
            "reference": batch_metadata(reference_batch),
            "current": batch_metadata(current_batch),
        },
        "registry": registry_block,
        "rules_snapshot": _rules_snapshot(active_rules),
        "quality": {
            **quality,
            "thresholds": {
                "min_rows": active_rules["quality"]["min_rows"],
                "max_missing_rate": active_rules["quality"]["max_missing_rate"],
                "all_null_rate": active_rules["quality"].get("all_null_rate", 1.0),
            },
        },
        "distributions": distributions,
        "drift": drift_evaluation.result,
        "performance": performance,
        "engine": {
            "name": "evidently",
            "version": drift_evaluation.evidently_version,
            "report_file": HTML_FILENAME,
            "metrics_computed": len(drift_evaluation.evaluated_columns),
            "summary_preset": True,
            "scope_note": (
                "Le rapport HTML EvidentlyAI couvre les colonnes evaluees par ValueDrift "
                "et un resume de donnees (DataSummaryPreset) par colonne. La qualite detaillee, "
                "les distributions et la performance observee figurent dans ce resume JSON."
            ),
        },
        "alerts": alerts,
        "alert_counts": counts,
        "outputs": {
            "report_html": HTML_FILENAME,
            "summary_json": SUMMARY_FILENAME,
            "alerts_json": ALERTS_FILENAME,
        },
    }
    alerts_payload = {
        "schema_version": ALERTS_SCHEMA_VERSION,
        "rule_version": rules_version,
        "rule_fingerprint": rules_fingerprint,
        "status": status,
        "source": source,
        "score_kind": score.kind,
        "counts": counts,
        "alerts": alerts,
    }

    try:
        out_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise MonitoringEngineError(
            "ecriture_impossible",
            f"Impossible de creer le dossier de sortie ({type(exc).__name__}).",
            details={"error": type(exc).__name__},
        ) from exc

    html_path = out_dir / HTML_FILENAME
    summary_path = out_dir / SUMMARY_FILENAME
    alerts_path = out_dir / ALERTS_FILENAME
    snapshot = drift_evaluation.snapshot
    try:
        snapshot.save_html(str(html_path))
    except Exception as exc:
        raise MonitoringEngineError(
            "rapport_html_impossible",
            f"Impossible d'ecrire le rapport EvidentlyAI HTML ({type(exc).__name__}).",
            details={"error": type(exc).__name__},
        ) from exc
    identifiers = _sample_identifiers(reference_batch, current_batch)
    try:
        html_text = html_path.read_text(encoding="utf-8", errors="ignore")
    except OSError as exc:
        raise MonitoringEngineError(
            "ecriture_impossible",
            f"Impossible de relire le rapport HTML genere ({type(exc).__name__}).",
        ) from exc
    try:
        _assert_no_identifiers(html_text, identifiers, target=HTML_FILENAME)
        summary_text = _serialize(summary)
        alerts_text = _serialize(alerts_payload)
        _assert_no_identifiers(summary_text, identifiers, target=SUMMARY_FILENAME)
        _assert_no_identifiers(alerts_text, identifiers, target=ALERTS_FILENAME)
    except MonitoringEngineError:
        for candidate in (html_path, summary_path, alerts_path):
            try:
                candidate.unlink()
            except OSError:
                pass
        raise
    _write_text(summary_path, summary_text)
    _write_text(alerts_path, alerts_text)
    return summary
