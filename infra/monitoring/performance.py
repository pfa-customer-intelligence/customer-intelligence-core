"""Performance observee a partir de labels separes et matures (T26).

La colonne ``label`` d'un lot de variables, d'un fichier de scores ou d'un
export ``app_read.model_metrics`` est une classe predite ou un segment :
elle n'est jamais utilisee comme verite terrain. Seul le fichier ``--labels``
separe fournit le resultat observe, date par ``label_known_at`` et controle
a la date ``as_of``. Sans labels matures exploitables, le statut est
``non_evaluable`` avec un motif explicite ; aucune metrique n'est inventee et
aucune valeur nulle n'est presentee comme une performance.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .contracts import DATA_ORIGINS, ResolvedScore
from .errors import MonitoringInputError
from .inputs import (
    Batch,
    _is_missing_scalar,
    _normalize_categorical_values,
    _normalize_numeric,
    _text_constant,
    iso_utc,
    parse_utc_series,
    read_table,
)


@dataclass
class LabelsFile:
    path: Path
    frame: pd.DataFrame
    label_column: str
    label_known_at_present: bool
    source_declare: str | None
    data_origin_declare: str | None
    label_version: str | None
    row_count: int
    expires_at_rule_applied: bool = False
    expires_at_provided_rows: int = 0
    expires_at_deduced_rows: int = 0


def _round_metric(value: Any, digits: int = 6) -> float | None:
    if value is None:
        return None
    try:
        as_float = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(as_float):
        return None
    return round(as_float, digits)


def _label_aliases(score: ResolvedScore) -> tuple[str, ...]:
    aliases = list(score.contract.label_aliases)
    for candidate in ("observed_outcome", "outcome", "label"):
        if candidate not in aliases:
            aliases.append(candidate)
    return tuple(aliases)


def _normalize_binary_labels(series: pd.Series, *, role: str = "labels") -> pd.Series:
    values: list[Any] = []
    invalid: list[str] = []
    for value in series.tolist():
        if _is_missing_scalar(value):
            values.append(None)
            continue
        if isinstance(value, (bool, np.bool_)):
            values.append(int(bool(value)))
            continue
        if isinstance(value, (int, np.integer)):
            number = int(value)
            if number in (0, 1):
                values.append(number)
            else:
                invalid.append(str(value))
            continue
        if isinstance(value, (float, np.floating)):
            number = float(value)
            if not math.isfinite(number) or number not in (0.0, 1.0):
                invalid.append(str(value))
            else:
                values.append(int(number))
            continue
        text = str(value).strip()
        if text in ("0", "1"):
            values.append(int(text))
        elif text == "":
            values.append(None)
        else:
            invalid.append(text)
    if invalid:
        raise MonitoringInputError(
            "valeur_hors_domaine",
            f"Labels binaires invalides dans le fichier {role} (valeurs autorisees : 0 ou 1).",
            details={"role": role, "invalid_count": len(invalid), "examples": sorted(set(invalid))[:5]},
        )
    return pd.Series(values, index=series.index, dtype="object")


def load_labels(
    path: Path,
    *,
    source: str,
    score: ResolvedScore,
    horizon_days: int,
) -> LabelsFile:
    frame = read_table(path, "labels")
    if frame.empty:
        raise MonitoringInputError(
            "lot_vide",
            "Le fichier de labels est vide (0 ligne).",
            details={"role": "labels"},
        )
    required = {"customer_key", "prediction_at"}
    missing = sorted(required - set(frame.columns))
    if missing:
        raise MonitoringInputError(
            "colonne_obligatoire_absente",
            f"Colonnes obligatoires absentes du fichier de labels : {', '.join(missing)}.",
            details={"role": "labels", "missing_columns": missing},
        )
    aliases = _label_aliases(score)
    label_column = next((candidate for candidate in aliases if candidate in frame.columns), None)
    if label_column is None:
        raise MonitoringInputError(
            "colonne_obligatoire_absente",
            "Aucune colonne de verite terrain reconnue dans le fichier de labels "
            f"(colonnes attendues pour {score.kind} : {', '.join(aliases)}).",
            details={"role": "labels", "expected_aliases": list(aliases)},
        )
    label_version = _text_constant(
        frame, "label_version", role="labels", expected=None,
        code="metadonnee_incompatible", field_name="label_version",
    )
    source_declare = _text_constant(
        frame, "source", role="labels", expected=source,
        code="source_incompatible", field_name="source",
    )
    data_origin_declare = _text_constant(
        frame, "data_origin", role="labels", expected=None,
        code="provenance_incompatible", field_name="data_origin",
    )
    if data_origin_declare is not None and data_origin_declare not in DATA_ORIGINS:
        raise MonitoringInputError(
            "provenance_incompatible",
            f"Origine des donnees inconnue dans le fichier de labels : {data_origin_declare!r}.",
            details={"role": "labels", "allowed": list(DATA_ORIGINS)},
        )

    keys = frame["customer_key"]
    if keys.isna().any():
        raise MonitoringInputError("cle_client_invalide", "Cle client manquante dans le fichier de labels.")
    keys_text = keys.astype(str)
    valid_prefix = keys_text.map(lambda v: v.startswith(source + ":") and len(v) > len(source) + 1)
    if not bool(valid_prefix.all()):
        raise MonitoringInputError(
            "cle_client_invalide",
            f"Cle client incompatible avec la source {source} dans le fichier de labels.",
            details={"role": "labels", "source": source, "invalid_count": int((~valid_prefix).sum())},
        )
    prediction_at = parse_utc_series(frame["prediction_at"], role="labels", column="prediction_at")
    if prediction_at.isna().any():
        raise MonitoringInputError(
            "date_invalide",
            "Date de prediction manquante dans le fichier de labels.",
            details={"role": "labels", "column": "prediction_at"},
        )

    # Contrat KKBox churn_probability : prediction_at est la veille de
    # l'expiration ciblee ; expires_at = prediction_at + 1 jour et le label
    # n'est exploitable qu'a expires_at + horizon (J+31). Les autres sources
    # et scores conservent leur regle generique inchangee.
    kkbox_expiry_rule = source == "kkbox" and score.kind == "churn_probability"
    expires_at_present = "expires_at" in frame.columns
    expires_at_provided = 0
    expires_at_deduced = 0
    effective_expires: pd.Series | None = None
    if kkbox_expiry_rule:
        if expires_at_present:
            parsed_expires = parse_utc_series(frame["expires_at"], role="labels", column="expires_at")
        else:
            parsed_expires = pd.Series(
                [pd.NaT] * len(frame), index=frame.index, dtype="datetime64[ns, UTC]"
            )
        expected_expires = prediction_at + pd.to_timedelta(1, unit="D")
        provided_mask = parsed_expires.notna()
        contradictions = provided_mask & (parsed_expires != expected_expires)
        if bool(contradictions.any()):
            raise MonitoringInputError(
                "expires_at_incoherente",
                "Expiration incoherente dans le fichier de labels KKBox : expires_at doit valoir "
                "prediction_at + 1 jour (veille de l'expiration ciblee).",
                details={"role": "labels", "violations": int(contradictions.sum()),
                         "relation": "expires_at == prediction_at + 1 jour",
                         "column": "expires_at"},
            )
        expires_at_provided = int(provided_mask.sum())
        expires_at_deduced = int((~provided_mask).sum())
        effective_expires = parsed_expires.where(provided_mask, expected_expires)

    label_known_at_present = "label_known_at" in frame.columns
    if label_known_at_present:
        label_known_at = parse_utc_series(frame["label_known_at"], role="labels", column="label_known_at")
        known_mask = label_known_at.notna()
        if known_mask.any():
            before = known_mask & (label_known_at < prediction_at)
            if bool(before.any()):
                raise MonitoringInputError(
                    "fuite_temporelle",
                    "Fuite temporelle dans le fichier de labels : label_known_at est anterieur a prediction_at.",
                    details={"role": "labels", "violations": int(before.sum()),
                             "relation": "prediction_at <= label_known_at"},
                )
            if kkbox_expiry_rule:
                if horizon_days > 0:
                    full_horizon = effective_expires + pd.to_timedelta(horizon_days, unit="D")
                    too_early = known_mask & (label_known_at < full_horizon)
                    if bool(too_early.any()):
                        raise MonitoringInputError(
                            "horizon_incompatible",
                            "Label connu avant la fin de l'horizon contractuel apres expiration "
                            f"({horizon_days} jours, soit J+{horizon_days + 1} apres prediction_at).",
                            details={"role": "labels", "violations": int(too_early.sum()),
                                     "horizon_days": horizon_days,
                                     "relation": "expires_at + horizon <= label_known_at",
                                     "expires_at_regle": "prediction_at + 1 jour",
                                     "expires_at_deduites": expires_at_deduced},
                        )
            elif horizon_days > 0:
                horizon_min = prediction_at + pd.to_timedelta(horizon_days, unit="D")
                too_early = known_mask & (label_known_at < horizon_min)
                if bool(too_early.any()):
                    raise MonitoringInputError(
                        "horizon_incompatible",
                        "Label connu avant la fin de l'horizon contractuel "
                        f"({horizon_days} jours) dans le fichier de labels.",
                        details={"role": "labels", "violations": int(too_early.sum()),
                                 "horizon_days": horizon_days,
                                 "relation": "prediction_at + horizon <= label_known_at"},
                    )
        if not kkbox_expiry_rule and expires_at_present:
            expires_at = parse_utc_series(frame["expires_at"], role="labels", column="expires_at")
            exp_mask = expires_at.notna()
            if exp_mask.any():
                bad_exp = exp_mask & (expires_at < prediction_at)
                if bool(bad_exp.any()):
                    raise MonitoringInputError(
                        "fuite_temporelle",
                        "Fuite temporelle dans le fichier de labels : expires_at est anterieur a prediction_at.",
                        details={"role": "labels", "violations": int(bad_exp.sum()),
                                 "relation": "prediction_at <= expires_at"},
                    )
                both = exp_mask & known_mask
                bad_known = both & (label_known_at < expires_at)
                if bool(bad_known.any()):
                    raise MonitoringInputError(
                        "fuite_temporelle",
                        "Fuite temporelle dans le fichier de labels : label_known_at est anterieur a expires_at.",
                        details={"role": "labels", "violations": int(bad_known.sum()),
                                 "relation": "expires_at <= label_known_at"},
                    )
                if horizon_days > 0:
                    full_horizon = expires_at + pd.to_timedelta(horizon_days, unit="D")
                    too_early_exp = both & (label_known_at < full_horizon)
                    if bool(too_early_exp.any()):
                        raise MonitoringInputError(
                            "horizon_incompatible",
                            "Label connu avant la fin de l'horizon contractuel apres expiration "
                            f"({horizon_days} jours).",
                            details={"role": "labels", "violations": int(too_early_exp.sum()),
                                     "horizon_days": horizon_days,
                                     "relation": "expires_at + horizon <= label_known_at"},
                        )
    else:
        label_known_at = pd.Series(pd.NaT, index=frame.index, dtype="datetime64[ns, UTC]")

    raw_labels = frame[label_column]
    if score.evaluation == "binary":
        observed = _normalize_binary_labels(raw_labels, role="labels")
    elif score.evaluation == "regression":
        observed = _normalize_numeric(raw_labels, role="labels", column=label_column)
    else:
        observed = _normalize_categorical_values(raw_labels)

    canonical = pd.DataFrame(index=frame.index)
    canonical["customer_key"] = keys_text
    canonical["prediction_at"] = prediction_at
    canonical["label_known_at"] = label_known_at
    canonical["observed_value"] = observed
    if kkbox_expiry_rule:
        canonical["expires_at"] = effective_expires
    canonical = canonical.reset_index(drop=True)
    dupes = canonical.duplicated(subset=["customer_key", "prediction_at"], keep=False)
    if bool(dupes.any()):
        raise MonitoringInputError(
            "doublons_cles",
            "Doublons de cle (customer_key, prediction_at) dans le fichier de labels.",
            details={"role": "labels", "rows": int(dupes.sum())},
        )
    return LabelsFile(
        path=Path(path),
        frame=canonical,
        label_column=label_column,
        label_known_at_present=label_known_at_present,
        source_declare=source_declare,
        data_origin_declare=data_origin_declare,
        label_version=label_version,
        row_count=len(canonical),
        expires_at_rule_applied=kkbox_expiry_rule,
        expires_at_provided_rows=expires_at_provided,
        expires_at_deduced_rows=expires_at_deduced,
    )


def _empty_metrics_block(
    batch: Batch,
    *,
    score: ResolvedScore,
    rules: dict[str, Any],
    as_of: Any,
    labels: LabelsFile | None,
    status: str,
    reason: str,
    coverage: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    default_threshold = (
        batch.decision_threshold
        if batch.decision_threshold is not None
        else float(rules["performance"]["default_decision_threshold"])
    )
    block: dict[str, Any] = {
        "batch_id": batch.batch_id,
        "period_start": batch.period_start,
        "period_end": batch.period_end,
        "evaluation": score.evaluation,
        "score_kind": score.kind,
        "score_present": bool(batch.score_present),
        "score_missing_reason": None if batch.score_present else (batch.score_missing_reason or "score_absent"),
        "as_of": iso_utc(as_of) if as_of is not None else None,
        "label_column": labels.label_column if labels is not None else None,
        "label_version": labels.label_version if labels is not None else None,
        "decision_threshold": default_threshold,
        "status": status,
        "status_label": (
            rules["performance"]["not_evaluable_label"]
            if status == "non_evaluable"
            else "performance observée calculée"
        ),
        "reason": reason,
        "metrics": None,
        "coverage": coverage or {},
    }
    if extra:
        block.update(extra)
    return block


def _coverage_template(batch: Batch, labels: LabelsFile | None, as_of: Any) -> dict[str, Any]:
    return {
        "score_rows": int(batch.row_count),
        "labels_file_rows": int(labels.row_count) if labels is not None else 0,
        "labeled_rows_matched": 0,
        "date_connaissance_label_absente": 0,
        "horizon_non_atteint": 0,
        "label_inconnu": 0,
        "matured_rows": 0,
        "score_absent_on_matured": 0,
        "evaluated_rows": 0,
        "coverage_rate_evaluated_vs_batch": None,
        "coverage_rate_matured_vs_matched": None,
        "coverage_rate_evaluated_vs_matured": None,
    }


def _binary_metrics(
    observed: np.ndarray,
    event_probability: np.ndarray,
    threshold: float,
) -> dict[str, Any]:
    predicted = (event_probability >= threshold).astype(int)
    y_true = observed.astype(int)
    tp = int(((predicted == 1) & (y_true == 1)).sum())
    fp = int(((predicted == 1) & (y_true == 0)).sum())
    tn = int(((predicted == 0) & (y_true == 0)).sum())
    fn = int(((predicted == 0) & (y_true == 1)).sum())
    total = int(len(y_true))
    accuracy = (tp + tn) / total if total else None
    precision = tp / (tp + fp) if (tp + fp) else None
    recall = tp / (tp + fn) if (tp + fn) else None
    specificity = tn / (tn + fp) if (tn + fp) else None
    if precision is not None and recall is not None:
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    else:
        f1 = 0.0 if total else None
    roc_auc: float | None = None
    try:
        from sklearn.metrics import roc_auc_score  # type: ignore

        roc_auc = float(roc_auc_score(y_true, event_probability))
    except Exception:
        roc_auc = None
    brier = float(np.mean((event_probability - y_true) ** 2)) if total else None
    return {
        "n": total,
        "positives": int((y_true == 1).sum()),
        "negatives": int((y_true == 0).sum()),
        "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
        "accuracy": _round_metric(accuracy),
        "precision": _round_metric(precision),
        "recall": _round_metric(recall),
        "specificity": _round_metric(specificity),
        "f1": _round_metric(f1),
        "roc_auc": _round_metric(roc_auc),
        "brier_score": _round_metric(brier),
        "observed_rate": _round_metric(float(np.mean(y_true))) if total else None,
        "predicted_positive_rate": _round_metric(float(np.mean(predicted))) if total else None,
        "mean_predicted_event_probability": _round_metric(float(np.mean(event_probability))) if total else None,
        "decision_threshold": _round_metric(threshold),
    }


def _regression_metrics(observed: np.ndarray, predicted: np.ndarray) -> dict[str, Any]:
    y_true = observed.astype(float)
    y_pred = predicted.astype(float)
    errors = y_true - y_pred
    mae = float(np.mean(np.abs(errors)))
    mse = float(np.mean(errors ** 2))
    rmse = math.sqrt(mse)
    r2: float | None = None
    if len(y_true) >= 2:
        variance = float(np.var(y_true))
        if variance > 0:
            r2 = 1.0 - float(np.sum(errors ** 2)) / float(np.sum((y_true - np.mean(y_true)) ** 2))
    return {
        "n": int(len(y_true)),
        "mae": _round_metric(mae),
        "mse": _round_metric(mse),
        "rmse": _round_metric(rmse),
        "r2": _round_metric(r2),
        "mean_observed": _round_metric(float(np.mean(y_true))),
        "mean_predicted": _round_metric(float(np.mean(y_pred))),
        "observed_std": _round_metric(float(np.std(y_true, ddof=1))) if len(y_true) >= 2 else None,
        "r2_reason": None if r2 is not None else "cible_constante_ou_effectif_insuffisant",
    }


def _multiclass_metrics(observed: list[str], predicted: list[str]) -> dict[str, Any]:
    total = len(observed)
    correct = sum(1 for y, p in zip(observed, predicted) if y == p)
    classes = sorted(set(observed) | set(predicted))
    f1_values: list[float] = []
    per_class: dict[str, dict[str, Any]] = {}
    for cls in classes:
        tp = sum(1 for y, p in zip(observed, predicted) if y == cls and p == cls)
        fp = sum(1 for y, p in zip(observed, predicted) if y != cls and p == cls)
        fn = sum(1 for y, p in zip(observed, predicted) if y == cls and p != cls)
        precision = tp / (tp + fp) if (tp + fp) else 0.0
        recall = tp / (tp + fn) if (tp + fn) else 0.0
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
        f1_values.append(f1)
        per_class[cls] = {
            "support": int(sum(1 for y in observed if y == cls)),
            "precision": _round_metric(precision),
            "recall": _round_metric(recall),
            "f1": _round_metric(f1),
        }
    return {
        "n": int(total),
        "accuracy": _round_metric(correct / total) if total else None,
        "macro_f1": _round_metric(float(np.mean(f1_values))) if f1_values else None,
        "classes_observed": sorted(set(observed)),
        "classes_predicted": sorted(set(predicted)),
        "per_class": per_class,
    }


def _evaluate_batch(
    batch: Batch,
    labels: LabelsFile,
    *,
    as_of: pd.Timestamp,
    score: ResolvedScore,
    rules: dict[str, Any],
) -> dict[str, Any]:
    performance_rules = rules["performance"]
    min_matured = int(performance_rules["min_matured_samples"])
    coverage = _coverage_template(batch, labels, as_of)
    batch_keys = batch.frame[["customer_key", "prediction_at", "score_value", "predicted_label"]].copy()
    label_payload = labels.frame[["customer_key", "prediction_at", "label_known_at", "observed_value"]]
    merged = batch_keys.merge(
        label_payload,
        on=["customer_key", "prediction_at"],
        how="left",
        indicator="_label_merge",
        validate="one_to_one",
    )
    matched_mask = merged["_label_merge"].eq("both")
    matched = int(matched_mask.sum())
    coverage["labeled_rows_matched"] = matched
    if matched == 0:
        return _empty_metrics_block(
            batch, score=score, rules=rules, as_of=as_of, labels=labels,
            status="non_evaluable", reason="aucun_label_apparie", coverage=coverage,
        )
    matched_rows = merged.loc[matched_mask].copy()
    known_at = matched_rows["label_known_at"]
    value_missing = matched_rows["observed_value"].map(_is_missing_scalar)
    date_missing = known_at.isna()
    future = (~date_missing) & (known_at > as_of)
    matured_mask = (~date_missing) & (~future) & (~value_missing)
    coverage["date_connaissance_label_absente"] = int(date_missing.sum())
    coverage["horizon_non_atteint"] = int(future.sum())
    coverage["label_inconnu"] = int((~date_missing & ~future & value_missing).sum())
    coverage["matured_rows"] = int(matured_mask.sum())
    matured = matched_rows.loc[matured_mask].copy()
    coverage["coverage_rate_matured_vs_matched"] = _round_metric(len(matured) / matched)

    def finish_non_evaluable(reason: str, **extra: Any) -> dict[str, Any]:
        block = _empty_metrics_block(
            batch, score=score, rules=rules, as_of=as_of, labels=labels,
            status="non_evaluable", reason=reason, coverage=coverage, extra=extra,
        )
        return block

    if not batch.score_present:
        return finish_non_evaluable(batch.score_missing_reason or "score_absent")
    if len(matured) == 0:
        if coverage["date_connaissance_label_absente"] == matched:
            reason = "date_connaissance_label_absente"
        elif coverage["horizon_non_atteint"] > 0:
            reason = "horizon_non_atteint"
        elif coverage["label_inconnu"] > 0:
            reason = "labels_indisponibles"
        else:
            reason = "aucun_label_mature"
        return finish_non_evaluable(reason)

    if score.evaluation == "multiclass":
        # Un score categoriel (segment) n'est pas numerique : l'absence se
        # controle sur la valeur brute, jamais par conversion numerique.
        score_missing = matured["score_value"].map(_is_missing_scalar).astype(bool)
    else:
        score_numeric = pd.to_numeric(matured["score_value"], errors="coerce")
        score_missing = score_numeric.isna()
    coverage["score_absent_on_matured"] = int(score_missing.sum())
    evaluated = matured.loc[~score_missing].copy()
    coverage["evaluated_rows"] = int(len(evaluated))
    coverage["coverage_rate_evaluated_vs_batch"] = _round_metric(len(evaluated) / batch.row_count)
    coverage["coverage_rate_evaluated_vs_matured"] = (
        _round_metric(len(evaluated) / len(matured)) if len(matured) else None
    )
    if len(evaluated) == 0:
        return finish_non_evaluable("score_absent")
    if len(evaluated) < min_matured:
        return finish_non_evaluable("effectif_mature_insuffisant")

    threshold = (
        float(batch.decision_threshold)
        if batch.decision_threshold is not None
        else float(performance_rules["default_decision_threshold"])
    )

    if score.evaluation == "binary":
        observed = np.array([int(v) for v in evaluated["observed_value"].tolist()], dtype=int)
        probabilities = pd.to_numeric(evaluated["score_value"], errors="coerce").to_numpy(dtype=float)
        observed_classes = {int(v): int((observed == v).sum()) for v in sorted(set(observed.tolist()))}
        if len(observed_classes) < int(performance_rules.get("classification_min_classes", 2)):
            return finish_non_evaluable(
                "une_seule_classe",
                observed_classes={str(k): int(v) for k, v in observed_classes.items()},
            )
        orientation = "probabilite_evenement"
        event_probability = probabilities
        if score.kind.startswith("survival_"):
            orientation = "probabilite_survie_inversee"
            event_probability = 1.0 - probabilities
        metrics = _binary_metrics(observed, event_probability, threshold)
        metrics["score_orientation"] = orientation
        return _empty_metrics_block(
            batch, score=score, rules=rules, as_of=as_of, labels=labels,
            status="calcule", reason=None, coverage=coverage,
            extra={
                "metrics": metrics,
                "observed_classes": {str(k): v for k, v in observed_classes.items()},
            },
        )

    if score.evaluation == "regression":
        observed_values = np.array(
            [float(v) for v in evaluated["observed_value"].tolist()], dtype=float
        )
        predicted_values = pd.to_numeric(evaluated["score_value"], errors="coerce").to_numpy(dtype=float)
        return _empty_metrics_block(
            batch, score=score, rules=rules, as_of=as_of, labels=labels,
            status="calcule", reason=None, coverage=coverage,
            extra={"metrics": _regression_metrics(observed_values, predicted_values)},
        )

    observed_text = [str(v) for v in evaluated["observed_value"].tolist()]
    predicted_text = [str(v) for v in evaluated["score_value"].tolist()]
    observed_classes = {cls: observed_text.count(cls) for cls in sorted(set(observed_text))}
    if len(observed_classes) < int(performance_rules.get("classification_min_classes", 2)):
        return finish_non_evaluable(
            "une_seule_classe",
            observed_classes={str(k): int(v) for k, v in observed_classes.items()},
        )
    return _empty_metrics_block(
        batch, score=score, rules=rules, as_of=as_of, labels=labels,
        status="calcule", reason=None, coverage=coverage,
        extra={"metrics": _multiclass_metrics(observed_text, predicted_text)},
    )


def _check_expires_coherence(batch: Batch, labels: LabelsFile) -> None:
    """Verifie que l'expiration des labels concorde avec scores/variables (KKBox)."""
    if not labels.expires_at_rule_applied:
        return
    if "expires_at" not in batch.frame.columns or "expires_at" not in labels.frame.columns:
        return
    batch_expires = batch.frame[["customer_key", "prediction_at", "expires_at"]]
    label_expires = labels.frame[["customer_key", "prediction_at", "expires_at"]]
    merged = batch_expires.merge(
        label_expires,
        on=["customer_key", "prediction_at"],
        how="inner",
        suffixes=("_lot", "_labels"),
        validate="one_to_one",
    )
    if merged.empty:
        return
    both = merged["expires_at_lot"].notna() & merged["expires_at_labels"].notna()
    contradictions = both & (merged["expires_at_lot"] != merged["expires_at_labels"])
    if bool(contradictions.any()):
        raise MonitoringInputError(
            "expires_at_incoherente",
            "Expiration des labels incoherente avec les scores/variables du lot "
            f"{batch.role} pour la meme observation.",
            details={"role": batch.role, "violations": int(contradictions.sum()),
                     "relation": "expires_at labels == expires_at scores/variables"},
        )


