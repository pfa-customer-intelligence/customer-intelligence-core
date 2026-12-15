"""Input contracts and temporal validation for the first KKBox churn model."""

import numpy as np
import pandas as pd

KEYS = ["customer_key", "prediction_at"]
FEATURE_VERSION = "kkbox_behavior_v1"
FEATURES = [
    "transaction_count_30d", "paid_amount_30d", "listening_days_30d", "listening_seconds_30d",
]
HORIZON_DAYS = 30
LABEL_COLUMNS = {"expires_at", "label_known_at", "is_churn"}


def check_time(frame, name):
    column = frame[name]
    if not isinstance(column.dtype, pd.DatetimeTZDtype) or column.isna().any():
        raise ValueError(f"{name} exige un instant avec fuseau sur chaque ligne.")
    return column.dt.tz_convert("UTC")


def validate_features(frame):
    expected = {*KEYS, *FEATURES, "feature_version", "batch_id"}
    if frame.empty or set(frame.columns) != expected:
        raise ValueError("Le fichier de variables doit respecter exactement le contrat Feast KKBox v1.")
    frame = frame.copy()
    valid_keys = frame["customer_key"].map(
        lambda value: isinstance(value, str)
        and value.startswith("kkbox:")
        and bool(value.removeprefix("kkbox:").strip())
    )
    if not valid_keys.all() or not frame["feature_version"].eq(FEATURE_VERSION).fillna(False).all():
        raise ValueError("Clé KKBox ou version de variables invalide.")
    frame["prediction_at"] = check_time(frame, "prediction_at")
    if frame.duplicated(KEYS).any():
        raise ValueError("Plusieurs lignes de variables pour une même demande.")
    for name in FEATURES:
        if not pd.api.types.is_numeric_dtype(frame[name]) or pd.api.types.is_bool_dtype(frame[name]):
            raise ValueError(f"Variable non numérique : {name}.")
        values = frame[name].astype("float64")
        if np.isinf(values).any() or values.lt(0).any():
            raise ValueError(f"Valeur hors domaine : {name}.")
        frame[name] = values
    valid_batches = frame["batch_id"].map(lambda value: isinstance(value, str) and bool(value.strip()))
    if (frame[FEATURES].notna().any(axis=1) & ~valid_batches).any():
        raise ValueError("Les variables présentes doivent être rattachées à un lot.")
    return frame


def eligible(frame):
    return frame[FEATURES].notna().any(axis=1)


def partition(features, labels, validation_start, test_start, evaluation_at):
    if set(labels.columns) != {*KEYS, *LABEL_COLUMNS} or labels.empty:
        raise ValueError("Le fichier des labels doit respecter exactement le contrat KKBox.")
    labels = labels.copy()
    for name in ("prediction_at", "expires_at", "label_known_at"):
        labels[name] = check_time(labels, name)
    if labels.duplicated(KEYS).any() or not labels["is_churn"].isin([0, 1]).all():
        raise ValueError("Labels binaires et uniques requis.")
    if (labels["expires_at"] < labels["prediction_at"]).any():
        raise ValueError("La prédiction doit précéder ou coïncider avec l’expiration.")
    mature = labels["expires_at"] + pd.Timedelta(days=HORIZON_DAYS)
    if (labels["label_known_at"] < mature).any():
        raise ValueError("Les labels doivent couvrir les 30 jours après expiration.")
    for boundary in (validation_start, test_start, evaluation_at):
        if boundary.tzinfo is None:
            raise ValueError("Les dates des partitions doivent avoir un fuseau.")
    if not validation_start < test_start < evaluation_at:
        raise ValueError("Ordre attendu : validation, test, évaluation.")
    frame = labels.merge(validate_features(features), on=KEYS, how="left", validate="one_to_one", indicator=True)
    if not frame["_merge"].eq("both").all():
        raise ValueError("Une demande de variables est requise pour chaque label.")
    frame = frame.drop(columns="_merge").sort_values(KEYS).reset_index(drop=True)
    dates = frame["prediction_at"]
    ranges = (
        ("train", dates < validation_start, validation_start),
        ("validation", dates.ge(validation_start) & dates.lt(test_start), test_start),
        ("test", dates.ge(test_start) & dates.lt(evaluation_at), evaluation_at),
    )
    parts, exclusions = {}, {}
    if dates.ge(evaluation_at).any():
        raise ValueError("Une date de prédiction atteint ou dépasse la date d’évaluation.")
    for name, mask, deadline in ranges:
        cohort = frame.loc[mask]
        ready = cohort["label_known_at"].lt(deadline) if name != "test" else cohort["label_known_at"].le(deadline)
        valid_features = eligible(cohort)
        exclusions[name] = {
            "missing_features": int((~valid_features).sum()),
            "unavailable_label_with_features": int((valid_features & ~ready).sum()),
        }
        part = cohort.loc[ready & valid_features]
        if part["is_churn"].nunique() != 2:
            raise ValueError(f"La partition {name} doit contenir les deux classes après les exclusions.")
        parts[name] = part
    return parts, exclusions
