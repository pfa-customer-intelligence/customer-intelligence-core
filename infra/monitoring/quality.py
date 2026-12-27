"""Qualite des donnees et distributions (T26).

Les calculs sont deterministes et n'exposent que des agregats : aucun
identifiant client, aucune ligne brute dans le resume JSON.
"""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any

import numpy as np
import pandas as pd

from .contracts import KEY_COLUMNS, ResolvedScore
from .inputs import Batch


def _number(value: Any, digits: int = 8) -> float | None:
    if value is None:
        return None
    try:
        as_float = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(as_float):
        return None
    return round(as_float, digits)


def _rate(count: int, total: int, digits: int = 6) -> float:
    return round(count / total, digits) if total else 0.0


def _categorical_summary(series: pd.Series, total: int, limit: int = 20) -> dict[str, Any]:
    non_null = series.dropna()
    counts = non_null.astype(str).value_counts()
    ordered = sorted(counts.items(), key=lambda item: (-int(item[1]), str(item[0])))
    top = [{"value": str(value), "count": int(count), "share": _rate(int(count), int(non_null.size))}
           for value, count in ordered[:limit]]
    other_count = int(sum(int(count) for _value, count in ordered[limit:]))
    if other_count:
        top.append({"value": "__autres__", "count": other_count, "share": _rate(other_count, int(non_null.size))})
    return {
        "distinct_count": int(counts.size),
        "top_categories": top,
        "categories": sorted(map(str, counts.index.tolist()))[:200],
    }


def _numeric_summary(series: pd.Series, total: int) -> dict[str, Any]:
    values = series.dropna().astype("float64")
    count = int(values.size)
    if count == 0:
        return {
            "count": 0,
            "mean": None, "std": None, "min": None, "p05": None, "p25": None,
            "median": None, "p75": None, "p95": None, "max": None,
        }
    arr = values.to_numpy(dtype=float)
    return {
        "count": count,
        "mean": _number(np.mean(arr)),
        "std": _number(np.std(arr, ddof=1)) if count >= 2 else None,
        "min": _number(np.min(arr)),
        "p05": _number(np.quantile(arr, 0.05)),
        "p25": _number(np.quantile(arr, 0.25)),
        "median": _number(np.quantile(arr, 0.50)),
        "p75": _number(np.quantile(arr, 0.75)),
        "p95": _number(np.quantile(arr, 0.95)),
        "max": _number(np.max(arr)),
    }


def monitored_columns(reference: Batch, current: Batch) -> list[dict[str, str]]:
    """Colonnes surveillees (variables du contrat, score logique et label predit)."""
    columns: list[dict[str, str]] = []
    for name in reference.numeric_features:
        columns.append({"name": name, "role": "variable", "kind": "numerique", "source": name})
    for name in reference.categorical_features:
        columns.append({"name": name, "role": "variable", "kind": "categoriel", "source": name})
    columns.append({"name": reference.score_kind, "role": "score", "kind": reference.score_value_kind,
                    "source": reference.score_kind})
    if reference.predicted_label_present or current.predicted_label_present:
        columns.append({"name": "label", "role": "classe_predite_ou_segment", "kind": "categoriel", "source": "label"})
    return columns


def _column_series(batch: Batch, column: dict[str, str]) -> pd.Series | None:
    kind = column["kind"]
    if column["role"] == "score":
        if not batch.score_present:
            return None
        return batch.frame["score_value"]
    if column["name"] == "label":
        if "predicted_label" not in batch.frame.columns:
            return None
        return batch.frame["predicted_label"]
    return batch.frame[column["name"]]