def evaluate_performance(
    reference: Batch,
    current: Batch,
    *,
    labels_path: Path | None,
    as_of: Any,
    score: ResolvedScore,
    rules: dict[str, Any],
) -> dict[str, Any]:
    """Evalue la performance observee des lots de reference et courant."""
    performance_rules = rules["performance"]
    base: dict[str, Any] = {
        "label_policy": performance_rules["ground_truth_policy"],
        "label_known_at_policy": performance_rules.get("label_known_at_policy"),
        "not_evaluable_label": performance_rules["not_evaluable_label"],
        "evaluation": score.evaluation,
        "score_kind": score.kind,
        "labels_file": Path(labels_path).name if labels_path is not None else None,
        "as_of": iso_utc(as_of) if as_of is not None else None,
        "provenance": None,
        "reference": None,
        "current": None,
        "comparison": None,
        "unmatched_label_rows": None,
    }
    if labels_path is None:
        empty_coverage = {
            "score_rows": int(reference.row_count),
            "labels_file_rows": 0,
            "labeled_rows_matched": 0,
            "date_connaissance_label_absente": 0,
            "horizon_non_atteint": 0,
            "label_inconnu": 0,
            "matured_rows": 0,
            "score_absent_on_matured": 0,
            "evaluated_rows": 0,
            "coverage_rate_evaluated_vs_batch": None,
            "coverage_rate_matured_vs_matched": None,
            "coverage_rate_evaluated_vs_matured": None,
        }
        base["reference"] = _empty_metrics_block(
            reference, score=score, rules=rules, as_of=as_of, labels=None,
            status="non_evaluable", reason="verite_terrain_absente", coverage=dict(empty_coverage),
        )
        empty_coverage["score_rows"] = int(current.row_count)
        base["current"] = _empty_metrics_block(
            current, score=score, rules=rules, as_of=as_of, labels=None,
            status="non_evaluable", reason="verite_terrain_absente", coverage=dict(empty_coverage),
        )
        base["comparison"] = {
            "status": "non_evaluable",
            "reason": "verite_terrain_absente",
            "metrics_delta_courant_moins_reference": None,
        }
        base["note"] = (
            "Aucun fichier --labels fourni : la colonne label des lots (classe predite ou segment) "
            "n'est jamais utilisee comme verite terrain."
        )
        return base

    labels = load_labels(
        Path(labels_path),
        source=reference.source,
        score=score,
        horizon_days=reference.score_horizon_days,
    )
    _check_expires_coherence(reference, labels)
    _check_expires_coherence(current, labels)
    if labels.data_origin_declare is not None and labels.data_origin_declare != reference.data_origin:
        raise MonitoringInputError(
            "provenance_incompatible",
            "Origine des labels incompatible avec l'origine des lots.",
            details={
                "labels_data_origin": labels.data_origin_declare,
                "population_data_origin": reference.data_origin,
            },
        )
    if as_of is None:
        as_of = current.frame["prediction_at"].max()
    if not isinstance(as_of, pd.Timestamp):
        as_of = pd.Timestamp(as_of)
    if as_of.tzinfo is None:
        raise MonitoringInputError(
            "date_sans_fuseau",
            "La date as_of doit porter un fuseau horaire (UTC).",
            details={"field": "as_of"},
        )
    as_of = as_of.tz_convert("UTC")
    base["as_of"] = iso_utc(as_of)
    base["provenance"] = {
        "fichier": Path(labels_path).name,
        "label_column": labels.label_column,
        "source_declaree": labels.source_declare,
        "data_origin_declare": labels.data_origin_declare,
        "data_origin_population": reference.data_origin,
        "label_version": labels.label_version,
        "date_connaissance": "label_known_at" if labels.label_known_at_present else None,
        "cles_jointure": ["customer_key", "prediction_at"],
        "verifications": [
            "prefixe_customer_key",
            "jointure_exacte_customer_key_prediction_at",
            "unicite_des_cles",
            "label_known_at_posterieur_a_prediction_at",
            "horizon_contractuel_respecte",
            "maturite_a_as_of",
        ],
        "metadata_fichier": "declarees" if (
            labels.source_declare is not None
            or labels.data_origin_declare is not None
            or labels.label_version is not None
        ) else "absentes_verifiees_par_jointure_et_dates",
    }
    if labels.expires_at_rule_applied:
        base["provenance"]["verifications"].extend([
            "expires_at_prediction_plus_un_jour",
            "coherence_expires_at_scores_variables",
        ])
        base["provenance"]["expires_at"] = {
            "regle": (
                "expires_at = prediction_at + 1 jour "
                "(veille de l'expiration ciblee, contrat kkbox-churn-v1)"
            ),
            "fournies": int(labels.expires_at_provided_rows),
            "deduites": int(labels.expires_at_deduced_rows),
            "horizon_jours": int(reference.score_horizon_days),
            "date_connaissance_minimale": (
                f"expires_at + {int(reference.score_horizon_days)} jours "
                f"(J+{int(reference.score_horizon_days) + 1} apres prediction_at)"
            ),
        }
    union_keys = set(
        zip(reference.frame["customer_key"].astype(str), reference.frame["prediction_at"])
    ) | set(
        zip(current.frame["customer_key"].astype(str), current.frame["prediction_at"])
    )
    labels_keys = set(zip(labels.frame["customer_key"].astype(str), labels.frame["prediction_at"]))
    base["unmatched_label_rows"] = int(len(labels_keys - union_keys))
    ref_block = _evaluate_batch(reference, labels, as_of=as_of, score=score, rules=rules)
    cur_block = _evaluate_batch(current, labels, as_of=as_of, score=score, rules=rules)
    base["reference"] = ref_block
    base["current"] = cur_block
    if ref_block["status"] == "calcule" and cur_block["status"] == "calcule" and ref_block["metrics"] and cur_block["metrics"]:
        deltas: dict[str, Any] = {}
        for key in (
            "accuracy", "precision", "recall", "f1", "macro_f1", "roc_auc",
            "brier_score", "mae", "rmse", "r2",
        ):
            left = ref_block["metrics"].get(key)
            right = cur_block["metrics"].get(key)
            if isinstance(left, (int, float)) and isinstance(right, (int, float)):
                deltas[key] = _round_metric(float(right) - float(left))
        base["comparison"] = {
            "status": "calcule",
            "metrics_delta_courant_moins_reference": deltas,
            "interpretation": (
                "Ecart calcule sur labels separes et matures ; une degradation depassant les seuils "
                "de monitoring_rules_v1 declenche l'alerte degradation_performance, sans "
                "reentrainement ni promotion automatique (validation humaine requise)."
            ),
        }
    else:
        base["comparison"] = {
            "status": "non_evaluable",
            "reason": "metriques_matures_insuffisantes",
            "metrics_delta_courant_moins_reference": None,
        }
    return base


