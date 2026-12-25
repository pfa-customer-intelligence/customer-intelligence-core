"""Derive des variables et du score avec le vrai moteur EvidentlyAI (T26).

Chaque colonne evaluee fait l'objet d'une metrique ``ValueDrift`` explicite.
Le seuil, la methode, le sens de la metrique et l'effectif minimal viennent
de ``monitoring_rules.json`` (``monitoring_rules_v1``). Une colonne dont le
calcul est impossible recoit un statut et un motif explicites ; une valeur
nulle n'est jamais confondue avec une indisponibilite.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import pandas as pd

from .contracts import ResolvedScore
from .errors import MonitoringEngineError
from .inputs import Batch


@dataclass
class DriftEvaluation:
    result: dict[str, Any]
    findings: list[dict[str, Any]]
    snapshot: Any | None = None
    evidently_version: str | None = None
    evaluated_columns: list[dict[str, str]] = field(default_factory=list)
    reference_frame: pd.DataFrame | None = None
    current_frame: pd.DataFrame | None = None
    definitions: dict[str, list[str]] = field(default_factory=dict)


def _round(value: float, digits: int = 8) -> float:
    return round(float(value), digits)


def _compare(value: float, threshold: float, comparison: str) -> bool:
    if comparison == ">=":
        return value >= threshold
    if comparison == ">":
        return value > threshold
    raise ValueError(f"Comparaison non supportee : {comparison}")


def _column_series(batch: Batch, column: dict[str, str]) -> pd.Series | None:
    if column["role"] == "score":
        if not batch.score_present:
            return None
        return batch.frame["score_value"]
    if column["name"] == "label":
        if "predicted_label" not in batch.frame.columns:
            return None
        return batch.frame["predicted_label"]
    if column["name"] not in batch.frame.columns:
        return None
    return batch.frame[column["name"]]


def _drift_block(column: dict[str, str], score: ResolvedScore, rules: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    drift = rules["drift"]
    if column["role"] == "score":
        if score.value_type == "probability":
            return "probability", drift["probability"]
        if score.value_type == "numeric":
            return "numerical", drift["numerical"]
        return "categorical", drift["categorical"]
    if column["kind"] == "numerique":
        return "numerical", drift["numerical"]
    return "categorical", drift["categorical"]


def _severity_and_rule(column: dict[str, str], rules: dict[str, Any]) -> tuple[str, str]:
    drift = rules["drift"]
    if column["role"] == "score":
        return str(drift["score_severity"]), "derive_score"
    if column["role"] == "classe_predite_ou_segment":
        return str(drift["predicted_label_severity"]), "derive_classe_predite"
    return str(drift["variable_severity"]), "derive_variable"


def _base_column_result(
    column: dict[str, str],
    block_key: str,
    block: dict[str, Any],
    rules: dict[str, Any],
) -> dict[str, Any]:
    severity, rule_id = _severity_and_rule(column, rules)
    return {
        "role": column["role"],
        "type": column["kind"],
        "comparison": block["comparison"],
        "method": block["method"],
        "evidently_method": block["evidently_method"],
        "metric_direction": block["metric_direction"],
        "metric_description": block.get("metric_description"),
        "threshold": _round(float(block["threshold"])),
        "min_samples": int(block["min_samples"]),
        "status": None,
        "reason": None,
        "measured_value": None,
        "drifted": None,
        "severity": severity,
        "rule_id": rule_id,
        "reference_count": None,
        "current_count": None,
        "evidently_test_status": None,
        "block": block_key,
    }


def _investigation_action(column: dict[str, str], reference: Batch, current: Batch, block_key: str) -> str:
    target = column["name"]
    if column["role"] == "score":
        piste = (
            "verifier la stabilite du modele et des variables d'entree, la qualite des lots "
            "et l'evolution de la population servie"
        )
    elif column["role"] == "classe_predite_ou_segment":
        piste = (
            "verifier l'evolution du seuil de decision et de la population ; cette colonne "
            "est une classe predite, pas une verite terrain"
        )
    else:
        piste = (
            f"verifier la collecte, les transformations et la disponibilite de {target}, "
            "ainsi qu'un changement de population ou de lot en amont"
        )
    return (
        f"Comparer les distributions de {target} entre {reference.batch_id} et {current.batch_id} "
        f"(methode {block_key}), {piste}. Confirmer avec les labels matures disponibles ; "
        "toute decision de reentrainement ou de promotion reste soumise a validation humaine."
    )


def _column_finding(
    column: dict[str, str],
    col_result: dict[str, Any],
    reference: Batch,
    current: Batch,
    score: ResolvedScore,
    block_key: str,
) -> dict[str, Any]:
    name = column["name"]
    role = column["role"]
    method = col_result["method"]
    value = col_result["measured_value"]
    threshold = col_result["threshold"]
    comparison = col_result["comparison"]
    severity = col_result["severity"]
    if role == "score":
        title = f"Derive du score {name} ({current.batch_id})"
        sujet = f"le score {name}"
    elif role == "classe_predite_ou_segment":
        title = f"Derive de la classe predite {name} ({current.batch_id})"
        sujet = "la repartition de la classe predite"
    else:
        title = f"Derive de la variable {name} ({current.batch_id})"
        sujet = f"la variable {name}"
    message = (
        f"Derive statistique detectee sur {sujet} entre {reference.batch_id} et {current.batch_id} : "
        f"{col_result['metric_direction']} avec {method} = {value:.6f} "
        f"(comparaison {comparison} seuil {threshold:.6f}). "
        "Cette mesure decrit un changement de distribution et ne mesure pas la performance observee."
    )
    return {
        "rule_id": col_result["rule_id"],
        "severity": severity,
        "batch": "current",
        "role": role,
        "column": name,
        "target_identifier": f"{role}:{name}",
        "method": method,
        "metric": "drift_value",
        "measured_value": value,
        "threshold": threshold,
        "comparison": comparison,
        "title": title,
        "message": message,
        "investigation_action": _investigation_action(column, reference, current, block_key),
        "details": {
            "batch_id": current.batch_id,
            "batch_role": "current",
            "reference_batch_id": reference.batch_id,
            "column": name,
            "target_role": role,
            "score_kind": score.kind,
            "method": method,
            "evidently_method": col_result["evidently_method"],
            "metric_direction": col_result["metric_direction"],
            "measured_value": value,
            "threshold": threshold,
            "comparison": comparison,
            "min_samples": col_result["min_samples"],
            "reference_count": col_result["reference_count"],
            "current_count": col_result["current_count"],
            "evidently_test_status": col_result["evidently_test_status"],
        },
    }


def _import_evidently():
    try:
        import evidently  # type: ignore
        from evidently import DataDefinition, Dataset, Report  # type: ignore
        from evidently.metrics import ValueDrift  # type: ignore
        from evidently.presets import DataSummaryPreset  # type: ignore
    except Exception as exc:  # pragma: no cover - depend de l'environnement
        raise MonitoringEngineError(
            "evidently_indisponible",
            "EvidentlyAI n'est pas installe dans cet environnement. "
            "Installer infra/monitoring/requirements.txt dans un environnement dedie.",
            details={"error": type(exc).__name__},
        ) from exc
    return evidently, DataDefinition, Dataset, Report, ValueDrift, DataSummaryPreset


def evaluate_drift(
    reference: Batch,
    current: Batch,
    columns: list[dict[str, str]],
    score: ResolvedScore,
    rules: dict[str, Any],
) -> DriftEvaluation:
    """Calcule la derive Evidently par colonne et la regle globale de derive."""
    evidently, DataDefinition, Dataset, Report, ValueDrift, DataSummaryPreset = _import_evidently()
    results: dict[str, Any] = {}
    pending: list[tuple[dict[str, str], dict[str, Any], pd.Series, pd.Series, dict[str, Any]]] = []
    findings: list[dict[str, Any]] = []

    for column in columns:
        name = column["name"]
        block_key, block = _drift_block(column, score, rules)
        col_result = _base_column_result(column, block_key, block, rules)
        results[name] = col_result
        ref_series = _column_series(reference, column)
        cur_series = _column_series(current, column)
        if len(reference.frame) == 0 or len(current.frame) == 0:
            col_result["status"] = "indisponible"
            col_result["reason"] = "lot_vide"
            continue
        if ref_series is None or cur_series is None:
            col_result["status"] = "indisponible"
            if column["role"] == "score":
                reason = reference.score_missing_reason if ref_series is None else current.score_missing_reason
                col_result["reason"] = reason or "score_absent"
            else:
                col_result["reason"] = "colonne_entierement_nulle"
            continue
        ref_valid = ref_series.dropna()
        cur_valid = cur_series.dropna()
        col_result["reference_count"] = int(len(ref_valid))
        col_result["current_count"] = int(len(cur_valid))
        if len(ref_valid) == 0 or len(cur_valid) == 0:
            col_result["status"] = "indisponible"
            col_result["reason"] = "colonne_entierement_nulle"
            continue
        min_samples = int(block["min_samples"])
        if len(ref_valid) < min_samples or len(cur_valid) < min_samples:
            col_result["status"] = "non_evaluable"
            col_result["reason"] = "effectif_insuffisant"
            col_result["details"] = {
                "min_samples": min_samples,
                "reference_count": int(len(ref_valid)),
                "current_count": int(len(cur_valid)),
            }
            continue
        pending.append((column, col_result, ref_series, cur_series, block))

    snapshot = None
    evidently_version = getattr(evidently, "__version__", "inconnue")
    evaluated_columns: list[dict[str, str]] = []
    reference_frame: pd.DataFrame | None = None
    current_frame: pd.DataFrame | None = None
    definitions: dict[str, list[str]] = {"numerical_columns": [], "categorical_columns": []}

    if pending:
        evaluated_columns = [column for column, *_ in pending]
        numerical = [c["name"] for c in evaluated_columns if c["kind"] == "numerique"]
        categorical = [c["name"] for c in evaluated_columns if c["kind"] == "categoriel"]
        definitions = {"numerical_columns": numerical, "categorical_columns": categorical}
        ref_data: dict[str, pd.Series] = {}
        cur_data: dict[str, pd.Series] = {}
        for column, _col_result, ref_series, cur_series, _block in pending:
            name = column["name"]
            if column["kind"] == "numerique":
                ref_data[name] = pd.to_numeric(ref_series, errors="coerce").astype("float64")
                cur_data[name] = pd.to_numeric(cur_series, errors="coerce").astype("float64")
            else:
                ref_data[name] = ref_series.astype("object").where(ref_series.notna(), None)
                cur_data[name] = cur_series.astype("object").where(cur_series.notna(), None)
        reference_frame = pd.DataFrame(ref_data)
        current_frame = pd.DataFrame(cur_data)
        # Le preset de synthese enrichit le HTML (statistiques par colonne) ;
        # seules les metriques ValueDrift alimentent la derive du resume JSON.
        drift_metrics = [
            ValueDrift(
                column=column["name"],
                method=block["evidently_method"],
                threshold=float(block["threshold"]),
            )
            for column, _col_result, _ref, _cur, block in pending
        ]
        metrics = [DataSummaryPreset(columns=[column["name"] for column in evaluated_columns]), *drift_metrics]
        try:
            data_definition = DataDefinition(
                numerical_columns=numerical,
                categorical_columns=categorical,
            )
            report = Report(metrics=metrics, include_tests=True)
            snapshot = report.run(
                reference_data=Dataset.from_pandas(
                    reference_frame, data_definition=data_definition
                ),
                current_data=Dataset.from_pandas(
                    current_frame, data_definition=data_definition
                ),
            )
            raw = snapshot.dict()
        except MonitoringEngineError:
            raise
        except Exception as exc:
            raise MonitoringEngineError(
                "calcul_derive_impossible",
                f"Le calcul EvidentlyAI a echoue ({type(exc).__name__}).",
                details={"error": type(exc).__name__},
            ) from exc

        metrics_by_column: dict[str, dict[str, Any]] = {}
        for item in raw.get("metrics", []):
            config = item.get("config") or {}
            # DataSummaryPreset expose aussi un champ ``column`` : ne retenir
            # que les metriques ValueDrift pour eviter d'ecraser la derive.
            config_type = str(config.get("type") or "")
            if config_type and "ValueDrift" not in config_type:
                continue
            column_name = config.get("column")
            if column_name is not None:
                metrics_by_column[str(column_name)] = item
        status_by_metric: dict[str, str] = {}
        for test in raw.get("tests", []):
            metric_config = test.get("metric_config") or {}
            metric_id = metric_config.get("metric_id")
            if metric_id is not None:
                status_by_metric[str(metric_id)] = str(test.get("status"))
        for column, col_result, _ref_series, _cur_series, block in pending:
            name = column["name"]
            metric = metrics_by_column.get(name)
            value = metric.get("value") if metric else None
            if metric is not None:
                metric_id = metric.get("id")
                col_result["evidently_test_status"] = status_by_metric.get(str(metric_id))
            try:
                numeric_value = float(value) if value is not None else float("nan")
            except (TypeError, ValueError):
                numeric_value = float("nan")
            if not math.isfinite(numeric_value):
                col_result["status"] = "indisponible"
                col_result["reason"] = "metrique_non_finie"
                col_result["drifted"] = None
                continue
            col_result["status"] = "calcule"
            col_result["reason"] = None
            col_result["measured_value"] = _round(numeric_value)
            col_result["drifted"] = bool(
                _compare(numeric_value, float(block["threshold"]), block["comparison"])
            )
            if col_result["drifted"]:
                findings.append(
                    _column_finding(column, col_result, reference, current, score, col_result["block"])
                )

    if snapshot is None:
        # Rapport Evidently reel sans metrique evaluable (effectif insuffisant,
        # score absent...) : le HTML reste consultable et explique le statut
        # via le resume JSON, sans fabriquer de valeur.
        try:
            snapshot = Report(metrics=[]).run(
                reference_data=Dataset.from_pandas(pd.DataFrame()),
                current_data=Dataset.from_pandas(pd.DataFrame()),
            )
        except Exception as exc:  # pragma: no cover - defensif
            raise MonitoringEngineError(
                "rapport_evidently_impossible",
                f"Impossible de construire le rapport EvidentlyAI vide ({type(exc).__name__}).",
                details={"error": type(exc).__name__},
            ) from exc

    drift = rules["drift"]
    scope_roles = set(drift["global_scope_roles"])
    evaluated = [
        name for name, item in results.items()
        if item["role"] in scope_roles and item["status"] == "calcule"
    ]
    drifted = [name for name in evaluated if results[name]["drifted"]]
    min_evaluated = int(drift["global_min_evaluated_columns"])
    global_threshold = _round(float(drift["global_share_threshold"]))
    global_result: dict[str, Any] = {
        "method": drift["global_method"],
        "metric_direction": drift["global_metric_direction"],
        "comparison": drift["global_comparison"],
        "threshold": global_threshold,
        "min_evaluated_columns": min_evaluated,
        "scope_roles": sorted(scope_roles),
        "status": None,
        "reason": None,
        "evaluated_columns": evaluated,
        "drifted_columns": drifted,
        "evaluated_count": len(evaluated),
        "drifted_count": len(drifted),
        "share": None,
        "drifted": None,
        "severity": str(drift["global_severity"]),
        "rule_id": "derive_globale",
    }
    if len(evaluated) < min_evaluated:
        global_result["status"] = "non_evaluable"
        global_result["reason"] = "effectif_colonnes_evaluees_insuffisant"
    else:
        share_raw = len(drifted) / len(evaluated)
        global_result["share"] = _round(share_raw)
        global_result["status"] = "calcule"
        global_result["drifted"] = bool(
            _compare(share_raw, float(drift["global_share_threshold"]), drift["global_comparison"])
        )
        if global_result["drifted"]:
            findings.append({
                "rule_id": "derive_globale",
                "severity": str(drift["global_severity"]),
                "batch": "current",
                "role": "global",
                "column": None,
                "target_identifier": "global",
                "method": drift["global_method"],
                "metric": "drifted_columns_share",
                "measured_value": global_result["share"],
                "threshold": global_threshold,
                "comparison": drift["global_comparison"],
                "title": f"Derive globale des variables et du score ({current.batch_id})",
                "message": (
                    f"{len(drifted)} colonne(s) evaluee(s) sur {len(evaluated)} derivent entre "
                    f"{reference.batch_id} et {current.batch_id} (part {global_result['share']:.2%}, "
                    f"comparaison {drift['global_comparison']} seuil {global_threshold:.0%}, "
                    f"minimum {min_evaluated} colonnes evaluees). "
                    "Cette regle globale decrit un changement de distribution et ne mesure pas la performance observee."
                ),
                "investigation_action": (
                    f"Examiner les colonnes derivees ({', '.join(drifted)}) et leurs alertes "
                    f"individuelles entre {reference.batch_id} et {current.batch_id}, verifier la "
                    "collecte et les transformations, puis confirmer avec les labels matures. "
                    "Aucun reentrainement ni promotion automatique : validation humaine requise."
                ),
                "details": {
                    "batch_id": current.batch_id,
                    "batch_role": "current",
                    "reference_batch_id": reference.batch_id,
                    "evaluated_columns": evaluated,
                    "drifted_columns": drifted,
                    "evaluated_count": len(evaluated),
                    "drifted_count": len(drifted),
                    "share": global_result["share"],
                    "threshold": global_threshold,
                    "comparison": drift["global_comparison"],
                    "min_evaluated_columns": min_evaluated,
                },
            })

    parameters: dict[str, Any] = {}
    for key in ("numerical", "categorical", "probability"):
        block = drift[key]
        parameters[key] = {
            "method": block["method"],
            "evidently_method": block["evidently_method"],
            "threshold": _round(float(block["threshold"])),
            "min_samples": int(block["min_samples"]),
            "comparison": block["comparison"],
            "metric_direction": block["metric_direction"],
        }
    result = {
        "engine": "evidently",
        "evidently_version": evidently_version,
        "rule_version": rules["schema_version"],
        "parameters": parameters,
        "columns": results,
        "global": global_result,
        "interpretation": (
            "Une derive statistique decrit un changement de distribution entre deux populations "
            "comparables ; elle ne mesure pas la performance observee et ne declenche aucun "
            "reentrainement ni promotion automatique."
        ),
    }
    return DriftEvaluation(
        result=result,
        findings=findings,
        snapshot=snapshot,
        evidently_version=evidently_version,
        evaluated_columns=evaluated_columns,
        reference_frame=reference_frame,
        current_frame=current_frame,
        definitions=definitions,
    )
