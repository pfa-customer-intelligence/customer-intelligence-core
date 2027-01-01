"""Contrats d'entrée et validation temporelle du modèle de churn KKBox (T11).

Trois entrées, chacune séparée et versionnée :

- **variables** : sortie de l'extraction T10, contrat ``kkbox_behavior_v1``.
- **labels** : fichier séparé (``models/churn/labels.py``), contrat ``kkbox_churn_label_v1``.
  Une ligne par ``(customer_key, prediction_at)`` : ``expires_at``, ``label_known_at``,
  ``is_churn``.
- **contexte de scoring** : fourni par l'appelant pour chaque demande scorée (la
  demande ``customer_key``, ``prediction_at``, ``expires_at``). Le score n'est produit
  que si le client est **éligible** : il a un abonnement en cours qui expire après
  la date de prédiction (ou le jour même) et dans l'horizon de prédiction.

Un client non éligible garde sa ligne de sortie avec ``probability`` nulle et un
motif dans ``eligibility_reason`` : jamais un zéro artificiel.
"""

import numpy as np
import pandas as pd

from pipelines.feast.feature_definitions import FEATURE_VERSION_V2, FEATURES_V2

KEYS = ["customer_key", "prediction_at"]
FEATURE_VERSION = "kkbox_behavior_v1"
LABEL_VERSION = "kkbox_churn_label_v1"
CONTEXT_VERSION = "kkbox_churn_context_v1"
FEATURES = [
    "transaction_count_30d", "paid_amount_30d", "listening_days_30d", "listening_seconds_30d",
]
#: Variables par version ; v1 reste la version par défaut de toutes les fonctions (T37).
FEATURE_CONTRACTS = {FEATURE_VERSION: FEATURES, FEATURE_VERSION_V2: list(FEATURES_V2)}
#: Variables v2 qui peuvent être négatives : remise et évolutions.
SIGNED_FEATURES = {"plan_discount", "listening_days_change", "listening_seconds_change"}
#: Horizon de prédiction : fenêtre de renouvellement officielle après expiration.
HORIZON_DAYS = 30
LABEL_COLUMNS = {"expires_at", "label_known_at", "is_churn"}
CONTEXT_COLUMNS = {"customer_key", "prediction_at", "expires_at"}
#: Motifs d'inéligibilité (``eligibility_reason``), exposés dans le fichier de scores.
ELIGIBLE = None
#: Origines de datation d'une demande servie (contrat T10, ``availability_basis``).
AVAILABILITY_BASES = ("publication", "replay", "snapshot")
#: Clé de rapport pour une demande sans motif ou sans origine de datation renseignée.
UNSPECIFIED = "unspecified"


def check_time(frame, name):
    column = frame[name]
    if not isinstance(column.dtype, pd.DatetimeTZDtype) or column.isna().any():
        raise ValueError(f"{name} exige un instant avec fuseau sur chaque ligne.")
    return column.dt.tz_convert("UTC")


def validate_features(frame, version=FEATURE_VERSION):
    names = FEATURE_CONTRACTS[version]
    # On accepte l'extraction T10 complète (avec métadonnées et motif) ou le contrat
    # réduit sans motif ; les deux portent au moins l'ensemble requis.
    required = {*KEYS, *names, "feature_version", "batch_id"}
    optional = {"observed_through", "available_at", "observation_end", "published_at",
                "availability_basis", "unavailable_reason"}
    columns = set(frame.columns)
    if frame.empty or not (required <= columns <= required | optional):
        raise ValueError(f"Le fichier de variables doit respecter le contrat Feast KKBox {version}.")
    frame = frame.copy()
    valid_keys = frame["customer_key"].map(
        lambda value: isinstance(value, str)
        and value.startswith("kkbox:")
        and bool(value.removeprefix("kkbox:").strip())
    )
    if not valid_keys.all() or not frame["feature_version"].eq(version).fillna(False).all():
        raise ValueError("Clé KKBox ou version de variables invalide.")
    if "availability_basis" in frame.columns:
        basis = frame["availability_basis"]
        if not (basis.isna() | basis.isin(AVAILABILITY_BASES)).all():
            raise ValueError(f"availability_basis doit être nulle ou valoir l'une de {AVAILABILITY_BASES}.")
        frame["availability_basis"] = basis.astype("object").where(basis.notna(), None)
    frame["prediction_at"] = check_time(frame, "prediction_at")
    if "observed_through" in frame.columns:
        frame.loc[frame["observed_through"].notna(), "observed_through"] = check_time(
            frame.loc[frame["observed_through"].notna()], "observed_through"
        )
    if "available_at" in frame.columns:
        frame.loc[frame["available_at"].notna(), "available_at"] = check_time(
            frame.loc[frame["available_at"].notna()], "available_at"
        )
    if frame.duplicated(KEYS).any():
        raise ValueError("Plusieurs lignes de variables pour une même demande.")
    for name in names:
        if not pd.api.types.is_numeric_dtype(frame[name]) or pd.api.types.is_bool_dtype(frame[name]):
            raise ValueError(f"Variable non numérique : {name}.")
        values = frame[name].astype("float64")
        if np.isinf(values).any() or (name not in SIGNED_FEATURES and values.lt(0).any()):
            raise ValueError(f"Valeur hors domaine : {name}.")
        frame[name] = values
    valid_batches = frame["batch_id"].map(lambda value: isinstance(value, str) and bool(value.strip()))
    if (frame[names].notna().any(axis=1) & ~valid_batches).any():
        raise ValueError("Les variables présentes doivent être rattachées à un lot.")
    if "observed_through" in frame.columns and "available_at" in frame.columns:
        present = frame.loc[frame[names].notna().any(axis=1)]
        if (present["observed_through"] > present["available_at"]).any():
            raise ValueError("observed_through doit précéder available_at.")
        if (present["available_at"] > present["prediction_at"]).any():
            raise ValueError("available_at doit précéder prediction_at.")
    return frame