_METRIC_LABELS = {
    "roc_auc": "ROC AUC",
    "accuracy": "accuracy",
    "f1": "F1",
    "brier_score": "score de Brier",
    "rmse": "RMSE",
    "mae": "MAE",
    "r2": "R2",
    "macro_f1": "macro F1",
}


def _metric_value(block: dict[str, Any] | None, key: str) -> float | None:
    if not block or not isinstance(block.get("metrics"), dict):
        return None
    value = block["metrics"].get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _degradation_magnitude(
    reference_value: float,
    current_value: float,
    spec: dict[str, Any],
) -> float | None:
    """Ampleur signee de la degradation (positive = degradation, negative = amelioration)."""
    direction = str(spec["direction"])
    form = str(spec.get("form", "absolute"))
    if direction == "higher_is_better":
        raw = reference_value - current_value
    else:
        raw = current_value - reference_value
    if form == "relative":
        base = abs(reference_value)
        if base == 0:
            return None
        return _round_metric(raw / base)
    return _round_metric(raw)


def _degradation_finding(
    check: dict[str, Any],
    *,
    reference: Batch,
    current: Batch,
    score: ResolvedScore,
    rules: dict[str, Any],
) -> dict[str, Any]:
    degradation_rules = rules["performance"]["degradation"]
    metric_name = str(check["metric"])
    label = _METRIC_LABELS.get(metric_name, metric_name)
    direction = str(check["direction"])
    form = str(check["form"])
    nature = "baisse" if direction == "higher_is_better" else "hausse"
    if form == "relative":
        magnitude_text = f"{nature} relative de {check['measured_value']:.2%}"
    else:
        magnitude_text = f"{nature} absolue de {check['measured_value']:.6f}"
    message = (
        f"Degradation observee de {label} ({metric_name}) entre {reference.batch_id} "
        f"(n={check['reference_evaluated_rows']}) et {current.batch_id} "
        f"(n={check['current_evaluated_rows']}) : {check['reference']:.6f} -> {check['current']:.6f} "
        f"({magnitude_text}, comparaison >= seuil {check['threshold']:.6f}). "
        "Cette alerte est calculee uniquement sur des labels separes et matures a as_of ; "
        "elle ne resulte pas d'une derive statistique."
    )
    action = (
        f"Confirmer la degradation de {metric_name} sur les labels matures, verifier la qualite "
        "des lots et la derive des variables et du score, puis consulter le registre T25. "
        "Aucun reentrainement ni promotion automatique : validation humaine requise."
    )
    return {
        "rule_id": degradation_rules["rule_id"],
        "severity": str(degradation_rules["severity"]),
        "batch": "current",
        "role": "performance",
        "column": metric_name,
        "target_identifier": f"performance:{metric_name}",
        "method": "comparaison_lots_matures",
        "metric": metric_name,
        "measured_value": check["measured_value"],
        "threshold": check["threshold"],
        "comparison": degradation_rules["comparison"],
        "title": f"Degradation de la performance observee : {metric_name} ({current.batch_id})",
        "message": message,
        "investigation_action": action,
        "details": {
            "batch_id": current.batch_id,
            "batch_role": "current",
            "reference_batch_id": reference.batch_id,
            "metric": metric_name,
            "metric_label": label,
            "direction": direction,
            "form": form,
            "metric_direction": degradation_rules["metric_direction"],
            "reference_value": check["reference"],
            "current_value": check["current"],
            "delta_courant_moins_reference": check["delta_courant_moins_reference"],
            "measured_value": check["measured_value"],
            "threshold": check["threshold"],
            "comparison": degradation_rules["comparison"],
            "reference_evaluated_rows": check["reference_evaluated_rows"],
            "current_evaluated_rows": check["current_evaluated_rows"],
            "score_kind": score.kind,
        },
    }