def summarize_batch_quality(batch: Batch, columns: list[dict[str, str]], rules: dict[str, Any]) -> dict[str, Any]:
    frame = batch.frame
    rows = len(frame)
    column_quality: dict[str, Any] = {}
    for column in columns:
        name = column["name"]
        series = _column_series(batch, column)
        if series is None:
            missing_reason = (
                batch.score_missing_reason or "score_absent"
                if column["role"] == "score"
                else "colonne_indisponible"
            )
            column_quality[name] = {
                "role": column["role"],
                "type": column["kind"],
                "source_column": column["source"],
                "status": "indisponible",
                "reason": missing_reason,
                "missing_count": None,
                "missing_rate": None,
                "availability_rate": None,
                "non_finite_count": None,
                "all_null": True if missing_reason == "colonne_entierement_nulle" else None,
            }
            continue
        if column["kind"] == "numerique":
            # Les valeurs infinies ont deja ete refusees en entree ; on les recompte
            # pour documenter le controle.
            numeric = pd.to_numeric(series, errors="coerce").astype("float64")
            non_finite = int(np.isinf(numeric.dropna().to_numpy(dtype=float)).sum())
            missing = int(series.isna().sum())
            non_null = int(rows - missing)
            column_quality[name] = {
                "role": column["role"],
                "type": column["kind"],
                "source_column": column["source"],
                "status": "calcule",
                "missing_count": missing,
                "missing_rate": _rate(missing, rows),
                "availability_rate": _rate(non_null, rows),
                "non_finite_count": non_finite,
                "all_null": bool(missing == rows),
                "distinct_count": int(numeric.dropna().nunique()),
            }
        else:
            missing = int(series.isna().sum())
            non_null = int(rows - missing)
            column_quality[name] = {
                "role": column["role"],
                "type": column["kind"],
                "source_column": column["source"],
                "status": "calcule",
                "missing_count": missing,
                "missing_rate": _rate(missing, rows),
                "availability_rate": _rate(non_null, rows),
                "non_finite_count": 0,
                "all_null": bool(missing == rows),
                "distinct_count": int(series.dropna().astype(str).nunique()),
            }
    schema = {
        "row_count": rows,
        "key_columns": list(KEY_COLUMNS),
        "required_feature_columns": list(batch.feature_columns),
        "observed_columns": sorted(frame.columns.tolist()),
        "missing_required_columns": [],
        "duplicate_keys": 0,
        "invalid_keys": 0,
        "timezone": "UTC",
        "unique_keys": rows,
    }
    return {
        "status": "calcule",
        "schema": schema,
        "columns": column_quality,
    }


def summarize_batch_distributions(batch: Batch, columns: list[dict[str, str]]) -> dict[str, Any]:
    frame = batch.frame
    rows = len(frame)
    distributions: dict[str, Any] = {}
    for column in columns:
        name = column["name"]
        series = _column_series(batch, column)
        if series is None:
            missing_reason = (
                batch.score_missing_reason or "score_absent"
                if column["role"] == "score"
                else "colonne_indisponible"
            )
            if missing_reason == "colonne_entierement_nulle":
                distributions[name] = {
                    "role": column["role"], "type": column["kind"], "status": "indisponible",
                    "reason": missing_reason, "total": rows, "count": 0,
                    "missing_count": rows, "missing_rate": _rate(rows, rows),
                    "availability_rate": _rate(0, rows),
                }
            else:
                distributions[name] = {
                    "role": column["role"], "type": column["kind"], "status": "indisponible",
                    "reason": missing_reason, "availability_rate": None, "missing_rate": None,
                }
            continue
        missing = int(series.isna().sum())
        non_null = rows - missing
        if non_null == 0:
            distributions[name] = {
                "role": column["role"],
                "type": column["kind"],
                "status": "indisponible",
                "reason": "colonne_entierement_nulle",
                "total": rows,
                "count": 0,
                "missing_count": missing,
                "missing_rate": _rate(missing, rows),
                "availability_rate": _rate(non_null, rows),
            }
            continue
        base = {
            "role": column["role"],
            "type": column["kind"],
            "status": "calcule",
            "total": rows,
            "count": non_null,
            "missing_count": missing,
            "missing_rate": _rate(missing, rows),
            "availability_rate": _rate(non_null, rows),
        }
        if column["kind"] == "numerique":
            base.update(_numeric_summary(series, rows))
        else:
            base.update(_categorical_summary(series, rows))
        distributions[name] = base
    return distributions


def score_availability(reference: Batch, current: Batch) -> dict[str, Any]:
    def side(batch: Batch) -> dict[str, Any]:
        rows = len(batch.frame)
        if not batch.score_present:
            return {"status": "indisponible", "reason": batch.score_missing_reason or "score_absent",
                    "total": rows, "available": None, "rate": None}
        available = int(batch.frame["score_value"].notna().sum())
        result = {"status": "calcule", "reason": None, "total": rows, "available": available,
                  "rate": _rate(available, rows)}
        if available == 0:
            result["reason"] = "colonne_entierement_nulle"
        return result

    ref_side = side(reference)
    cur_side = side(current)
    if ref_side["status"] != "calcule" or cur_side["status"] != "calcule":
        reasons = []
        if ref_side["reason"]:
            reasons.append(f"reference:{ref_side['reason']}")
        if cur_side["reason"]:
            reasons.append(f"courant:{cur_side['reason']}")
        top_status, top_reason = "indisponible", ";".join(reasons) or "score_absent"
    elif ref_side["reason"] == "colonne_entierement_nulle" or cur_side["reason"] == "colonne_entierement_nulle":
        top_status, top_reason = "indisponible", "colonne_entierement_nulle"
    else:
        top_status, top_reason = "calcule", None
    return {
        "status": top_status,
        "reason": top_reason,
        "reference": ref_side,
        "current": cur_side,
    }


