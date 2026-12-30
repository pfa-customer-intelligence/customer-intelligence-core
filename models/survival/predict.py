"""Probabilités de survie conditionnelles Telco à 3, 6 et 12 mois.

Pour chaque client d'ancienneté actuelle T (mois) et chaque horizon h :

    P(encore client à T + h | client à T) = S(T + h | x) / S(T | x)

avec le modèle de Cox retenu (``survival_v2``). La sortie ne donne **jamais** de date de départ ni de durée
« restante » ponctuelle : seulement des probabilités à horizons explicites.

Une probabilité reste **nulle** (jamais un zéro artificiel) avec un motif dans
``unavailable_reason`` :

| Motif | Condition |
| --- | --- |
| ``invalid_tenure`` | ancienneté manquante ou négative |
| ``no_features`` | aucune variable de ``survival_features_v2`` renseignée |
| ``already_churned`` | ``Churn = 1`` dans l'entrée : le client est déjà parti |
| ``horizon_beyond_follow_up`` | T + h dépasse l'ancienneté maximale vue à l'apprentissage ; seuls ces horizons restent nuls |

L'empreinte SHA-256 du modèle est vérifiée **avant** chargement (le fichier est un pickle).
"""

import argparse
import json
import pickle
from pathlib import Path

import numpy as np
import pandas as pd

from .dataset import (
    DURATION_COLUMN, DURATION_UNIT, EVENT_COLUMN, FEATURE_VERSION, FEATURES, HORIZONS_MONTHS, customer_keys,
    read_telco, transform, validate_feature_columns,
)
from .train import MODEL_FILE, SURVIVAL_VERSION, SurvivalModel, file_digest, output_outside_repo, relative_risk

SURVIVAL_COLUMNS = [f"survival_{h}m" for h in HORIZONS_MONTHS]
OUTPUT_COLUMNS = ["customer_key", "tenure_months", *SURVIVAL_COLUMNS, "horizon_unit", "model_version",
                  "data_origin", "model_sha256", "unavailable_reason"]


def load_model(model_dir: Path) -> tuple[SurvivalModel, dict]:
    """Charge le modèle après vérification de son empreinte et du contrat de variables."""
    metadata = json.loads((Path(model_dir) / "model_metadata.json").read_text(encoding="utf-8"))
    if metadata.get("survival_version") != SURVIVAL_VERSION:
        raise ValueError("Modèle refusé : survival_v2 (entrée retardée) attendu.")
    if metadata.get("feature_version") != FEATURE_VERSION or metadata.get("features") != FEATURES:
        raise ValueError("Le modèle doit utiliser le même contrat de variables (survival_features_v2).")
    if list(metadata.get("horizons_months", [])) != list(HORIZONS_MONTHS):
        raise ValueError("Horizons du modèle différents de 3, 6 et 12 mois.")
    path = Path(model_dir) / MODEL_FILE
    if file_digest(path) != metadata.get("model_sha256"):
        raise ValueError("Le modèle ne correspond pas à l'empreinte du manifeste.")
    with path.open("rb") as handle:
        model = pickle.load(handle)  # empreinte vérifiée juste avant
    if not isinstance(model, SurvivalModel):
        raise ValueError("Artefact de modèle inattendu.")
    return model, metadata


def conditional_survival(model: SurvivalModel, frame: pd.DataFrame, tenure: np.ndarray, horizons) -> np.ndarray:
    """Matrice lignes × horizons de S(T + h) / S(T) = exp(-(H0(T + h) - H0(T)) × risque relatif).

    ``frame`` : lignes à évaluer (variables ``survival_features_v2``) ; ``tenure`` : ancienneté T
    de chaque ligne, en mois ; ``horizons`` : h en mois. Aucun masque n'est appliqué : l'appelant
    écarte les horizons au-delà du suivi de l'apprentissage.
    """
    hazard = relative_risk(model.cox, transform(model.preprocessor, frame))
    start = np.asarray(tenure, dtype="float64")
    end = start[:, None] + np.asarray(horizons, dtype="float64")[None, :]
    return np.exp(-(model.baseline.at(end) - model.baseline.at(start)[:, None]) * hazard[:, None])


def predict(telco: pd.DataFrame, model: SurvivalModel, metadata: dict) -> pd.DataFrame:
    """Une ligne par client : probabilités conditionnelles, traçabilité et motif."""
    validate_feature_columns(telco)
    if DURATION_COLUMN not in telco.columns:
        raise ValueError(f"Entrée : colonne {DURATION_COLUMN!r} manquante.")
    frame = telco.reset_index(drop=True)
    tenure = pd.to_numeric(frame[DURATION_COLUMN], errors="coerce").astype("float64")
    reason = pd.Series(pd.NA, index=frame.index, dtype="string")
    reason[tenure.isna() | (tenure < 0)] = "invalid_tenure"
    reason[reason.isna() & frame[FEATURES].isna().all(axis=1)] = "no_features"
    if EVENT_COLUMN in frame.columns:
        churned = pd.to_numeric(frame[EVENT_COLUMN], errors="coerce").eq(1)
        reason[reason.isna() & churned] = "already_churned"

    output = pd.DataFrame({"customer_key": customer_keys(frame).to_numpy(), "tenure_months": tenure})
    for name in SURVIVAL_COLUMNS:
        output[name] = np.nan
    scored = reason.isna()
    if scored.any():
        start = tenure[scored].to_numpy()
        conditional = conditional_survival(model, frame.loc[scored], start, HORIZONS_MONTHS)
        beyond = np.zeros(int(scored.sum()), dtype=bool)
        for column, (horizon, name) in enumerate(zip(HORIZONS_MONTHS, SURVIVAL_COLUMNS, strict=True)):
            outside = start + horizon > model.max_training_duration
            beyond |= outside
            output.loc[scored, name] = np.where(outside, np.nan, conditional[:, column])
        partial = scored.copy()
        partial[scored] = beyond
        reason[partial] = "horizon_beyond_follow_up"
    output["horizon_unit"] = DURATION_UNIT
    output["model_version"] = metadata["model_version"]
    output["data_origin"] = metadata["data_origin"]
    output["model_sha256"] = metadata["model_sha256"]
    output["unavailable_reason"] = reason
    return output[OUTPUT_COLUMNS]


def run_prediction(telco_path: Path, model_dir: Path, output_path: Path) -> pd.DataFrame:
    output = output_outside_repo(output_path)
    if output.exists():
        raise ValueError("Choisir un nouveau fichier de prédictions.")
    model, metadata = load_model(model_dir)
    predictions = predict(read_telco(telco_path), model, metadata)
    predictions.to_parquet(output, index=False)
    return predictions


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--telco", type=Path, required=True, help="Clients à prédire (colonnes telco_clean).")
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        run_prediction(args.telco, args.model_dir, args.output)
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
