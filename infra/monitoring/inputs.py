"""Chargement, normalisation et controle des lots de surveillance T26.

Deux formats d'entree sont acceptes pour les scores :

- un fichier de scores T11/T14/T15 (``probability``, ``risk_class``,
  ``model_version``, ``threshold``, ``decision_version``...) ;
- un export ``app_read.model_metrics`` (``customer_key``, ``source``,
  ``batch_id``, ``kind``, ``as_of``, ``value``, ``label``, ``unit``,
  ``horizon``, ``version``, ``data_origin``, ``reason``...).

La colonne ``label`` d'un lot ou d'un export ``model_metrics`` est toujours
interpretation comme une classe predite ou un segment, jamais comme un resultat
observe. Les resultats observes proviennent uniquement du fichier ``--labels``
separe (voir ``performance.py``), date par ``label_known_at`` et mature a
``as_of``.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .contracts import (
    DATA_ORIGINS,
    KEY_COLUMNS,
    ResolvedScore,
    SourceContract,
    resolve_score,
    source_contract,
)
from .errors import MonitoringInputError

_MONTHS_RE = re.compile(r"^(\d{1,3})\s+mois$")


@dataclass
class Batch:
    role: str
    batch_id: str
    path: Path
    scores_path: Path | None
    source: str
    data_origin: str
    model_version: str
    feature_version: str
    score_kind: str
    score_column: str
    score_unit: str
    score_horizon: str | None
    score_horizon_days: int
    score_value_type: str
    score_minimum: float | None
    score_maximum: float | None
    score_allowed_categories: tuple[str, ...] | None
    score_evaluation: str
    decision_threshold: float | None
    decision_version: str | None
    frame: pd.DataFrame
    score_present: bool
    score_missing_reason: str | None
    predicted_label_present: bool
    dropped_score_rows: int
    dropped_score_reasons: dict[str, int]
    rows_without_score: int
    score_rows_matched: int
    score_input_format: str | None
    row_count: int
    period_start: str | None
    period_end: str | None
    feature_columns: tuple[str, ...]
    numeric_features: tuple[str, ...]
    categorical_features: tuple[str, ...]
    warnings: list[str] = field(default_factory=list)

    @property
    def score_value_kind(self) -> str:
        return "numerique" if self.score_value_type in ("probability", "numeric") else "categoriel"


@dataclass
class PreparedScores:
    frame: pd.DataFrame | None
    meta: dict[str, Any]
    missing_reason: str | None = None
    input_format: str | None = None


def _is_missing_scalar(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    try:
        result = pd.isna(value)
        return bool(result) if not isinstance(result, (list, tuple, np.ndarray)) else False
    except Exception:  # pragma: no cover - defensif
        return False


def read_table(path: Path, role: str) -> pd.DataFrame:
    """Lit Parquet, CSV (UTF-8) ou JSON (liste d'objets / {'rows': [...]})."""
    if not path.is_file():
        raise MonitoringInputError(
            "fichier_introuvable",
            f"Fichier introuvable pour {role} : {path}.",
            details={"role": role},
        )
    suffix = path.suffix.lower()
    try:
        if suffix == ".parquet":
            frame = pd.read_parquet(path)
        elif suffix == ".csv":
            frame = pd.read_csv(path, encoding="utf-8")
        elif suffix == ".json":
            payload = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(payload, dict):
                rows = payload.get("rows", payload.get("items", payload.get("alerts")))
                payload = rows if isinstance(rows, list) else payload
            frame = pd.DataFrame(payload)
        else:
            raise MonitoringInputError(
                "format_non_supporte",
                f"Format non pris en charge pour {role} : {suffix or 'sans extension'} "
                "(formats acceptes : .parquet, .csv, .json).",
                details={"role": role, "extension": suffix},
            )
    except MonitoringInputError:
        raise
    except Exception as exc:  # lecture corrompue, JSON invalide...
        raise MonitoringInputError(
            "lecture_impossible",
            f"Lecture impossible du fichier {role} ({type(exc).__name__}).",
            details={"role": role, "path": str(path), "error": type(exc).__name__},
        ) from exc
    if not isinstance(frame, pd.DataFrame):
        raise MonitoringInputError("lecture_impossible", f"Le fichier {role} ne contient pas de tableau.")
    return frame


def _normalize_native_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """Aligne les noms de colonnes T15 (``as_of``, ``rule_version``) sur ceux de T26.

    Une colonne ``prediction_at``, ``model_version`` ou ``version`` presente garde
    la priorite. L'export ``app_read.model_metrics`` ne passe pas par cette fonction.
    """
    aliases: dict[str, pd.Series] = {}
    if "prediction_at" not in frame.columns and "as_of" in frame.columns:
        aliases["prediction_at"] = frame["as_of"]
    if not {"model_version", "version"} & set(frame.columns) and "rule_version" in frame.columns:
        aliases["model_version"] = frame["rule_version"]
    return frame.assign(**aliases) if aliases else frame


def _require_timezone(series: pd.Series, *, role: str, column: str) -> None:
    """Refuse les dates sans fuseau (export ``app_read.model_metrics``)."""
    def is_naive(value: Any) -> bool:
        try:
            return not _is_missing_scalar(value) and pd.Timestamp(value).tzinfo is None
        except Exception:
            return False  # parse_utc_series signale la date invalide.

    if pd.api.types.is_datetime64_dtype(series) or any(map(is_naive, series.tolist())):
        raise MonitoringInputError(
            "date_sans_fuseau",
            f"La colonne {column} du lot {role} doit porter un fuseau horaire (UTC).",
            details={"role": role, "column": column},
        )


def parse_utc_series(series: pd.Series, *, role: str, column: str) -> pd.Series:
    """Convertit une colonne d'instants en UTC ; une date sans fuseau est lue comme UTC."""
    if isinstance(series.dtype, pd.DatetimeTZDtype):
        return series.dt.tz_convert("UTC")
    if pd.api.types.is_datetime64_dtype(series):
        return series.dt.tz_localize("UTC")
    parsed: list[Any] = []
    for value in series.tolist():
        if _is_missing_scalar(value):
            parsed.append(pd.NaT)
            continue
        if isinstance(value, str):
            text = value.strip()
            if text.endswith("Z"):
                text = text[:-1] + "+00:00"
            try:
                stamp = pd.Timestamp(text)
                if stamp.tzinfo is None:
                    # Sans fuseau, seul le format ISO 8601 est accepte (ni "now", ni 01/02/2026).
                    datetime.fromisoformat(text)
            except Exception as exc:
                raise MonitoringInputError(
                    "date_invalide",
                    f"Date invalide dans la colonne {column} du lot {role}.",
                    details={"role": role, "column": column},
                ) from exc
        else:
            try:
                if isinstance(value, (bool, int, float, np.number)):
                    raise TypeError("un nombre n'est pas une date")
                stamp = pd.Timestamp(value)
            except Exception as exc:
                raise MonitoringInputError(
                    "date_invalide",
                    f"Date invalide dans la colonne {column} du lot {role}.",
                    details={"role": role, "column": column},
                ) from exc
        if stamp is pd.NaT or pd.isna(stamp):
            parsed.append(pd.NaT)
            continue
        parsed.append(stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC"))
    try:
        return pd.to_datetime(pd.Series(parsed, index=series.index), utc=True)
    except Exception as exc:
        raise MonitoringInputError(
            "date_invalide",
            f"Date invalide dans la colonne {column} du lot {role}.",
            details={"role": role, "column": column},
        ) from exc


def parse_utc_value(value: Any, *, role: str, field_name: str) -> pd.Timestamp:
    """Parse un instant ISO 8601 avec fuseau ; refuse les dates naives."""
    if isinstance(value, pd.Timestamp):
        stamp = value
    elif isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            stamp = pd.Timestamp(text)
        except Exception as exc:
            raise MonitoringInputError(
                "date_invalide",
                f"Date invalide pour {field_name} ({role}).",
                details={"role": role, "field": field_name},
            ) from exc
    else:
        try:
            stamp = pd.Timestamp(value)
        except Exception as exc:
            raise MonitoringInputError(
                "date_invalide",
                f"Date invalide pour {field_name} ({role}).",
                details={"role": role, "field": field_name},
            ) from exc
    if stamp is pd.NaT or pd.isna(stamp):
        raise MonitoringInputError(
            "date_invalide",
            f"Date manquante pour {field_name} ({role}).",
            details={"role": role, "field": field_name},
        )
    if stamp.tzinfo is None:
        raise MonitoringInputError(
            "date_sans_fuseau",
            f"La date {field_name} ({role}) doit porter un fuseau horaire (UTC).",
            details={"role": role, "field": field_name},
        )
    return stamp.tz_convert("UTC")


def iso_utc(value: Any) -> str | None:
    if value is None or _is_missing_scalar(value):
        return None
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        stamp = stamp.tz_localize("UTC")
    return stamp.tz_convert("UTC").isoformat().replace("+00:00", "Z")


def _require_columns(frame: pd.DataFrame, required: set[str], *, role: str) -> None:
    missing = sorted(required - set(frame.columns))
    if missing:
        raise MonitoringInputError(
            "colonne_obligatoire_absente",
            f"Colonnes obligatoires absentes du lot {role} : {', '.join(missing)}.",
            details={"role": role, "missing_columns": missing},
        )


def _text_constant(
    frame: pd.DataFrame,
    column: str,
    *,
    role: str,
    expected: str | None,
    code: str,
    field_name: str | None = None,
    allow_missing: bool = True,
) -> str | None:
    """Verifie qu'une colonne textuelle est constante (et egale a l'attendu)."""
    if column not in frame.columns:
        return None
    field_name = field_name or column
    values = frame[column]
    non_null = values.dropna()
    unique = pd.unique(non_null.astype(str)) if len(non_null) else np.array([])
    if len(unique) > 1:
        raise MonitoringInputError(
            code,
            f"La colonne {column} du lot {role} contient plusieurs valeurs incompatibles ({field_name}).",
            details={"role": role, "field": field_name, "distinct_values": sorted(map(str, unique))[:10]},
        )
    if len(values) != len(non_null):
        if len(unique) > 0 and not allow_missing:
            raise MonitoringInputError(
                code,
                f"La colonne {column} du lot {role} contient des valeurs manquantes.",
                details={"role": role, "field": field_name, "missing": int(len(values) - len(non_null))},
            )
        if len(unique) == 0 and not allow_missing:
            raise MonitoringInputError(
                code,
                f"La colonne {column} du lot {role} est entierement nulle.",
                details={"role": role, "field": field_name},
            )
    resolved = str(unique[0]) if len(unique) else None
    if resolved is not None and expected is not None and resolved != expected:
        raise MonitoringInputError(
            code,
            f"Metadonnee {field_name} incompatible dans le lot {role} : "
            f"{resolved!r} au lieu de {expected!r}.",
            details={"role": role, "field": field_name, "expected": expected, "observed": resolved},
        )
    return resolved


def _merge_metadata(
    candidates: list[tuple[str, Any]],
    *,
    field_name: str,
    code: str,
) -> Any:
    values: list[Any] = []
    for _origin, value in candidates:
        if value is None:
            continue
        if isinstance(value, float) and math.isnan(value):
            continue
        if value not in values:
            values.append(value)
    if len(values) > 1:
        raise MonitoringInputError(
            code,
            f"Metadonnees {field_name} incompatibles entre les entrees : "
            + ", ".join(map(str, values))
            + ".",
            details={"field": field_name, "values": [str(v) for v in values]},
        )
    return values[0] if values else None


def _normalize_categorical_values(series: pd.Series) -> pd.Series:
    converted: list[Any] = []
    for value in series.tolist():
        if _is_missing_scalar(value):
            converted.append(None)
            continue
        text = str(value)
        if not text.strip():
            converted.append(None)
        elif isinstance(value, (float, np.floating)) and float(value).is_integer():
            converted.append(str(int(value)))
        else:
            converted.append(text)
    return pd.Series(converted, index=series.index, dtype="object")


def _normalize_numeric(series: pd.Series, *, role: str, column: str) -> pd.Series:
    if pd.api.types.is_bool_dtype(series):
        raise MonitoringInputError(
            "type_invalide",
            f"Type invalide pour {column} dans le lot {role} (booleen refuse).",
            details={"role": role, "column": column},
        )
    if pd.api.types.is_numeric_dtype(series):
        values = series.astype("float64")
    else:
        converted = pd.to_numeric(series, errors="coerce")
        failed = series.notna() & converted.isna()
        if bool(failed.any()):
            raise MonitoringInputError(
                "type_invalide",
                f"Valeurs non numeriques dans la colonne {column} du lot {role}.",
                details={"role": role, "column": column, "count": int(failed.sum())},
            )
        values = converted.astype("float64")
    non_null = values.dropna()
    infinite = np.isinf(non_null.to_numpy(dtype=float))
    if bool(infinite.any()):
        raise MonitoringInputError(
            "valeur_non_finie",
            f"Valeurs non finies (infini) dans la colonne {column} du lot {role}.",
            details={"role": role, "column": column, "count": int(infinite.sum())},
        )
    return values


def _normalize_feature_frame(
    frame: pd.DataFrame,
    *,
    role: str,
    source: str,
    contract: SourceContract,
) -> pd.DataFrame:
    """Valide cles, types et domaines des variables ; renvoie une copie canonique."""
    if frame.empty:
        raise MonitoringInputError("lot_vide", f"Le lot {role} est vide (0 ligne).", details={"role": role})
    required = set(KEY_COLUMNS) | set(contract.features)
    _require_columns(frame, required, role=role)
    # Accumuler les colonnes normalisees puis construire le DataFrame en une
    # seule passe (evite la fragmentation pour les sources a ~200 colonnes).
    normalized: dict[str, pd.Series] = {}
    keys = frame["customer_key"]
    if keys.isna().any():
        raise MonitoringInputError("cle_client_invalide", f"Cle client manquante dans le lot {role}.")
    keys_as_text = keys.astype(str)
    valid_prefix = keys_as_text.map(lambda v: v.startswith(source + ":") and len(v) > len(source) + 1)
    if not bool(valid_prefix.all()):
        raise MonitoringInputError(
            "cle_client_invalide",
            f"Cle client incompatible avec la source {source} dans le lot {role}.",
            details={"role": role, "source": source, "invalid_count": int((~valid_prefix).sum())},
        )
    normalized["customer_key"] = keys_as_text
    parsed_dates = parse_utc_series(frame["prediction_at"], role=role, column="prediction_at")
    if parsed_dates.isna().any():
        raise MonitoringInputError(
            "date_invalide",
            f"Date de prediction manquante dans le lot {role}.",
            details={"role": role, "missing_count": int(parsed_dates.isna().sum())},
        )
    normalized["prediction_at"] = parsed_dates

    for column in contract.numerical_features:
        values = _normalize_numeric(frame[column], role=role, column=column)
        if bool(values.isna().all()):
            raise MonitoringInputError(
                "colonne_entierement_nulle",
                f"La colonne obligatoire {column} du lot {role} est entierement nulle.",
                details={"role": role, "column": column, "measure_status": "indisponible",
                         "reason": "colonne_entierement_nulle"},
            )
        bounds = contract.numerical_domains.get(column)
        if bounds is not None:
            low, high = bounds
            outside = pd.Series(False, index=values.index)
            if low is not None:
                outside |= values < low
            if high is not None:
                outside |= values > high
            if bool(outside.any()):
                raise MonitoringInputError(
                    "valeur_hors_domaine",
                    f"Valeurs hors domaine dans la colonne {column} du lot {role}.",
                    details={"role": role, "column": column, "count": int(outside.sum()),
                             "bounds": {"min": low, "max": high}},
                )
        normalized[column] = values

    for column in contract.categorical_features:
        values = _normalize_categorical_values(frame[column])
        if bool(values.isna().all()):
            raise MonitoringInputError(
                "colonne_entierement_nulle",
                f"La colonne obligatoire {column} du lot {role} est entierement nulle.",
                details={"role": role, "column": column, "measure_status": "indisponible",
                         "reason": "colonne_entierement_nulle"},
            )
        normalized[column] = values

    out = pd.DataFrame(normalized, index=frame.index)
    dupes = out.duplicated(subset=list(KEY_COLUMNS), keep=False)
    if bool(dupes.any()):
        raise MonitoringInputError(
            "doublons_cles",
            f"Doublons de cle (customer_key, prediction_at) dans le lot {role}.",
            details={"role": role, "rows": int(dupes.sum())},
        )
    return out


def _check_temporal_integrity(
    frame: pd.DataFrame,
    *,
    role: str,
    prediction_column: str = "prediction_at",
) -> list[str]:
    """Detecte les fuites temporelles dans les colonnes de datation T10/T11."""
    warnings: list[str] = []
    if prediction_column not in frame.columns:
        return warnings
    prediction = parse_utc_series(frame[prediction_column], role=role, column=prediction_column)
    if prediction.isna().any():
        raise MonitoringInputError(
            "date_invalide",
            f"Date de prediction manquante dans le lot {role}.",
            details={"role": role, "column": prediction_column},
        )
    parsed: dict[str, pd.Series] = {}
    for column in ("observed_through", "available_at", "observation_end", "published_at", "expires_at"):
        if column not in frame.columns:
            continue
        non_null = frame[column].notna()
        if not bool(non_null.any()):
            continue
        series = parse_utc_series(frame[column], role=role, column=column)
        parsed[column] = series

    def violation(left: str, right: str, relation: str, left_series: pd.Series, right_series: pd.Series) -> None:
        mask = left_series.notna() & right_series.notna()
        if not bool(mask.any()):
            return
        lvals = left_series[mask]
        rvals = right_series[mask]
        if relation == "<=":
            bad = lvals > rvals
            text = f"{left} <= {right}"
        else:
            bad = lvals < rvals
            text = f"{left} >= {right}"
        count = int(bad.sum())
        if count:
            raise MonitoringInputError(
                "fuite_temporelle",
                f"Relation temporelle invalide dans le lot {role} : {text} viole pour {count} ligne(s).",
                details={"role": role, "relation": text, "violations": count},
            )

    if "observed_through" in parsed and "available_at" in parsed:
        violation("observed_through", "available_at", "<=", parsed["observed_through"], parsed["available_at"])
    if "available_at" in parsed:
        violation("available_at", "prediction_at", "<=", parsed["available_at"], prediction)
    if "observed_through" in parsed:
        violation("observed_through", "prediction_at", "<=", parsed["observed_through"], prediction)
    if "observation_end" in parsed:
        violation("observation_end", "prediction_at", "<=", parsed["observation_end"], prediction)
    if "published_at" in parsed:
        violation("published_at", "prediction_at", "<=", parsed["published_at"], prediction)
    if "expires_at" in parsed:
        violation("prediction_at", "expires_at", "<=", prediction, parsed["expires_at"])
    return warnings


def _coerce_threshold(value: Any, *, role: str, score: ResolvedScore) -> float | None:
    if value is None or _is_missing_scalar(value):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise MonitoringInputError(
            "metadonnee_incompatible",
            f"Seuil de decision non numerique dans le lot {role}.",
            details={"role": role, "field": "threshold"},
        ) from exc
    if not math.isfinite(number):
        raise MonitoringInputError(
            "metadonnee_incompatible",
            f"Seuil de decision non fini dans le lot {role}.",
            details={"role": role, "field": "threshold"},
        )
    if score.value_type == "probability" and not 0.0 <= number <= 1.0:
        raise MonitoringInputError(
            "metadonnee_incompatible",
            f"Seuil de decision hors [0, 1] dans le lot {role}.",
            details={"role": role, "field": "threshold", "threshold": number},
        )
    return number


def _extract_threshold_column(frame: pd.DataFrame, *, role: str, score: ResolvedScore,
                              column: str = "threshold") -> float | None:
    if column not in frame.columns:
        return None
    values = frame[column].dropna()
    if len(values) == 0:
        return None
    numeric = _normalize_numeric(values, role=role, column=column)
    unique = pd.unique(numeric.astype(float))
    if len(unique) > 1:
        raise MonitoringInputError(
            "metadonnee_incompatible",
            f"Plusieurs seuils de decision dans le lot {role}.",
            details={"role": role, "field": "threshold", "distinct_count": int(len(unique))},
        )
    return _coerce_threshold(float(unique[0]), role=role, score=score)


def _resolve_horizon_metadata(
    *,
    role: str,
    score: ResolvedScore,
    observed_values: list[tuple[str, str | None]],
) -> tuple[str | None, int]:
    """Resout l'horizon (fixe par contrat ou mensuel optionnel pour la CLV)."""
    contract_horizon = score.horizon
    merged = _merge_metadata(observed_values, field_name="horizon", code="horizon_incompatible")
    if merged is None:
        return contract_horizon, int(score.horizon_days)
    if contract_horizon is not None:
        if str(merged) != contract_horizon:
            raise MonitoringInputError(
                "horizon_incompatible",
                f"Horizon incompatible dans le lot {role} : {merged!r} au lieu de {contract_horizon!r}.",
                details={"role": role, "field": "horizon", "expected": contract_horizon, "observed": str(merged)},
            )
        return contract_horizon, int(score.horizon_days)
    if score.kind in ("revenue_clv", "margin_clv"):
        match = _MONTHS_RE.match(str(merged).strip())
        if not match:
            raise MonitoringInputError(
                "horizon_incompatible",
                f"Horizon CLV invalide dans le lot {role} : {merged!r} (format attendu 'N mois').",
                details={"role": role, "field": "horizon", "observed": str(merged)},
            )
        months = int(match.group(1))
        if months <= 0:
            raise MonitoringInputError(
                "horizon_incompatible",
                f"Horizon CLV nul ou negatif dans le lot {role}.",
                details={"role": role, "field": "horizon", "observed": str(merged)},
            )
        days = int(round(365.25 * months / 12.0))
        return str(merged), days
    raise MonitoringInputError(
        "horizon_incompatible",
        f"Horizon inattendu dans le lot {role} : {merged!r} (aucun horizon contractuel).",
        details={"role": role, "field": "horizon", "observed": str(merged)},
    )


def _validate_score_values(
    series: pd.Series,
    *,
    role: str,
    score: ResolvedScore,
    column: str,
) -> pd.Series:
    if score.value_type in ("probability", "numeric"):
        normalized = _normalize_numeric(series, role=role, column=column)
        non_null = normalized.dropna()
        if score.value_type == "probability":
            outside = (non_null < 0.0) | (non_null > 1.0)
            if bool(outside.any()):
                raise MonitoringInputError(
                    "probabilite_hors_domaine",
                    f"Probabilite hors intervalle [0, 1] dans le lot {role}.",
                    details={"role": role, "column": column, "count": int(outside.sum())},
                )
        elif score.contract.minimum is not None:
            outside = non_null < score.contract.minimum
            if bool(outside.any()):
                raise MonitoringInputError(
                    "valeur_hors_domaine",
                    f"Score negatif hors domaine dans le lot {role}.",
                    details={"role": role, "column": column, "count": int(outside.sum()),
                             "minimum": score.contract.minimum},
                )
        return normalized
    normalized_cat = _normalize_categorical_values(series)
    if score.allowed_categories is not None:
        allowed = set(score.allowed_categories)
        invalid = normalized_cat.dropna().map(lambda v: v not in allowed)
        if bool(invalid.any()):
            raise MonitoringInputError(
                "categorie_hors_domaine",
                f"Categories de score hors domaine dans le lot {role}.",
                details={"role": role, "column": column, "count": int(invalid.sum()),
                         "allowed": list(score.allowed_categories)},
            )
    return normalized_cat


def _score_column_candidates(score: ResolvedScore) -> list[str]:
    if score.value_type == "categorical":
        return [score.kind, "segment_label", "segment", "risk_value_segment", "risk_class", "predicted_label"]
    if score.value_type == "probability":
        return [score.kind, "probability", "score_value", "score"]
    return [score.kind, "value", "score_value", "score"]


def _predicted_label_candidates() -> tuple[str, ...]:
    return ("risk_class", "predicted_label", "label")


def _reason_candidates() -> tuple[str, ...]:
    return ("eligibility_reason", "reason", "score_reason", "unavailable_reason")


def _prepare_scores_model_metrics(
    frame: pd.DataFrame,
    *,
    role: str,
    batch_id: str,
    source: str,
    score: ResolvedScore,
    explicit_column: str | None = None,
) -> PreparedScores:
    meta: dict[str, Any] = {"format": "model_metrics"}
    required = {"customer_key", "source", "batch_id", "kind", "as_of", "value",
                "unit", "version", "data_origin"}
    if frame.empty:
        raise MonitoringInputError("lot_vide", f"Le fichier de scores {role} est vide.", details={"role": f"scores {role}"})
    if explicit_column is not None and explicit_column not in frame.columns:
        raise MonitoringInputError(
            "colonne_obligatoire_absente",
            f"Colonne de score demandee absente du fichier de scores {role} : {explicit_column}.",
            details={"role": f"scores {role}", "column": explicit_column,
                     "available_columns": sorted(map(str, frame.columns))[:50]},
        )
    _require_columns(frame, required, role=f"scores {role}")
    meta["score_column"] = explicit_column or "value"
    if frame["source"].isna().any():
        raise MonitoringInputError("source_incompatible", f"Source manquante dans les scores {role}.")
    sources = set(frame["source"].astype(str).unique())
    if source not in sources:
        raise MonitoringInputError(
            "source_incompatible",
            f"La source {source} est absente des scores {role} (sources presentes : {', '.join(sorted(sources))}).",
            details={"role": f"scores {role}", "source": source, "available_sources": sorted(sources)},
        )
    selected = frame[frame["source"].astype(str).eq(source)].copy()
    if selected.empty or not selected["kind"].astype(str).eq(score.kind).any():
        return PreparedScores(None, meta, "score_absent", "model_metrics")
    selected = selected[selected["kind"].astype(str).eq(score.kind)].copy()
    if selected["batch_id"].isna().any():
        raise MonitoringInputError("lot_incompatible", f"batch_id manquant dans les scores {role}.")
    selected = selected[selected["batch_id"].astype(str).eq(batch_id)].copy()
    if selected.empty:
        return PreparedScores(None, meta, "score_absent", "model_metrics")

    # Metadonnees de definition du score.
    for field_name, column, expected in (("unit", "unit", score.unit),):
        values = selected[column]
        if values.isna().any():
            raise MonitoringInputError(
                "metadonnee_incompatible",
                f"Metadonnee {field_name} manquante dans les scores {role}.",
                details={"role": f"scores {role}", "field": field_name},
            )
        unique = pd.unique(values.astype(str))
        if len(unique) > 1 or str(unique[0]) != expected:
            raise MonitoringInputError(
                "unite_incompatible" if field_name == "unit" else "metadonnee_incompatible",
                f"Metadonnee {field_name} incompatible dans les scores {role}.",
                details={"role": f"scores {role}", "field": field_name, "expected": expected,
                         "observed": sorted(map(str, unique))[:10]},
            )
    if "version" in selected.columns:
        values = selected["version"]
        if values.isna().any() or (values.astype(str).str.strip() == "").any():
            raise MonitoringInputError(
                "metadonnee_incompatible",
                f"Version manquante dans les scores {role}.",
                details={"role": f"scores {role}", "field": "model_version"},
            )
        unique = pd.unique(values.astype(str))
        if len(unique) > 1:
            raise MonitoringInputError(
                "versions_incompatibles",
                f"Plusieurs versions de modele dans les scores {role}.",
                details={"role": f"scores {role}", "field": "model_version",
                         "values": sorted(map(str, unique))[:10]},
            )
        meta["model_version"] = str(unique[0])
    values = selected["data_origin"]
    if values.isna().any():
        raise MonitoringInputError(
            "provenance_absente",
            f"Origine des donnees manquante dans les scores {role}.",
            details={"role": f"scores {role}", "field": "data_origin"},
        )
    unique = pd.unique(values.astype(str))
    if len(unique) > 1:
        raise MonitoringInputError(
            "provenance_incompatible",
            f"Plusieurs origines de donnees dans les scores {role}.",
            details={"role": f"scores {role}", "field": "data_origin", "values": sorted(map(str, unique))[:10]},
        )
    meta["data_origin"] = str(unique[0])
    if meta["data_origin"] not in DATA_ORIGINS:
        raise MonitoringInputError(
            "provenance_incompatible",
            f"Origine des donnees inconnue dans les scores {role} : {meta['data_origin']!r}.",
            details={"role": f"scores {role}", "allowed": list(DATA_ORIGINS)},
        )
    meta["feature_version"] = _text_constant(
        selected, "feature_version", role=f"scores {role}", expected=None,
        code="versions_incompatibles", field_name="feature_version",
    )
    if "horizon" in selected.columns:
        values = selected["horizon"].dropna()
        if len(values):
            unique = pd.unique(values.astype(str))
            if len(unique) > 1:
                raise MonitoringInputError(
                    "horizon_incompatible",
                    f"Plusieurs horizons dans les scores {role}.",
                    details={"role": f"scores {role}", "field": "horizon", "values": sorted(map(str, unique))[:10]},
                )
            meta["horizon"] = str(unique[0])
    threshold_col = _extract_threshold_column(selected, role=f"scores {role}", score=score)
    decision_version = _text_constant(
        selected, "decision_version", role=f"scores {role}", expected=None,
        code="metadonnee_incompatible", field_name="decision_version",
    )
    if "explanations" in selected.columns:
        thresholds: set[float] = set()
        decisions: set[str] = set()
        for text in selected["explanations"].dropna().tolist():
            try:
                payload = json.loads(text) if isinstance(text, str) else text
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            if payload.get("threshold") is not None:
                try:
                    thresholds.add(float(payload["threshold"]))
                except (TypeError, ValueError):
                    pass
            if payload.get("decision_version"):
                decisions.add(str(payload["decision_version"]))
        if len(thresholds) > 1 or len(decisions) > 1:
            raise MonitoringInputError(
                "metadonnee_incompatible",
                f"Metadonnees de decision incoherentes dans explanations ({role}).",
                details={"role": f"scores {role}", "field": "explanations"},
            )
        if thresholds:
            extra_threshold = _coerce_threshold(next(iter(thresholds)), role=f"scores {role}", score=score)
            if threshold_col is not None and extra_threshold != threshold_col:
                raise MonitoringInputError(
                    "metadonnee_incompatible",
                    f"Seuils de decision incoherents dans les scores {role}.",
                    details={"role": f"scores {role}", "field": "threshold"},
                )
            threshold_col = extra_threshold
        if decisions:
            extra_decision = next(iter(decisions))
            if decision_version is not None and extra_decision != decision_version:
                raise MonitoringInputError(
                    "metadonnee_incompatible",
                    f"Versions de decision incoherentes dans les scores {role}.",
                    details={"role": f"scores {role}", "field": "decision_version"},
                )
            decision_version = extra_decision
    meta["threshold"] = threshold_col
    meta["decision_version"] = decision_version

    for column in ("as_of", "expires_at"):
        if column in selected.columns:
            _require_timezone(selected[column], role=f"scores {role}", column=column)
    prediction = parse_utc_series(selected["as_of"], role=f"scores {role}", column="as_of")
    if prediction.isna().any():
        raise MonitoringInputError(
            "date_invalide",
            f"Date as_of manquante dans les scores {role}.",
            details={"role": f"scores {role}", "column": "as_of"},
        )
    customer_keys = selected["customer_key"]
    if customer_keys.isna().any():
        raise MonitoringInputError("cle_client_invalide", f"Cle client manquante dans les scores {role}.")
    keys_text = customer_keys.astype(str)
    valid_prefix = keys_text.map(lambda v: v.startswith(source + ":") and len(v) > len(source) + 1)
    if not bool(valid_prefix.all()):
        raise MonitoringInputError(
            "cle_client_invalide",
            f"Cle client incompatible avec la source {source} dans les scores {role}.",
            details={"role": f"scores {role}", "source": source, "invalid_count": int((~valid_prefix).sum())},
        )
    normalized = pd.DataFrame(index=selected.index)
    normalized["customer_key"] = keys_text
    normalized["prediction_at"] = prediction
    if score.value_type in ("probability", "numeric"):
        source_column = explicit_column or "value"
        raw_value = selected[source_column]
        numeric_value = pd.to_numeric(raw_value, errors="coerce").astype("float64")
        failed = raw_value.notna() & numeric_value.isna()
        if bool(failed.any()):
            raise MonitoringInputError(
                "type_invalide",
                f"Valeur de score non numerique dans l'export model_metrics ({role}).",
                details={"role": f"scores {role}", "column": source_column, "count": int(failed.sum())},
            )
        normalized["score_value"] = numeric_value
        meta["score_column"] = source_column
    else:
        source_column = explicit_column or "value"
        if explicit_column is None and "label" in selected.columns:
            # Repli documente sur label uniquement pour un score categoriel dont
            # la colonne value est entierement nulle et sans --score-column.
            normalized_value = _normalize_categorical_values(selected["value"])
            if bool(normalized_value.isna().all()):
                source_column = "label"
        normalized["score_value"] = selected[source_column]
        meta["score_column"] = source_column
    predicted = _normalize_categorical_values(selected["label"]) if "label" in selected.columns else pd.Series(
        [None] * len(selected), index=selected.index, dtype="object"
    )
    normalized["predicted_label"] = predicted
    normalized["score_reason"] = selected["reason"] if "reason" in selected.columns else None
    if "expires_at" in selected.columns:
        normalized["expires_at"] = parse_utc_series(
            selected["expires_at"], role=f"scores {role}", column="expires_at"
        )
    else:
        normalized["expires_at"] = pd.Series(
            [pd.NaT] * len(selected), index=selected.index, dtype="datetime64[ns, UTC]"
        )
    normalized = normalized.reset_index(drop=True)
    dupes = normalized.duplicated(subset=list(KEY_COLUMNS), keep=False)
    if bool(dupes.any()):
        raise MonitoringInputError(
            "doublons_cles",
            f"Doublons de cle (customer_key, prediction_at) dans les scores {role}.",
            details={"role": f"scores {role}", "rows": int(dupes.sum())},
        )
    return PreparedScores(normalized, meta, None, "model_metrics")


def _prepare_scores_tuples(
    frame: pd.DataFrame,
    *,
    role: str,
    batch_id: str,
    source: str,
    score: ResolvedScore,
    explicit_column: str | None,
) -> PreparedScores:
    meta: dict[str, Any] = {"format": "tuples_scores"}
    if frame.empty:
        raise MonitoringInputError("lot_vide", f"Le fichier de scores {role} est vide.", details={"role": f"scores {role}"})
    _require_columns(frame, {"customer_key", "prediction_at"}, role=f"scores {role}")
    if explicit_column is not None and explicit_column not in frame.columns:
        raise MonitoringInputError(
            "colonne_obligatoire_absente",
            f"Colonne de score demandee absente du fichier de scores {role} : {explicit_column}.",
            details={"role": f"scores {role}", "column": explicit_column,
                     "available_columns": sorted(map(str, frame.columns))[:50]},
        )
    if "source" in frame.columns:
        values = frame["source"].dropna().astype(str)
        if len(values) and any(value != source for value in values.unique()):
            raise MonitoringInputError(
                "source_incompatible",
                f"Source incompatible dans les scores {role}.",
                details={"role": f"scores {role}", "source": source},
            )
    if explicit_column is not None:
        chosen_column = explicit_column
    else:
        chosen_column = next((candidate for candidate in _score_column_candidates(score)
                              if candidate in frame.columns), None)
    predicted_column = next((candidate for candidate in _predicted_label_candidates() if candidate in frame.columns), None)
    if chosen_column is None and score.value_type == "categorical" and predicted_column is not None:
        chosen_column = predicted_column
    meta["score_column"] = chosen_column
    selected = frame.copy()
    if "batch_id" in selected.columns:
        if selected["batch_id"].isna().any():
            raise MonitoringInputError(
                "lot_incompatible",
                f"batch_id manquant dans les scores {role}.",
                details={"role": f"scores {role}", "field": "batch_id"},
            )
        selected = selected[selected["batch_id"].astype(str).eq(batch_id)].copy()
        if selected.empty:
            return PreparedScores(None, meta, "score_absent", "tuples_scores")
    if chosen_column is None:
        return PreparedScores(None, meta, "score_absent", "tuples_scores")
    reason_column = next((candidate for candidate in _reason_candidates() if candidate in selected.columns), None)
    meta["model_version"] = _merge_metadata(
        [
            ("model_version", _text_constant(selected, "model_version", role=f"scores {role}", expected=None,
                                             code="versions_incompatibles", field_name="model_version")),
            ("version", _text_constant(selected, "version", role=f"scores {role}", expected=None,
                                       code="versions_incompatibles", field_name="model_version")),
        ],
        field_name="model_version", code="versions_incompatibles",
    )
    meta["data_origin"] = _text_constant(
        selected, "data_origin", role=f"scores {role}", expected=None,
        code="provenance_incompatible", field_name="data_origin",
    )
    meta["feature_version"] = _text_constant(
        selected, "feature_version", role=f"scores {role}", expected=None,
        code="versions_incompatibles", field_name="feature_version",
    )
    meta["unit"] = _text_constant(
        selected, "unit", role=f"scores {role}", expected=score.unit,
        code="unite_incompatible", field_name="unit",
    )
    meta["horizon"] = _text_constant(
        selected, "horizon", role=f"scores {role}", expected=None,
        code="horizon_incompatible", field_name="horizon",
    )
    meta["threshold"] = _extract_threshold_column(selected, role=f"scores {role}", score=score)
    meta["decision_version"] = _text_constant(
        selected, "decision_version", role=f"scores {role}", expected=None,
        code="metadonnee_incompatible", field_name="decision_version",
    )
    horizon_days_col = None
    for candidate in ("horizon_days_after_expiration", "horizon_days"):
        if candidate in selected.columns and selected[candidate].notna().any():
            horizon_days_col = candidate
            break
    if horizon_days_col is not None:
        values = _normalize_numeric(selected[horizon_days_col], role=f"scores {role}", column=horizon_days_col)
        if values.isna().any():
            raise MonitoringInputError(
                "horizon_incompatible",
                f"Horizon en jours manquant dans les scores {role}.",
                details={"role": f"scores {role}", "column": horizon_days_col},
            )
        unique = pd.unique(values.astype(float))
        if len(unique) > 1:
            raise MonitoringInputError(
                "horizon_incompatible",
                f"Plusieurs horizons en jours dans les scores {role}.",
                details={"role": f"scores {role}", "column": horizon_days_col},
            )
        meta["horizon_days_observed"] = float(unique[0])
    if "effective_horizon_days" in selected.columns and selected["effective_horizon_days"].notna().any():
        values = _normalize_numeric(selected["effective_horizon_days"], role=f"scores {role}",
                                    column="effective_horizon_days")
        non_null = values.dropna()
        if bool((non_null < 0).any()):
            raise MonitoringInputError(
                "horizon_incompatible",
                f"Horizon effectif negatif dans les scores {role}.",
                details={"role": f"scores {role}", "column": "effective_horizon_days"},
            )
        # Le contrat T11 rend effective_horizon_days nul pour les demandes
        # ineligibles (sans contexte d'expiration) : l'absence est licite et
        # comptee, mais jamais transformee en valeur artificielle.
        meta["effective_horizon_days_missing"] = int(len(selected) - len(non_null))
    _check_temporal_integrity(selected, role=f"scores {role}")

    prediction = parse_utc_series(selected["prediction_at"], role=f"scores {role}", column="prediction_at")
    if prediction.isna().any():
        raise MonitoringInputError(
            "date_invalide",
            f"Date de prediction manquante dans les scores {role}.",
            details={"role": f"scores {role}", "column": "prediction_at"},
        )
    customer_keys = selected["customer_key"]
    if customer_keys.isna().any():
        raise MonitoringInputError("cle_client_invalide", f"Cle client manquante dans les scores {role}.")
    keys_text = customer_keys.astype(str)
    valid_prefix = keys_text.map(lambda v: v.startswith(source + ":") and len(v) > len(source) + 1)
    if not bool(valid_prefix.all()):
        raise MonitoringInputError(
            "cle_client_invalide",
            f"Cle client incompatible avec la source {source} dans les scores {role}.",
            details={"role": f"scores {role}", "source": source, "invalid_count": int((~valid_prefix).sum())},
        )
    normalized = pd.DataFrame(index=selected.index)
    normalized["customer_key"] = keys_text
    normalized["prediction_at"] = prediction
    normalized["score_value"] = selected[chosen_column]
    if predicted_column is not None and predicted_column != chosen_column:
        normalized["predicted_label"] = _normalize_categorical_values(selected[predicted_column])
    elif score.value_type == "categorical":
        normalized["predicted_label"] = _normalize_categorical_values(selected[chosen_column])
    else:
        normalized["predicted_label"] = None
    normalized["score_reason"] = selected[reason_column] if reason_column else None
    if "expires_at" in selected.columns:
        normalized["expires_at"] = parse_utc_series(
            selected["expires_at"], role=f"scores {role}", column="expires_at"
        )
    else:
        normalized["expires_at"] = pd.Series(
            [pd.NaT] * len(selected), index=selected.index, dtype="datetime64[ns, UTC]"
        )
    normalized = normalized.reset_index(drop=True)
    dupes = normalized.duplicated(subset=list(KEY_COLUMNS), keep=False)
    if bool(dupes.any()):
        raise MonitoringInputError(
            "doublons_cles",
            f"Doublons de cle (customer_key, prediction_at) dans les scores {role}.",
            details={"role": f"scores {role}", "rows": int(dupes.sum())},
        )
    return PreparedScores(normalized, meta, None, "tuples_scores")


def _prepare_scores(
    path: Path,
    *,
    role: str,
    batch_id: str,
    source: str,
    score: ResolvedScore,
    score_column: str | None,
) -> PreparedScores:
    frame = read_table(path, f"scores {role}")
    if frame.empty:
        raise MonitoringInputError("lot_vide", f"Le fichier de scores {role} est vide.", details={"role": f"scores {role}"})
    if {"kind", "as_of", "value"} <= set(frame.columns):
        return _prepare_scores_model_metrics(
            frame, role=role, batch_id=batch_id, source=source, score=score,
            explicit_column=score_column,
        )
    return _prepare_scores_tuples(
        _normalize_native_columns(frame), role=role, batch_id=batch_id, source=source,
        score=score, explicit_column=score_column,
    )


def _select_feature_batch(
    frame: pd.DataFrame,
    *,
    role: str,
    batch_id: str | None,
) -> tuple[pd.DataFrame, str]:
    raw = frame
    if "batch_id" in raw.columns:
        if raw["batch_id"].isna().any():
            raise MonitoringInputError(
                "lot_incompatible",
                f"Identifiant de lot manquant dans le lot {role}.",
                details={"role": role, "field": "batch_id"},
            )
        unique = list(pd.unique(raw["batch_id"].astype(str)))
        if len(unique) > 1:
            if batch_id is None:
                raise MonitoringInputError(
                    "melange_lots",
                    f"Le fichier {role} contient plusieurs lots ({', '.join(sorted(unique)[:10])}) : "
                    f"preciser --{role}-batch-id pour en selectionner un seul.",
                    details={"role": role, "distinct_batches": len(unique), "batches": sorted(unique)[:10]},
                )
            if batch_id not in unique:
                raise MonitoringInputError(
                    "lot_incompatible",
                    f"Le lot {batch_id} est absent du fichier {role}.",
                    details={"role": role, "batch_id": batch_id, "batches": sorted(unique)[:10]},
                )
            raw = raw[raw["batch_id"].astype(str).eq(batch_id)].copy()
            resolved = batch_id
        else:
            resolved = str(unique[0])
            if batch_id is not None and resolved != batch_id:
                raise MonitoringInputError(
                    "lot_incompatible",
                    f"Lot du fichier {role} different du lot annonce ({resolved!r} au lieu de {batch_id!r}).",
                    details={"role": role, "expected": batch_id, "observed": resolved},
                )
    else:
        if not batch_id or not str(batch_id).strip():
            raise MonitoringInputError(
                "lot_incompatible",
                f"Identifiant de lot {role} absent : renseigner --{role}-batch-id.",
                details={"role": role},
            )
        resolved = str(batch_id)
    if raw.empty:
        raise MonitoringInputError("lot_vide", f"Le lot {role} est vide (0 ligne).", details={"role": role})
    return raw.reset_index(drop=True), resolved


def _predicted_from_features(raw: pd.DataFrame, index: pd.Index) -> tuple[pd.Series, bool]:
    for candidate in _predicted_label_candidates():
        if candidate in raw.columns:
            series = _normalize_categorical_values(raw.loc[index, candidate])
            series.index = index
            return series, bool(series.notna().any())
    return pd.Series([None] * len(index), index=index, dtype="object"), False


def _merge_scores(
    features: pd.DataFrame,
    scores: pd.DataFrame,
    *,
    role: str,
    include_expires: bool = False,
) -> tuple[pd.DataFrame, int, int]:
    scores = scores.copy()
    scores["prediction_at"] = parse_utc_series(scores["prediction_at"], role=f"scores {role}", column="prediction_at")
    if scores["prediction_at"].isna().any():
        raise MonitoringInputError("date_invalide", f"Date de prediction manquante dans les scores {role}.")
    scores["customer_key"] = scores["customer_key"].astype(str)
    dupes = scores.duplicated(subset=list(KEY_COLUMNS), keep=False)
    if bool(dupes.any()):
        raise MonitoringInputError(
            "doublons_cles",
            f"Doublons de cle (customer_key, prediction_at) dans les scores {role}.",
            details={"role": f"scores {role}", "rows": int(dupes.sum())},
        )
    payload_columns = ["score_value", "predicted_label", "score_reason"]
    if include_expires:
        if "expires_at" in scores.columns:
            scores = scores.rename(columns={"expires_at": "_score_expires_at"})
        else:
            scores["_score_expires_at"] = pd.Series(
                [pd.NaT] * len(scores), index=scores.index, dtype="datetime64[ns, UTC]"
            )
        payload_columns.append("_score_expires_at")
    base = features.drop(columns=[col for col in payload_columns if col in features.columns])
    merged = base.merge(
        scores[[*KEY_COLUMNS, *payload_columns]],
        on=list(KEY_COLUMNS),
        how="left",
        indicator="_score_merge",
        validate="one_to_one",
    )
    matched = int(merged["_score_merge"].eq("both").sum())
    unmatched_scores = int(len(scores) - matched)
    merged = merged.drop(columns=["_score_merge"])
    return merged, matched, unmatched_scores


def load_batch(
    *,
    role: str,
    path: Path,
    batch_id: str | None,
    source: str,
    score_kind: str,
    score_column: str | None,
    scores_path: Path | None = None,
    data_origin: str | None = None,
    model_version: str | None = None,
    default_decision_threshold: float = 0.5,
) -> Batch:
    """Charge, selectionne, valide et joint un lot de reference ou courant."""
    score = resolve_score(score_kind, source)
    kkbox_expiry_rule = source == "kkbox" and score.kind == "churn_probability"
    features_raw_all = _normalize_native_columns(read_table(path, role))
    if features_raw_all.empty:
        raise MonitoringInputError("lot_vide", f"Le lot {role} est vide (0 ligne).", details={"role": role})
    if scores_path is None and score_column is not None and score_column not in features_raw_all.columns:
        raise MonitoringInputError(
            "colonne_obligatoire_absente",
            f"Colonne de score demandee absente du lot {role} : {score_column}.",
            details={"role": role, "column": score_column,
                     "available_columns": sorted(map(str, features_raw_all.columns))[:50]},
        )
    features_raw, resolved_batch_id = _select_feature_batch(
        features_raw_all, role=role, batch_id=batch_id,
    )
    # Un score peut exister en plusieurs versions de variables (churn KKBox v1 et v2).
    lot_versions = features_raw["feature_version"].dropna().unique() if "feature_version" in features_raw.columns else []
    contract = source_contract(source, score.kind, str(lot_versions[0]) if len(lot_versions) == 1 else None)
    if "source" in features_raw.columns:
        _text_constant(features_raw, "source", role=role, expected=source,
                       code="source_incompatible", field_name="source", allow_missing=False)

    # Metadonnees portees par le lot de variables.
    feature_origin = _text_constant(
        features_raw, "data_origin", role=role, expected=None,
        code="provenance_incompatible", field_name="data_origin",
    )
    feature_model_version = _merge_metadata(
        [
            ("features", _text_constant(features_raw, "model_version", role=role, expected=None,
                                        code="versions_incompatibles", field_name="model_version")),
            ("features", _text_constant(features_raw, "version", role=role, expected=None,
                                        code="versions_incompatibles", field_name="model_version")),
        ],
        field_name="model_version", code="versions_incompatibles",
    )
    feature_feature_version = _text_constant(
        features_raw, "feature_version", role=role, expected=contract.feature_version,
        code="versions_incompatibles", field_name="feature_version",
    )
    feature_unit = _text_constant(
        features_raw, "unit", role=role, expected=score.unit,
        code="unite_incompatible", field_name="unit",
    )
    feature_horizon = _text_constant(
        features_raw, "horizon", role=role, expected=None,
        code="horizon_incompatible", field_name="horizon",
    )
    feature_threshold = _extract_threshold_column(features_raw, role=role, score=score)
    feature_decision_version = _text_constant(
        features_raw, "decision_version", role=role, expected=None,
        code="metadonnee_incompatible", field_name="decision_version",
    )

    prepared: PreparedScores | None = None
    if scores_path is not None:
        prepared = _prepare_scores(
            scores_path, role=role, batch_id=resolved_batch_id, source=source,
            score=score, score_column=score_column,
        )
    scores_meta = prepared.meta if prepared is not None else {}
    if prepared is not None and prepared.missing_reason is None and prepared.frame is not None:
        frame_score_meta = {
            "model_version": scores_meta.get("model_version"),
            "data_origin": scores_meta.get("data_origin"),
            "feature_version": scores_meta.get("feature_version"),
            "unit": scores_meta.get("unit"),
            "horizon": scores_meta.get("horizon"),
            "threshold": scores_meta.get("threshold"),
            "decision_version": scores_meta.get("decision_version"),
        }
    else:
        frame_score_meta = {}

    resolved_origin = _merge_metadata(
        [("cli", data_origin), ("features", feature_origin), ("scores", frame_score_meta.get("data_origin"))],
        field_name="data_origin", code="provenance_incompatible",
    )
    if resolved_origin is None:
        raise MonitoringInputError(
            "provenance_absente",
            f"Origine des donnees (data_origin) absente pour le lot {role}.",
            details={"role": role},
        )
    if resolved_origin not in DATA_ORIGINS:
        raise MonitoringInputError(
            "provenance_incompatible",
            f"Origine des donnees inconnue pour le lot {role} : {resolved_origin!r}.",
            details={"role": role, "data_origin": resolved_origin, "allowed": list(DATA_ORIGINS)},
        )

    resolved_model_version = _merge_metadata(
        [("cli", model_version), ("features", feature_model_version),
         ("scores", frame_score_meta.get("model_version"))],
        field_name="model_version", code="versions_incompatibles",
    )
    if resolved_model_version is None or not str(resolved_model_version).strip():
        raise MonitoringInputError(
            "definition_score_absente",
            f"Version du modele (definition du score) absente pour le lot {role}.",
            details={"role": role},
        )
    resolved_model_version = str(resolved_model_version).strip()

    resolved_feature_version = _merge_metadata(
        [("contrat", contract.feature_version), ("features", feature_feature_version),
         ("scores", frame_score_meta.get("feature_version"))],
        field_name="feature_version", code="versions_incompatibles",
    )
    if resolved_feature_version is None:
        resolved_feature_version = contract.feature_version

    resolved_unit = _merge_metadata(
        [("contrat", score.unit), ("features", feature_unit), ("scores", frame_score_meta.get("unit"))],
        field_name="unit", code="unite_incompatible",
    )
    if resolved_unit != score.unit:
        raise MonitoringInputError(
            "unite_incompatible",
            f"Unite du score incompatible dans le lot {role}.",
            details={"role": role, "expected": score.unit, "observed": resolved_unit},
        )

    observed_horizons: list[tuple[str, str | None]] = [
        ("features", feature_horizon),
        ("scores", frame_score_meta.get("horizon")),
    ]
    resolved_horizon, horizon_days = _resolve_horizon_metadata(
        role=role, score=score, observed_values=observed_horizons,
    )
    if scores_meta.get("horizon_days_observed") is not None and horizon_days > 0:
        observed_days = float(scores_meta["horizon_days_observed"])
        if abs(observed_days - float(horizon_days)) > 1e-9:
            raise MonitoringInputError(
                "horizon_incompatible",
                f"Horizon en jours incompatible dans les scores {role} : "
                f"{observed_days:g} au lieu de {horizon_days}.",
                details={"role": role, "expected": horizon_days, "observed": observed_days},
            )

    resolved_threshold = _merge_metadata(
        [("features", feature_threshold), ("scores", frame_score_meta.get("threshold"))],
        field_name="threshold", code="metadonnee_incompatible",
    )
    if resolved_threshold is None and score.value_type == "probability":
        resolved_threshold = float(default_decision_threshold)
    resolved_threshold = _coerce_threshold(resolved_threshold, role=role, score=score)

    resolved_decision_version = _merge_metadata(
        [("features", feature_decision_version), ("scores", frame_score_meta.get("decision_version"))],
        field_name="decision_version", code="metadonnee_incompatible",
    )

    # Controles temporels sur les variables avant toute jointure.
    _check_temporal_integrity(features_raw, role=role)

    canonical = _normalize_feature_frame(features_raw, role=role, source=source, contract=contract)
    if kkbox_expiry_rule:
        # Expiration portee par les variables (optionnelle) : conservee pour le
        # controle de coherence avec les scores et les labels KKBox.
        if "expires_at" in features_raw.columns:
            parsed_feature_expires = parse_utc_series(
                features_raw["expires_at"], role=role, column="expires_at"
            )
            parsed_feature_expires.index = canonical.index
            canonical["expires_at"] = parsed_feature_expires
        else:
            canonical["expires_at"] = pd.Series(
                [pd.NaT] * len(canonical), index=canonical.index, dtype="datetime64[ns, UTC]"
            )

    canonical["predicted_label"], predicted_label_present = _predicted_from_features(features_raw, canonical.index)
    canonical["score_reason"] = pd.Series([None] * len(canonical), index=canonical.index, dtype="object")
    canonical["score_value"] = np.nan
    dropped_scores = 0
    dropped_reasons: dict[str, int] = {}
    score_rows_matched = 0
    resolved_score_column: str | None = None
    score_present = False
    score_missing_reason: str | None = None
    score_input_format: str | None = None
    rows_without_score = len(canonical)

    if prepared is not None:
        score_input_format = prepared.input_format
        if prepared.frame is None or prepared.missing_reason is not None:
            score_missing_reason = prepared.missing_reason or "score_absent"
        else:
            score_frame = prepared.frame
            merged, matched, unmatched = _merge_scores(
                canonical, score_frame, role=role, include_expires=kkbox_expiry_rule
            )
            score_rows_matched = matched
            resolved_score_column = scores_meta.get("score_column")
            dropped_scores = unmatched
            if matched == 0:
                raise MonitoringInputError(
                    "jointure_incompatible",
                    f"Aucune cle (customer_key, prediction_at) commune entre le lot {role} et ses scores : "
                    "verifier le lot, les dates de prediction et l'absence de melange de lots.",
                    details={
                        "role": role,
                        "feature_rows": int(len(canonical)),
                        "score_rows_for_batch": int(len(score_frame)),
                        "matched_rows": 0,
                    },
                )
            if kkbox_expiry_rule:
                feature_expires = merged["expires_at"]
                score_expires = merged["_score_expires_at"]
                both_expires = feature_expires.notna() & score_expires.notna()
                contradictions = both_expires & (feature_expires != score_expires)
                if bool(contradictions.any()):
                    raise MonitoringInputError(
                        "expires_at_incoherente",
                        "Expiration incoherente entre variables et scores KKBox pour la meme observation.",
                        details={"role": role, "violations": int(contradictions.sum()),
                                 "relation": "expires_at variables == expires_at scores"},
                    )
                combined_expires = score_expires.where(score_expires.notna(), feature_expires)
                combined_expires.index = canonical.index
                canonical["expires_at"] = combined_expires
            if unmatched:
                feature_keys_index = pd.MultiIndex.from_arrays(
                    [
                        features_raw["customer_key"].astype(str).to_numpy(),
                        parse_utc_series(features_raw["prediction_at"], role=role,
                                         column="prediction_at").to_numpy(),
                    ]
                )
                score_keys_index = pd.MultiIndex.from_arrays(
                    [score_frame["customer_key"].astype(str).to_numpy(),
                     score_frame["prediction_at"].to_numpy()]
                )
                missing_mask = ~score_keys_index.isin(feature_keys_index)
                reasons = score_frame.loc[missing_mask, "score_reason"].fillna("non_precise").astype(str)
                dropped_reasons = {str(k): int(v) for k, v in reasons.value_counts().sort_index().items()}
                unexplained = int(dropped_reasons.get("non_precise", 0))
                if unexplained > 0:
                    raise MonitoringInputError(
                        "jointure_incompatible",
                        f"{unexplained} ligne(s) de score sans cle correspondante dans le lot {role} "
                        "et sans motif d'ineligibilite : jointure refusee pour eviter un melange de lots.",
                        details={
                            "role": role,
                            "unmatched_score_rows": int(unmatched),
                            "unexplained_rows": unexplained,
                            "reasons": dict(sorted(dropped_reasons.items())),
                        },
                    )
            raw_scores = merged["score_value"]
            validated = _validate_score_values(
                raw_scores, role=role, score=score,
                column=str(scores_meta.get("score_column") or score.kind),
            )
            # predicted_label : scores prioritaires si renseigne, sinon features.
            score_predicted = _normalize_categorical_values(merged["predicted_label"])
            score_predicted.index = canonical.index
            if bool(score_predicted.notna().any()):
                canonical["predicted_label"] = score_predicted
                predicted_label_present = True
            canonical["score_reason"] = merged["score_reason"].values
            if bool(validated.notna().any()):
                canonical["score_value"] = validated.values
                score_present = True
                score_missing_reason = None
            else:
                score_present = False
                score_missing_reason = "colonne_entierement_nulle"
    else:
        # Score eventuellement porte par le fichier de variables.
        if score_column is not None:
            chosen = score_column
        else:
            chosen = next((candidate for candidate in _score_column_candidates(score)
                           if candidate in features_raw.columns), None)
        if chosen is not None:
            resolved_score_column = chosen
            score_rows_matched = len(canonical)
            raw_scores = features_raw.loc[canonical.index, chosen]
            validated = _validate_score_values(raw_scores, role=role, score=score, column=chosen)
            if bool(validated.notna().any()):
                canonical["score_value"] = validated.values
                score_present = True
            else:
                score_present = False
                score_missing_reason = "colonne_entierement_nulle"
        else:
            score_present = False
            score_missing_reason = "score_absent"
        reason_col = next((candidate for candidate in _reason_candidates() if candidate in features_raw.columns), None)
        if reason_col is not None:
            canonical["score_reason"] = features_raw.loc[canonical.index, reason_col].astype(object).values

    rows_without_score = int(canonical["score_value"].isna().sum())
    if not score_present:
        rows_without_score = len(canonical)

    dates = canonical["prediction_at"]
    physical_score_column = str(resolved_score_column or score.kind)
    return Batch(
        role=role,
        batch_id=resolved_batch_id,
        path=Path(path),
        scores_path=Path(scores_path) if scores_path is not None else None,
        source=source,
        data_origin=str(resolved_origin),
        model_version=resolved_model_version,
        feature_version=str(resolved_feature_version),
        score_kind=score.kind,
        score_column=physical_score_column,
        score_unit=score.unit,
        score_horizon=resolved_horizon,
        score_horizon_days=int(horizon_days),
        score_value_type=score.value_type,
        score_minimum=score.contract.minimum,
        score_maximum=score.contract.maximum,
        score_allowed_categories=score.allowed_categories,
        score_evaluation=score.evaluation,
        decision_threshold=resolved_threshold,
        decision_version=resolved_decision_version,
        frame=canonical,
        score_present=bool(score_present),
        score_missing_reason=None if score_present else (score_missing_reason or "score_absent"),
        predicted_label_present=bool(predicted_label_present),
        dropped_score_rows=dropped_scores,
        dropped_score_reasons=dropped_reasons,
        rows_without_score=rows_without_score,
        score_rows_matched=score_rows_matched,
        score_input_format=score_input_format,
        row_count=len(canonical),
        period_start=iso_utc(dates.min()),
        period_end=iso_utc(dates.max()),
        feature_columns=contract.features,
        numeric_features=contract.numerical_features,
        categorical_features=contract.categorical_features,
    )


def batch_metadata(batch: Batch) -> dict[str, Any]:
    """Metadonnees agregees d'un lot, sans identifiant client ni ligne brute."""
    return {
        "role": batch.role,
        "batch_id": batch.batch_id,
        "input_file": batch.path.name,
        "scores_file": batch.scores_path.name if batch.scores_path is not None else None,
        "row_count": batch.row_count,
        "period_start": batch.period_start,
        "period_end": batch.period_end,
        "source": batch.source,
        "data_origin": batch.data_origin,
        "model_version": batch.model_version,
        "feature_version": batch.feature_version,
        "score_kind": batch.score_kind,
        "score_column": batch.score_column,
        "score_input_format": batch.score_input_format,
        "score_present": batch.score_present,
        "score_missing_reason": batch.score_missing_reason,
        "score_rows_matched": batch.score_rows_matched,
        "rows_without_score": batch.rows_without_score,
        "dropped_score_rows": batch.dropped_score_rows,
        "dropped_score_reasons": dict(sorted(batch.dropped_score_reasons.items())),
        "predicted_label_present": batch.predicted_label_present,
        "decision_threshold": batch.decision_threshold,
        "decision_version": batch.decision_version,
        "feature_columns": list(batch.feature_columns),
        "numeric_features": list(batch.numeric_features),
        "categorical_features": list(batch.categorical_features),
    }


def check_population_compatibility(reference: Batch, current: Batch) -> dict[str, Any]:
    """Controle que reference et courant decrivent des populations comparables."""
    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: str, code: str,
              expected: Any = None, observed: Any = None) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})
        if not ok:
            raise MonitoringInputError(
                code,
                detail,
                details={"check": name, "expected": expected, "observed": observed},
            )

    check("source", reference.source == current.source,
          f"Meme source de donnees ({reference.source}).", "source_incompatible",
          reference.source, current.source)
    check("score_kind", reference.score_kind == current.score_kind,
          f"Meme type de score ({reference.score_kind}).", "score_incompatible",
          reference.score_kind, current.score_kind)
    check("data_origin", reference.data_origin == current.data_origin,
          f"Meme origine des donnees ({reference.data_origin}).", "provenance_incompatible",
          reference.data_origin, current.data_origin)
    check("model_version", reference.model_version == current.model_version,
          f"Meme version du modele ({reference.model_version}).", "versions_incompatibles",
          reference.model_version, current.model_version)
    check("feature_version", reference.feature_version == current.feature_version,
          f"Meme version des variables ({reference.feature_version}).", "versions_incompatibles",
          reference.feature_version, current.feature_version)
    check("score_column", reference.score_column == current.score_column,
          f"Meme colonne de score ({reference.score_column}).", "score_incompatible",
          reference.score_column, current.score_column)
    check("unite", reference.score_unit == current.score_unit,
          f"Meme unite de score ({reference.score_unit}).", "unite_incompatible",
          reference.score_unit, current.score_unit)
    check("horizon", reference.score_horizon == current.score_horizon,
          f"Meme horizon de score ({reference.score_horizon}).", "horizon_incompatible",
          reference.score_horizon, current.score_horizon)
    check("seuil_decision", reference.decision_threshold == current.decision_threshold,
          f"Meme seuil de decision ({reference.decision_threshold}).", "score_incompatible",
          reference.decision_threshold, current.decision_threshold)
    check("decision_version", reference.decision_version == current.decision_version,
          f"Meme version de decision ({reference.decision_version}).", "score_incompatible",
          reference.decision_version, current.decision_version)
    check("score_value_type", reference.score_value_type == current.score_value_type,
          f"Meme type de valeur de score ({reference.score_value_type}).", "score_incompatible",
          reference.score_value_type, current.score_value_type)
    check("lots_distincts", reference.batch_id != current.batch_id,
          "Le lot de reference et le lot courant sont deux lots distincts.", "lots_identiques",
          "lots distincts", f"{reference.batch_id} == {current.batch_id}")
    ref_max = reference.frame["prediction_at"].max()
    cur_min = current.frame["prediction_at"].min()
    check(
        "periodes",
        bool(ref_max < cur_min),
        "Periode de reference strictement anterieure a la periode courante "
        f"({reference.period_start} -> {reference.period_end} ; "
        f"{current.period_start} -> {current.period_end}).",
        "periodes_incompatibles",
        f"reference < {current.period_start}", reference.period_end,
    )
    reference_keys = set(zip(reference.frame["customer_key"], reference.frame["prediction_at"]))
    current_keys = set(zip(current.frame["customer_key"], current.frame["prediction_at"]))
    check("cles_disjointes", reference_keys.isdisjoint(current_keys),
          "Aucune cle (customer_key, prediction_at) commune aux deux lots (pas de melange de lots).",
          "periodes_incompatibles", "cles disjointes", "intersection non vide")
    check("variables", reference.feature_columns == current.feature_columns,
          "Meme schema de variables pour les deux lots.", "schema_incompatible",
          list(reference.feature_columns), list(current.feature_columns))
    return {
        "compatible": True,
        "checks": checks,
        "data_origin": reference.data_origin,
        "model_version": reference.model_version,
        "feature_version": reference.feature_version,
        "score_kind": reference.score_kind,
        "unit": reference.score_unit,
        "horizon": reference.score_horizon,
        "horizon_days": reference.score_horizon_days,
        "decision_threshold": reference.decision_threshold,
        "decision_version": reference.decision_version,
    }
