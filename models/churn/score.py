"""Scoring traçable du churn KKBox : probabilité, classe selon seuil, SHAP local.

Chaque demande ``(customer_key, prediction_at)`` reçoit une ligne. Le score n'est
calculé que pour une demande **éligible** :

- variables exploitables (au moins une variable du contrat non manquante) ;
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

La version des variables (``kkbox_behavior_v1`` ou ``kkbox_behavior_v2``) et l'algorithme viennent du manifeste
du modèle ; un manifeste v1 garde son comportement d'origine.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd
from xgboost import Booster, DMatrix

from .dataset import (
    FEATURES, FEATURE_CONTRACTS, FEATURE_VERSION, HORIZON_DAYS, KEYS, context_expiration, effective_horizon_days,
    scoring_coverage, scoring_eligibility, validate_context, validate_features,
)
from .train import file_digest, output_outside_repo

CONTRIBUTION_COLUMNS = [f"shap_{name}" for name in FEATURES] + ["shap_base_log_odds"]
#: Métadonnées de l'extraction T10 recopiées telles quelles quand elles existent.
TRACED_COLUMNS = ("observed_through", "available_at", "availability_basis", "unavailable_reason",
                  "published_at", "observation_end")


def explain(model, frame, names, algorithm="xgboost"):
    """Probabilités, contributions (base en dernier) et marges d'un modèle XGBoost ou LightGBM."""
    if algorithm == "lightgbm":
        values = frame[names].to_numpy(dtype="float32")
        return model.predict(values), model.predict(values, pred_contrib=True), model.predict(values, raw_score=True)
    matrix = DMatrix(frame[names], feature_names=names)
    return model.predict(matrix), model.predict(matrix, pred_contribs=True), model.predict(matrix, output_margin=True)


def load_model(model_dir, metadata):
    """Modèle du dossier, après contrôle de son empreinte."""
    lightgbm = metadata.get("algorithm") == "lightgbm"
    path = Path(model_dir) / ("model.txt" if lightgbm else "model.ubj")
    if file_digest(path) != metadata["model_sha256"]:
        raise ValueError("Le modèle ne correspond pas à l’empreinte du manifeste.")
    if lightgbm:
        import lightgbm as lgb

        return lgb.Booster(model_file=str(path))
    model = Booster()
    model.load_model(path)
    return model


def score(features, model, metadata, context=None):
    """Calcule les scores et contributions ; ``context`` (expiration) est requis pour scorer."""
    version, names = metadata.get("feature_version"), metadata.get("features")
    known = FEATURE_CONTRACTS.get(version)
    if known is None or not names or (names != known if version == FEATURE_VERSION else not set(names) <= set(known)):
        raise ValueError("Le modèle doit utiliser le même contrat de variables.")
    threshold = metadata["threshold"]
    if not 0 <= threshold <= 1 or metadata.get("horizon_days_after_expiration") != HORIZON_DAYS:
        raise ValueError("Seuil ou horizon du modèle invalide.")
    features = validate_features(features, version)
    if "availability_basis" in features.columns and features["availability_basis"].eq("replay").any():
        raise ValueError("Le scoring courant exige le mode publication : variables en rejeu (replay) refusées.")
    if context is None:
        raise ValueError("Le scoring exige le contexte d'expiration (customer_key, prediction_at, expires_at).")
    context = validate_context(context)

    reason = scoring_eligibility(features, context, version)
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
    columns = [f"shap_{name}" for name in names] + ["shap_base_log_odds"]
    scored = pd.concat([scored, pd.DataFrame(np.nan, index=scored.index, columns=columns, dtype="float32")], axis=1)

    of_interest = reason.isna()
    if of_interest.any():
        probabilities, contributions, margins = explain(model, features.loc[of_interest], names, metadata.get("algorithm", "xgboost"))
        scored.loc[of_interest, "probability"] = probabilities
        scored.loc[of_interest, "risk_class"] = (probabilities >= threshold).astype("int8")
        scored.loc[of_interest, columns] = contributions.astype("float32")
        # Vérifie que les contributions locales reconstituent la marge du modèle.
        if not np.allclose(contributions.sum(axis=1, dtype="float64"), margins, atol=1e-4):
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
    metadata = json.loads((args.model_dir / "model_metadata.json").read_text(encoding="utf-8"))
    try:
        model = load_model(args.model_dir, metadata)
    except ValueError as error:
        parser.error(str(error))
    features = pd.read_parquet(args.features)
    scored = score(features, model, metadata, pd.read_parquet(args.context))
    scored.to_parquet(output, index=False)
    if args.report:
        report = scoring_coverage(features, None, scored, metadata["feature_version"])
        args.report.resolve().write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