def eligible(frame, version=FEATURE_VERSION):
    """Ligne éligible au score : au moins une variable exploitable."""
    return frame[FEATURE_CONTRACTS[version]].notna().any(axis=1)


def validate_labels(labels):
    if labels.empty or set(labels.columns) != {*KEYS, *LABEL_COLUMNS}:
        raise ValueError("Le fichier des labels doit respecter exactement le contrat KKBox.")
    labels = labels.copy()
    for name in ("prediction_at", "expires_at", "label_known_at"):
        labels[name] = check_time(labels, name)
    if labels.duplicated(KEYS).any():
        raise ValueError("Labels binaires et uniques requis.")
    if not labels["is_churn"].isin([0, 1]).all():
        raise ValueError("Labels binaires et uniques requis.")
    if (labels["expires_at"] < labels["prediction_at"]).any():
        raise ValueError("La prédiction doit précéder ou coïncider avec l’expiration.")
    mature = labels["expires_at"] + pd.Timedelta(days=HORIZON_DAYS)
    if (labels["label_known_at"] < mature).any():
        raise ValueError("Les labels doivent couvrir les 30 jours après expiration.")
    return labels


def validate_context(context):
    """Contexte de scoring : expiration par demande, contrôlée et complétée."""
    if context is None or set(context.columns) != CONTEXT_COLUMNS:
        raise ValueError("Le contexte de scoring doit contenir customer_key, prediction_at et expires_at.")
    context = context.copy()
    context["prediction_at"] = check_time(context, "prediction_at")
    context["expires_at"] = check_time(context, "expires_at")
    if context.duplicated(KEYS).any():
        raise ValueError("Contexte de scoring : une ligne par demande.")
    if (context["expires_at"] < context["prediction_at"]).any():
        raise ValueError("Contexte de scoring : expires_at doit suivre prediction_at.")
    return context


def scoring_eligibility(features, context, version=FEATURE_VERSION):
    """Motif d'inéligibilité par demande (``None`` = éligible).

    Une demande est éligible si le client a des variables exploitables **et** un
    abonnement en cours qui expire après (ou le jour de) la prédiction, dans l'horizon.
    """
    merged = features[[*KEYS]].merge(context, on=KEYS, how="left", indicator=True)
    merged.index = features.index
    reason = pd.Series(np.where(eligible(features, version), None, "no_features"),
                       index=features.index, dtype="object")
    no_context = merged["_merge"].ne("both") & reason.isna()
    reason = reason.mask(no_context, "no_expiration_context")
    expires = merged["expires_at"]
    prediction = features["prediction_at"]
    horizon_end = prediction + pd.Timedelta(days=HORIZON_DAYS)
    outside = (expires.notna() & ((expires < prediction) | (expires > horizon_end))) & reason.isna()
    reason = reason.mask(outside, "expiration_outside_horizon")
    return reason.where(reason.notna(), None)


def context_expiration(features, context):
    """Expiration du contexte jointe par ``(customer_key, prediction_at)``, alignée sur ``features``.

    Une demande absente du contexte reçoit ``NaT`` ; l'ordre et la taille du contexte
    n'ont aucune influence.
    """
    merged = features[[*KEYS]].merge(context[[*KEYS, "expires_at"]], on=KEYS, how="left",
                                     validate="many_to_one")
    merged.index = features.index
    return merged["expires_at"]


def effective_horizon_days(features, context):
    """Horizon effectif par demande : jours entre la prédiction et l'expiration."""
    expires = context_expiration(features, context)
    return (expires - features["prediction_at"]).dt.total_seconds() / 86400.0


