"""Scoring traçable du churn KKBox : probabilité, classe selon seuil, SHAP local.

Chaque demande ``(customer_key, prediction_at)`` reçoit une ligne. Le score n'est
calculé que pour une demande **éligible** :

- variables exploitables (au moins une des quatre variables non manquante) ;
- contexte d'expiration fourni : ``expires_at`` après (ou le jour de) ``prediction_at``
  et dans l'horizon de prédiction (``HORIZON_DAYS``).

Sinon ``probability``, ``risk_class`` et les contributions SHAP restent **nulles** et
``eligibility_reason`` porte le motif (``no_features``, ``no_expiration_context``,
``expiration_outside_horizon``). Jamais un zéro artificiel.

Le scoring courant n'accepte pas de variables extraites en rejeu historique
(``availability_basis = replay``) : le contrat T10 le réserve au mode ``publication``.

Chaque ligne exposée porte : la date de prédiction, la date d'expiration, l'horizon
effectif (jours), les instants des variables (``observed_through``, ``available_at``),
le lot Gold (``batch_id``), les métadonnées T10 présentes (``availability_basis``,
``unavailable_reason``, ``published_at``, ``observation_end``), la version du modèle, la version des variables, l'origine
des données et la configuration de décision (seuil, version et empreinte).
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from xgboost import Booster, DMatrix

from .dataset import (
    FEATURES, FEATURE_VERSION, HORIZON_DAYS, KEYS, context_expiration, effective_horizon_days,
    scoring_coverage, scoring_eligibility, validate_context, validate_features,
)
from .train import file_digest, output_outside_repo

CONTRIBUTION_COLUMNS = [f"shap_{name}" for name in FEATURES] + ["shap_base_log_odds"]
#: Métadonnées de l'extraction T10 recopiées telles quelles quand elles existent.
TRACED_COLUMNS = ("observed_through", "available_at", "availability_basis", "unavailable_reason",
                  "published_at", "observation_end")


def score(features, model, metadata, context=None):
    """Calcule les scores et contributions ; ``context`` (expiration) est requis pour scorer."""
    if metadata.get("feature_version") != FEATURE_VERSION or metadata.get("features") != FEATURES:
        raise ValueError("Le modèle doit utiliser le même contrat de variables.")
    threshold = metadata["threshold"]
    if not 0 <= threshold <= 1 or metadata.get("horizon_days_after_expiration") != HORIZON_DAYS:
        raise ValueError("Seuil ou horizon du modèle invalide.")
    features = validate_features(features)
    if "availability_basis" in features.columns and features["availability_basis"].eq("replay").any():
        raise ValueError("Le scoring courant exige le mode publication : variables en rejeu (replay) refusées.")
    if context is None:
        raise ValueError("Le scoring exige le contexte d'expiration (customer_key, prediction_at, expires_at).")
    context = validate_context(context)

    reason = scoring_eligibility(features, context)
    horizon = effective_horizon_days(features, context)
    scored = features[[*KEYS, "batch_id", "feature_version"]].copy()
    for name in TRACED_COLUMNS:
        if name in features.columns:
            scored[name] = features[name]
    scored["model_version"] = metadata["model_version"]
    scored["data_origin"] = metadata.get("data_origin")
    scored["horizon_days_after_expiration"] = HORIZON_DAYS
    scored["threshold"] = threshold
    decision = metadata.get("decision_config") or {}
    scored["decision_version"] = decision.get("decision_version")
    scored["decision_fingerprint"] = decision.get("fingerprint")
    scored["expires_at"] = context_expiration(features, context)
    scored["effective_horizon_days"] = horizon
    scored["eligibility_reason"] = reason
    scored["probability"] = float("nan")
    scored["risk_class"] = pd.Series(pd.NA, index=scored.index, dtype="Int8")
    scored[CONTRIBUTION_COLUMNS] = float("nan")

    of_interest = reason.isna()
    if of_interest.any():
        matrix = DMatrix(features.loc[of_interest, FEATURES], feature_names=FEATURES)
        probabilities = model.predict(matrix)
        scored.loc[of_interest, "probability"] = probabilities
        scored.loc[of_interest, "risk_class"] = (probabilities >= threshold).astype("int8")
        scored.loc[of_interest, CONTRIBUTION_COLUMNS] = model.predict(matrix, pred_contribs=True)
        # Vérifie que les contributions locales reconstituent la marge du modèle.
        contributions = scored.loc[of_interest, CONTRIBUTION_COLUMNS].to_numpy(dtype="float64")
        margins = model.predict(matrix, output_margin=True)
        rebuilt = contributions[:, :-1].sum(axis=1) + contributions[:, -1]
        if not np.allclose(rebuilt, margins, atol=1e-4):
            raise ValueError("Les contributions SHAP ne reconstituent pas la marge du modèle.")
    return scored


def scoring_report(features, scored):
    return scoring_coverage(features, None, scored)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", type=Path, required=True)
    parser.add_argument("--context", type=Path, required=True,
                        help="Contexte d'expiration : customer_key, prediction_at, expires_at (Parquet).")
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    output = output_outside_repo(args.output)
    if output.exists():
        parser.error("Choisir un nouveau fichier de scores.")
    model_path = args.model_dir / "model.ubj"
    metadata = json.loads((args.model_dir / "model_metadata.json").read_text(encoding="utf-8"))
    if file_digest(model_path) != metadata["model_sha256"]:
        parser.error("Le modèle ne correspond pas à l’empreinte du manifeste.")
    model = Booster()
    model.load_model(model_path)
    features = pd.read_parquet(args.features)
    scored = score(features, model, metadata, pd.read_parquet(args.context))
    scored.to_parquet(output, index=False)
    if args.report:
        report = scoring_coverage(validate_features(features), None, scored)
        args.report.resolve().write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
