"""Scorer le churn Telco : probabilité, classe selon le seuil figé et SHAP par variable.

``prediction_at`` est la date du calcul, donnée par l'appelant : Telco ne porte aucune date.
La CLV et le croisement risque / valeur reprennent la même date.

Un score non calculable reste nul, avec un motif dans ``eligibility_reason`` :

| Motif | Condition |
| --- | --- |
| ``already_churned`` | ``Churn = 1`` : le client est déjà parti |
| ``no_features`` | aucune variable renseignée |
"""

import argparse
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from xgboost import Booster, DMatrix

from models.survival.dataset import EVENT_COLUMN, customer_keys, read_telco

from .telco_train import (
    FEATURE_VERSION, FEATURES, HORIZON, MODEL_FILE, PREPROCESSOR_FILE, model_matrix, shap_by_variable,
)
from .train import file_digest, output_outside_repo

CONTRIBUTION_COLUMNS = [*(f"shap_{name}" for name in FEATURES), "shap_base_log_odds"]


def load_model(model_dir: Path):
    """Charge préprocesseur et modèle après vérification du contrat et des deux empreintes."""
    folder = Path(model_dir)
    metadata = json.loads((folder / "model_metadata.json").read_text(encoding="utf-8"))
    if metadata.get("feature_version") != FEATURE_VERSION or metadata.get("features") != FEATURES:
        raise ValueError(f"Le modèle doit utiliser le même contrat de variables ({FEATURE_VERSION}).")
    for name, key in ((MODEL_FILE, "model_sha256"), (PREPROCESSOR_FILE, "preprocessor_sha256")):
        if file_digest(folder / name) != metadata.get(key):
            raise ValueError(f"{name} ne correspond pas à l'empreinte du manifeste.")
    model = Booster()
    model.load_model(folder / MODEL_FILE)
    return joblib.load(folder / PREPROCESSOR_FILE), model, metadata


def score(telco: pd.DataFrame, preprocessor, model, metadata: dict, prediction_at: pd.Timestamp) -> pd.DataFrame:
    """Une ligne par client de l'entrée."""
    missing = [name for name in FEATURES if name not in telco.columns]
    if missing:
        raise ValueError(f"telco_clean : variables manquantes {missing}.")
    frame = telco.reset_index(drop=True)
    reference = pd.Timestamp(prediction_at)
    reference = reference.tz_localize("UTC") if reference.tzinfo is None else reference.tz_convert("UTC")
    reason = pd.Series(pd.NA, index=frame.index, dtype="string")
    reason[frame[FEATURES].isna().all(axis=1)] = "no_features"
    if EVENT_COLUMN in frame.columns:
        reason[pd.to_numeric(frame[EVENT_COLUMN], errors="coerce").eq(1)] = "already_churned"

    decision = metadata["decision_config"]
    scored = pd.DataFrame({"customer_key": customer_keys(frame).to_numpy()})
    scored["prediction_at"] = reference
    scored["probability"] = np.nan
    scored["risk_class"] = pd.Series(pd.NA, index=scored.index, dtype="Int8")
    scored["threshold"] = metadata["threshold"]
    scored["decision_version"] = decision["decision_version"]
    scored["decision_fingerprint"] = decision["fingerprint"]
    scored["eligibility_reason"] = reason
    scored["horizon"] = HORIZON
    scored["feature_version"] = FEATURE_VERSION
    scored["model_version"] = metadata["model_version"]
    scored["model_sha256"] = metadata["model_sha256"]
    scored["data_origin"] = metadata["data_origin"]
    contributions = pd.DataFrame(np.nan, index=scored.index, columns=CONTRIBUTION_COLUMNS)

    eligible = reason.isna()
    if eligible.any():
        matrix = preprocessor.transform(model_matrix(frame.loc[eligible]))
        probabilities = model.predict(DMatrix(matrix, feature_names=list(matrix.columns)))
        values, base, gap = shap_by_variable(model, matrix)
        if gap > 1e-4:
            raise ValueError("Les contributions SHAP ne reconstituent pas la marge du modèle.")
        scored.loc[eligible, "probability"] = probabilities.astype("float64")
        scored.loc[eligible, "risk_class"] = (probabilities >= metadata["threshold"]).astype("int8")
        contributions.loc[eligible] = np.column_stack([values.to_numpy(), base])
    return pd.concat([scored, contributions], axis=1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--telco", type=Path, required=True, help="Clients à scorer (colonnes telco_clean).")
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--as-of", type=pd.Timestamp, required=True, help="Date du calcul (ISO 8601).")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        output = output_outside_repo(args.output)
        if output.exists():
            raise ValueError("Choisir un nouveau fichier de scores.")
        score(read_telco(args.telco), *load_model(args.model_dir), args.as_of).to_parquet(output, index=False)
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