def evaluate_performance_degradation(
    performance: dict[str, Any],
    *,
    reference: Batch,
    current: Batch,
    score: ResolvedScore,
    rules: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Compare les metriques observees et produit les alertes de degradation.

    Aucune alerte n'est produite sans labels separes, matures a ``as_of`` et
    en effectif suffisant dans les deux lots. La colonne ``label`` des lots
    n'entre jamais dans ce calcul.
    """
    degradation_rules = rules["performance"]["degradation"]
    evaluation = score.evaluation
    min_matured = int(degradation_rules["min_matured_samples"])
    configured = degradation_rules["metrics"].get(evaluation, {})
    reference_block = performance.get("reference") or {}
    current_block = performance.get("current") or {}
    comparison = performance.get("comparison") or {}
    reference_rows = int((reference_block.get("coverage") or {}).get("evaluated_rows") or 0)
    current_rows = int((current_block.get("coverage") or {}).get("evaluated_rows") or 0)
    block: dict[str, Any] = {
        "rule_id": degradation_rules["rule_id"],
        "enabled": bool(degradation_rules.get("enabled", True)),
        "evaluation": evaluation,
        "status": "non_evaluable",
        "reason": None,
        "min_matured_samples": min_matured,
        "comparison": degradation_rules["comparison"],
        "metric_direction": degradation_rules["metric_direction"],
        "thresholds": {name: float(spec["threshold"]) for name, spec in configured.items()},
        "reference_evaluated_rows": reference_rows,
        "current_evaluated_rows": current_rows,
        "checks": {},
        "triggered_metrics": [],
        "unavailable_metrics": [],
        "interpretation": (
            "Une degradation n'est retenue que sur des labels separes et matures a as_of, avec au "
            f"moins {min_matured} observations evaluees par lot. Elle signale une baisse observee a "
            "investiguer ; aucun reentrainement ni promotion n'est declenche automatiquement "
            "(validation humaine requise)."
        ),
    }
    if not block["enabled"]:
        block["reason"] = "regle_desactivee"
        return block, []
    if comparison.get("status") != "calcule":
        block["reason"] = str(comparison.get("reason") or "metriques_matures_insuffisantes")
        return block, []
    if reference_rows < min_matured or current_rows < min_matured:
        block["reason"] = "effectif_mature_insuffisant"
        return block, []

    checks: dict[str, Any] = {}
    findings: list[dict[str, Any]] = []
    for metric_name, spec in configured.items():
        reference_value = _metric_value(reference_block, metric_name)
        current_value = _metric_value(current_block, metric_name)
        if reference_value is None or current_value is None:
            block["unavailable_metrics"].append(metric_name)
            continue
        magnitude = _degradation_magnitude(reference_value, current_value, spec)
        if magnitude is None:
            block["unavailable_metrics"].append(metric_name)
            continue
        threshold = float(spec["threshold"])
        check = {
            "metric": metric_name,
            "direction": str(spec["direction"]),
            "form": str(spec.get("form", "absolute")),
            "reference": _round_metric(reference_value),
            "current": _round_metric(current_value),
            "delta_courant_moins_reference": _round_metric(current_value - reference_value),
            "measured_value": magnitude,
            "threshold": threshold,
            "comparison": degradation_rules["comparison"],
            "metric_direction": degradation_rules["metric_direction"],
            "degraded": bool(magnitude >= threshold),
            "reference_evaluated_rows": reference_rows,
            "current_evaluated_rows": current_rows,
        }
        checks[metric_name] = check
        if check["degraded"]:
            findings.append(
                _degradation_finding(
                    check, reference=reference, current=current, score=score, rules=rules,
                )
            )
    block["checks"] = checks
    triggered = [name for name, item in checks.items() if item["degraded"]]
    block["triggered_metrics"] = triggered
    if triggered:
        block["status"] = "detectee"
    elif not checks:
        block["status"] = "non_evaluable"
        block["reason"] = "aucune_metrique_comparable"
    else:
        block["status"] = "non_detectee"
    return block, findings
