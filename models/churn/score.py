"""Produce traceable churn risk scores and local TreeSHAP contributions."""

import argparse
import json
from pathlib import Path

import pandas as pd
from xgboost import Booster, DMatrix

from .dataset import FEATURES, FEATURE_VERSION, HORIZON_DAYS, KEYS, eligible, validate_features
from .train import file_digest, output_outside_repo


def score(features, model, metadata):
    if metadata.get("feature_version") != FEATURE_VERSION or metadata.get("features") != FEATURES:
        raise ValueError("Le modèle doit utiliser le même contrat de variables.")
    threshold = metadata["threshold"]
    if not 0 <= threshold <= 1 or metadata.get("horizon_days_after_expiration") != HORIZON_DAYS:
        raise ValueError("Seuil ou horizon du modèle invalide.")
    features = validate_features(features)
    scored = features[[*KEYS, "batch_id", "feature_version"]].copy()
    scored["model_version"] = metadata["model_version"]
    scored["horizon_days_after_expiration"] = HORIZON_DAYS
    scored["threshold"] = threshold
    of_interest = eligible(features)
    scored["probability"] = float("nan")
    scored["risk_class"] = pd.Series(pd.NA, index=scored.index, dtype="Int8")
    contribution_names = [f"shap_{name}" for name in FEATURES] + ["shap_base_log_odds"]
    scored[contribution_names] = float("nan")
    if of_interest.any():
        matrix = DMatrix(features.loc[of_interest, FEATURES], feature_names=FEATURES)
        probabilities = model.predict(matrix)
        scored.loc[of_interest, "probability"] = probabilities
        scored.loc[of_interest, "risk_class"] = (probabilities >= threshold).astype("int8")
        scored.loc[of_interest, contribution_names] = model.predict(matrix, pred_contribs=True)
    return scored


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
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
    score(pd.read_parquet(args.features), model, metadata).to_parquet(output, index=False)


if __name__ == "__main__":
    main()