def _reference_missing_rate(reference: Batch | None, column: dict[str, str]) -> Fraction:
    """Taux exact de manquants de la reference ; 0 si la serie est absente ou toute nulle."""
    series = _column_series(reference, column) if reference is not None else None
    if series is None or series.isna().all():
        return Fraction(0)
    return Fraction(int(series.isna().sum()), len(series))


def _quality_findings_for_batch(
    batch: Batch,
    columns: list[dict[str, str]],
    rules: dict[str, Any],
    reference: Batch | None = None,
) -> list[dict[str, Any]]:
    """Alertes qualite d'un lot ; ``reference`` sert a comparer les manquants du lot courant."""
    q = rules["quality"]
    findings: list[dict[str, Any]] = []
    rows = len(batch.frame)
    min_rows = int(q["min_rows"])
    if rows < min_rows:
        findings.append({
            "rule_id": "effectif_insuffisant",
            "severity": q["min_rows_severity"],
            "batch": batch.role,
            "role": "lot",
            "column": None,
            "target_identifier": f"effectif:{batch.role}",
            "method": "controle_effectif",
            "metric": "row_count",
            "measured_value": rows,
            "threshold": min_rows,
            "comparison": "<",
            "title": f"Effectif insuffisant ({batch.role})",
            "message": (
                f"Le lot {batch.role} ({batch.batch_id}) contient {rows} ligne(s), "
                f"en dessous du minimum de {min_rows} pour une mesure de derive stable."
            ),
            "investigation_action": (
                "Verifier la completude du lot et l'execution du scoring ; ne pas interpreter "
                "l'absence de derive tant que l'effectif minimal n'est pas atteint."
            ),
            "details": {"batch_id": batch.batch_id, "row_count": rows, "min_rows": min_rows},
        })
    max_missing = float(q["max_missing_rate"])
    max_increase = float(q["max_missing_rate_increase"])
    # Comparaisons exactes : 0.20 - 0.15 depasse 0.05 en virgule flottante.
    exact_max_missing = Fraction(str(q["max_missing_rate"]))
    exact_max_increase = Fraction(str(q["max_missing_rate_increase"]))
    for column in columns:
        name = column["name"]
        series = _column_series(batch, column)
        if series is None:
            missing_reason = batch.score_missing_reason or "score_absent"
            if missing_reason == "colonne_entierement_nulle":
                findings.append({
                    "rule_id": "colonne_entierement_nulle",
                    "severity": q["all_null_severity"],
                    "batch": batch.role,
                    "role": "score",
                    "column": name,
                    "target_identifier": name,
                    "method": "taux_colonne_nulle",
                    "metric": "missing_rate",
                    "measured_value": 1.0,
                    "threshold": 1.0,
                    "comparison": "==",
                    "title": f"Colonne entierement nulle : {name} ({batch.role})",
                    "message": (
                        f"La colonne de score {name} du lot {batch.role} ({batch.batch_id}) est "
                        "entierement nulle : la distribution et la derive du score sont "
                        "indisponibles, jamais egales a zero."
                    ),
                    "investigation_action": (
                        f"Controler la publication des scores pour {batch.batch_id}, verifier la "
                        "colonne de score et l'eligibilite des clients ; ne pas interpreter une "
                        "derive nulle tant que le score est indisponible."
                    ),
                    "details": {
                        "batch_id": batch.batch_id,
                        "reason": "colonne_entierement_nulle",
                        "measure_status": "indisponible",
                        "source_column": batch.score_column,
                    },
                })
            else:
                findings.append({
                    "rule_id": "score_absent",
                    "severity": q["score_absent_severity"],
                    "batch": batch.role,
                    "role": "score",
                    "column": name,
                    "target_identifier": name,
                    "method": "presence_colonne",
                    "metric": "score_present",
                    "measured_value": 0.0,
                    "threshold": 1.0,
                    "comparison": "<",
                    "title": f"Score absent ({batch.role})",
                    "message": (
                        f"Le score {name} est absent du lot {batch.role} ({batch.batch_id}) : "
                        "la distribution et la derive du score sont indisponibles."
                    ),
                    "investigation_action": (
                        "Verifier que le lot de scores existe pour ce lot, que la colonne de score "
                        "demandee est correcte et que le scoring a ete publie."
                    ),
                    "details": {"batch_id": batch.batch_id, "reason": missing_reason,
                                "source_column": batch.score_column},
                })
            continue
        missing = int(series.isna().sum())
        rate = _rate(missing, rows)
        if missing == rows:
            findings.append({
                "rule_id": "colonne_entierement_nulle",
                "severity": q["all_null_severity"],
                "batch": batch.role,
                "role": column["role"],
                "column": name,
                "target_identifier": name,
                "method": "taux_colonne_nulle",
                "metric": "missing_rate",
                "measured_value": 1.0,
                "threshold": 1.0,
                "comparison": "==",
                "title": f"Colonne entierement nulle : {name} ({batch.role})",
                "message": (
                    f"La colonne {name} du lot {batch.role} ({batch.batch_id}) est entierement nulle "
                    f"(taux de valeurs manquantes 100 %, seuil de qualite {max_missing:.0%}). "
                    "La mesure de derive de cette colonne est indisponible, pas egale a zero."
                ),
                "investigation_action": (
                    f"Controler la collecte et le calcul de {name} dans le lot {batch.role} ; "
                    "corriger la source avant d'interpreter la derive."
                ),
                "details": {"batch_id": batch.batch_id, "missing_count": missing, "row_count": rows,
                            "missing_rate": 1.0, "max_missing_rate": max_missing},
            })
            continue
        if batch.role != "current":
            continue
        exact_rate = Fraction(missing, rows)
        exact_reference = _reference_missing_rate(reference, column)
        exact_increase = exact_rate - exact_reference
        if exact_rate > exact_max_missing and exact_increase > exact_max_increase:
            reference_rate = round(float(exact_reference), 6)
            increase = round(float(exact_increase), 6)
            findings.append({
                "rule_id": "taux_valeurs_manquantes_depasse",
                "severity": q["missing_rate_severity"],
                "batch": batch.role,
                "role": column["role"],
                "column": name,
                "target_identifier": name,
                "method": "taux_valeurs_manquantes",
                "metric": "missing_rate",
                "measured_value": rate,
                "threshold": max_missing,
                "comparison": ">",
                "title": f"Taux de valeurs manquantes depasse : {name} ({batch.role})",
                "message": (
                    f"La colonne {name} du lot {batch.role} ({batch.batch_id}) presente un taux de "
                    f"valeurs manquantes de {rate:.2%} ({missing}/{rows}), au-dessus du seuil "
                    f"de {max_missing:.2%}, contre {reference_rate:.2%} dans le lot de reference "
                    f"(hausse de {100 * increase:.2f} points, maximum autorise "
                    f"{100 * max_increase:.2f} points)."
                ),
                "investigation_action": (
                    f"Identifier l'origine des valeurs manquantes de {name} dans le lot "
                    f"{batch.role}, verifier la jointure ou l'extraction, puis relancer le lot."
                ),
                "details": {"batch_id": batch.batch_id, "missing_count": missing, "row_count": rows,
                            "missing_rate": rate, "max_missing_rate": max_missing,
                            "reference_missing_rate": reference_rate,
                            "missing_rate_increase": increase,
                            "max_missing_rate_increase": max_increase},
            })
    return findings


def evaluate_quality_and_distributions(
    reference: Batch,
    current: Batch,
    score: ResolvedScore,
    rules: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    columns = monitored_columns(reference, current)
    quality = {
        "reference": summarize_batch_quality(reference, columns, rules),
        "current": summarize_batch_quality(current, columns, rules),
    }
    distributions = {
        "reference": summarize_batch_distributions(reference, columns),
        "current": summarize_batch_distributions(current, columns),
        "score_availability": score_availability(reference, current),
    }
    findings = (_quality_findings_for_batch(reference, columns, rules)
                + _quality_findings_for_batch(current, columns, rules, reference))
    return quality, distributions, findings