def count_by(series):
    """Nombre de lignes par valeur, une valeur nulle comptée sous ``UNSPECIFIED``."""
    counts = series.astype("object").where(series.notna(), UNSPECIFIED).value_counts()
    return {str(key): int(value) for key, value in sorted(counts.items())}


def availability_basis_counts(parts):
    """Lignes retenues par ``availability_basis`` et par partition (``UNSPECIFIED`` si absente)."""
    report = {}
    for name, part in parts.items():
        if "availability_basis" in part.columns:
            report[name] = count_by(part["availability_basis"])
        else:
            report[name] = {UNSPECIFIED: int(len(part))} if len(part) else {}
    return report


def partition(features, labels, validation_start, test_start, evaluation_at):
    """Partitions chronologiques et rapport de cohortes, exclusions et couverture.

    Les données d'entraînement sont antérieures à la validation, elle-même antérieure
    au test final. Un label n'est utilisable pour une partition que s'il était connu
    avant la date de transition (``label_known_at`` strictement avant le début de la
    partition suivante ; le test accepte ``<= evaluation_at``). Les exclusions sont
    comptées et rapportées.
    """
    labels = validate_labels(labels)
    for boundary in (validation_start, test_start, evaluation_at):
        if boundary.tzinfo is None:
            raise ValueError("Les dates des partitions doivent avoir un fuseau.")
    validation_start = pd.Timestamp(validation_start).tz_convert("UTC")
    test_start = pd.Timestamp(test_start).tz_convert("UTC")
    evaluation_at = pd.Timestamp(evaluation_at).tz_convert("UTC")
    if not validation_start < test_start < evaluation_at:
        raise ValueError("Ordre attendu : validation, test, évaluation.")
    frame = labels.merge(validate_features(features), on=KEYS, how="left", validate="one_to_one",
                         indicator=True)
    if not frame["_merge"].eq("both").all():
        raise ValueError("Une demande de variables est requise pour chaque label.")
    frame = frame.drop(columns="_merge").sort_values(KEYS).reset_index(drop=True)
    dates = frame["prediction_at"]
    if dates.ge(evaluation_at).any():
        raise ValueError("Une date de prédiction atteint ou dépasse la date d’évaluation.")
    ranges = (
        ("train", dates < validation_start, validation_start, "lt"),
        ("validation", dates.ge(validation_start) & dates.lt(test_start), test_start, "lt"),
        ("test", dates.ge(test_start) & dates.lt(evaluation_at), evaluation_at, "le"),
    )
    parts, exclusions, cohorts = {}, {}, {}
    for name, mask, deadline, operator in ranges:
        cohort = frame.loc[mask]
        known = cohort["label_known_at"].lt(deadline) if operator == "lt" else cohort["label_known_at"].le(deadline)
        with_features = eligible(cohort)
        missing = cohort.loc[~with_features]
        reasons = missing["unavailable_reason"] if "unavailable_reason" in missing.columns else pd.Series(
            None, index=missing.index, dtype="object")
        exclusions[name] = {
            "missing_features": int((~with_features).sum()),
            "missing_features_by_reason": count_by(reasons),
            "unavailable_label_with_features": int((with_features & ~known).sum()),
        }
        part = cohort.loc[known & with_features]
        if part["is_churn"].nunique() != 2:
            raise ValueError(f"La partition {name} doit contenir les deux classes après les exclusions.")
        parts[name] = part
        cohorts[name] = {
            "rows": int(len(part)),
            "cohort_size": int(len(cohort)),
            "excluded": int(exclusions[name]["missing_features"]
                             + exclusions[name]["unavailable_label_with_features"]),
            "churn_count": int(part["is_churn"].sum()),
            "churn_prevalence": float(part["is_churn"].astype("float64").mean()),
            "prediction_at_min": part["prediction_at"].min().isoformat(),
            "prediction_at_max": part["prediction_at"].max().isoformat(),
            "label_known_at_max": part["label_known_at"].max().isoformat(),
            "expires_at_min": part["expires_at"].min().isoformat(),
            "expires_at_max": part["expires_at"].max().isoformat(),
        }
    return parts, exclusions, cohorts


def scoring_coverage(features, context, scored, version=FEATURE_VERSION):
    """Couverture de scoring : demandes, éligibles, scorées, inéligibles par motif."""
    reasons = scored["eligibility_reason"] if "eligibility_reason" in scored else None
    report = {
        "requests": int(len(features)),
        "eligible_requests": int(eligible(features, version).sum()),
        "scored_requests": int(scored["probability"].notna().sum()) if "probability" in scored else 0,
    }
    if "probability" in scored:
        report["scoring_coverage"] = float(report["scored_requests"] / report["requests"]) if report["requests"] else 0.0
    if reasons is not None:
        counts = reasons.fillna("eligible").value_counts().to_dict()
        report["by_reason"] = {str(key): int(value) for key, value in counts.items()}
    return report
