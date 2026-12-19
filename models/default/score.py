"""Scoring traçable T14 (AmEx défaut) : probabilité, classe selon seuil, SHAP local.

Chaque client reçoit une ligne. Une ligne sans aucune variable exploitable reste dans
la sortie avec ``eligibility_reason = no_features`` et des champs nuls (jamais un zéro
artificiel). Le score n'utilise jamais ``target``, ``partition`` ni aucune autre
colonne absente du contrat des 188 variables + ``n_statements``.
"""

import argparse
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from xgboost import Booster, DMatrix

from .contract import (
    CATEGORICAL_FEATURES, DECISION_VERSION, FEATURES, FEATURE_VERSION, LABEL_VERSION,
    MODEL_FEATURES, NUMERIC_FEATURES, SOURCE, TARGET_HORIZON_DAYS,
)
from .dataset import file_digest, output_outside_repo
from .train import CANDIDATE_NAME, prepare_model_features

CATEGORICAL_SET = set(CATEGORICAL_FEATURES)


def validate_scoring_frame(frame):
    """Contrôle les colonnes minimales de scoring ; les colonnes extra sont ignorées."""
    required = {"customer_key", "prediction_at", *MODEL_FEATURES}
    missing = required - set(frame.columns)
    if missing:
        raise ValueError(f"Colonnes manquantes pour le scoring T14 : {sorted(missing)}.")
    if frame.empty:
        raise ValueError("Le fichier à scorer est vide.")
    frame = frame.copy()
    if frame["customer_key"].isna().any() or frame["customer_key"].astype(str).duplicated().any():
        raise ValueError("customer_key doit être unique et non nul.")
    if not frame["customer_key"].astype(str).str.match(r"^amex:\S.*$").all():
        raise ValueError("customer_key doit suivre amex:<customer_ID>.")
    dates = pd.to_datetime(frame["prediction_at"], errors="coerce")
    if dates.isna().any():
        raise ValueError("prediction_at ne peut pas être nulle ou invalide.")
    frame["prediction_at"] = dates.astype("datetime64[ns]")
    frame["customer_key"] = frame["customer_key"].astype(str)
    if not pd.api.types.is_numeric_dtype(frame["n_statements"]):
        raise ValueError("n_statements doit être numérique.")
    for name in FEATURES:
        if name in CATEGORICAL_SET:
            if pd.api.types.is_numeric_dtype(frame[name]) or pd.api.types.is_bool_dtype(frame[name]):
                raise ValueError(f"Variable catégorielle attendue : {name}.")
        elif not pd.api.types.is_numeric_dtype(frame[name]) or pd.api.types.is_bool_dtype(frame[name]):
            raise ValueError(f"Variable numérique attendue : {name}.")
    return frame


def validate_metadata(metadata):
    required = {
        "source", "data_origin", "feature_version", "label_version", "threshold",
        "model_version", "decision_config", "model_sha256", "preprocessor_sha256",
        "transformed_feature_count",
    }
    missing = required - set(metadata)
    if missing:
        raise ValueError(f"Métadonnées T14 incomplètes : {sorted(missing)}.")
    if metadata["source"] != SOURCE or metadata["feature_version"] != FEATURE_VERSION:
        raise ValueError("Le modèle ne correspond pas au contrat T14 AmEx v1.")
    if metadata["label_version"] != LABEL_VERSION:
        raise ValueError("Version de label incompatible avec le modèle T14.")
    threshold = metadata["threshold"]
    if not isinstance(threshold, (int, float)) or not 0 <= threshold <= 1:
        raise ValueError("Seuil de décision invalide.")
    decision = metadata["decision_config"]
    if decision.get("decision_version") != DECISION_VERSION or decision.get("threshold") != threshold:
        raise ValueError("Configuration de décision incompatible avec le modèle.")
    return metadata


def load_model(model_dir):
    """Charge le Booster, le préprocesseur et vérifie leurs empreintes."""
    model_dir = Path(model_dir)
    metadata = validate_metadata(
        json.loads((model_dir / "model_metadata.json").read_text(encoding="utf-8"))
    )
    model_path = model_dir / "model.ubj"
    preprocessor_path = model_dir / "xgboost_preprocessor.joblib"
    if file_digest(model_path) != metadata["model_sha256"]:
        raise ValueError("Le modèle ne correspond pas à l'empreinte du manifeste.")
    if file_digest(preprocessor_path) != metadata["preprocessor_sha256"]:
        raise ValueError("Le préprocesseur ne correspond pas à l'empreinte du manifeste.")
    booster = Booster()
    booster.load_model(str(model_path))
    preprocessor = joblib.load(preprocessor_path)
    feature_names = [str(name) for name in preprocessor.get_feature_names_out()]
    if len(feature_names) != metadata["transformed_feature_count"]:
        raise ValueError("Nombre de variables transformées incohérent avec les métadonnées.")
    if len(feature_names) != len(set(feature_names)):
        raise ValueError("Noms de variables transformées non uniques.")
    return booster, preprocessor, feature_names, metadata


def score_frame(frame, booster, preprocessor, metadata):
    """Score un DataFrame de clients et retourne les lignes tracées avec SHAP local."""
    metadata = validate_metadata(metadata)
    if metadata.get("horizon_days") not in (None, TARGET_HORIZON_DAYS):
        raise ValueError("Horizon du modèle incompatible avec le contrat T14.")
    frame = validate_scoring_frame(frame)
    feature_names = [str(name) for name in preprocessor.get_feature_names_out()]
    if len(feature_names) != metadata["transformed_feature_count"]:
        raise ValueError("Nombre de variables transformées incohérent avec les métadonnées.")
    if len(feature_names) != len(set(feature_names)):
        raise ValueError("Noms de variables transformées non uniques.")

    matrix = frame[list(MODEL_FEATURES)]
    eligible_mask = matrix.notna().any(axis=1)
    scored = pd.DataFrame({
        "customer_key": frame["customer_key"],
        "prediction_at": frame["prediction_at"],
        "model_version": metadata["model_version"],
        "data_origin": metadata["data_origin"],
        "feature_version": metadata["feature_version"],
        "threshold": metadata["threshold"],
        "decision_version": metadata["decision_config"]["decision_version"],
        "decision_fingerprint": metadata["decision_config"]["fingerprint"],
        "eligibility_reason": pd.Series(pd.NA, index=frame.index, dtype="object"),
        "probability": np.full(len(frame), np.nan, dtype="float64"),
        "risk_class": pd.Series(pd.NA, index=frame.index, dtype="Int8"),
    })
    contributions = pd.DataFrame(
        np.nan, index=frame.index, columns=[f"shap_{name}" for name in feature_names] + ["shap_base_log_odds"],
    )
    scored = pd.concat([scored, contributions], axis=1)
    eligible = eligible_mask.to_numpy()
    if not eligible.any():
        scored.loc[~eligible_mask, "eligibility_reason"] = "no_features"
        return scored

    prepared = prepare_model_features(matrix.loc[eligible_mask])
    transformed = np.asarray(preprocessor.transform(prepared), dtype=np.float32)
    dmatrix = DMatrix(transformed, feature_names=feature_names)
    probabilities = np.asarray(booster.predict(dmatrix), dtype="float64")
    shap_values = np.asarray(booster.predict(dmatrix, pred_contribs=True), dtype="float64")
    margins = np.asarray(booster.predict(dmatrix, output_margin=True), dtype="float64")
    rebuilt = shap_values[:, :-1].sum(axis=1) + shap_values[:, -1]
    if not np.allclose(rebuilt, margins, atol=1e-4):
        raise ValueError("Les contributions SHAP ne reconstituent pas la marge du modèle.")

    scored.loc[eligible_mask, "probability"] = probabilities
    scored.loc[eligible_mask, "risk_class"] = (probabilities >= metadata["threshold"]).astype("int8")
    contribution_columns = [f"shap_{name}" for name in feature_names] + ["shap_base_log_odds"]
    scored.loc[eligible_mask, contribution_columns] = shap_values
    scored.loc[~eligible_mask, "eligibility_reason"] = "no_features"
    return scored


def scoring_report(scored, threshold):
    """Agrégats de scoring, sans identifiant client."""
    eligible = scored["probability"].notna()
    shap_columns = [column for column in scored.columns
                    if column.startswith("shap_") and column != "shap_base_log_odds"]
    top_shap = []
    if eligible.any() and shap_columns:
        mean_abs = scored.loc[eligible, shap_columns].abs().mean(axis=0)
        mean_signed = scored.loc[eligible, shap_columns].mean(axis=0)
        ranked = sorted(mean_abs.items(), key=lambda item: (-item[1], item[0]))[:15]
        top_shap = [
            {
                "feature": name.removeprefix("shap_"),
                "mean_abs_log_odds": float(value),
                "mean_signed_log_odds": float(mean_signed[name]),
            }
            for name, value in ranked
        ]
    risk_counts = scored["risk_class"].dropna().astype("int64").value_counts().to_dict()
    return {
        "rows": int(len(scored)),
        "eligible": int(eligible.sum()),
        "ineligible": int((~eligible).sum()),
        "ineligible_reasons": {
            "no_features": int(scored["eligibility_reason"].eq("no_features").sum()),
        },
        "threshold": float(threshold),
        "probability_mean": float(scored.loc[eligible, "probability"].mean()) if eligible.any() else None,
        "probability_min": float(scored.loc[eligible, "probability"].min()) if eligible.any() else None,
        "probability_max": float(scored.loc[eligible, "probability"].max()) if eligible.any() else None,
        "predicted_positive": int(scored.loc[eligible, "probability"].ge(threshold).sum()),
        "risk_class_counts": {str(key): int(value) for key, value in sorted(risk_counts.items())},
        "top_shap": top_shap,
        "note": "Scores et SHAP locaux par client : sortie Parquet hors dépôt ; ce rapport est agrégé.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True,
                        help="Jeu client T14 ou fichier de demande avec customer_key, prediction_at et variables.")
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="Parquet de scores, hors dépôt.")
    parser.add_argument("--report", type=Path, help="Rapport JSON agrégé, hors dépôt.")
    parser.add_argument("--partition", choices=("train", "validation", "test"),
                        help="Filtrer une partition du jeu client avant scoring.")
    args = parser.parse_args()

    output = output_outside_repo(args.output)
    if output.exists():
        parser.error("Choisir un nouveau fichier de sortie (il existe déjà).")
    booster, preprocessor, _names, metadata = load_model(args.model_dir)
    frame = pd.read_parquet(args.dataset)
    if args.partition:
        if "partition" not in frame.columns:
            parser.error("--partition exige une colonne partition dans le fichier d'entrée.")
        frame = frame.loc[frame["partition"].eq(args.partition)].reset_index(drop=True)
        if frame.empty:
            parser.error("La partition demandée est vide.")
    scored = score_frame(frame, booster, preprocessor, metadata)
    output.parent.mkdir(parents=True, exist_ok=True)
    scored.to_parquet(output, index=False, compression="zstd")
    report = scoring_report(scored, metadata["threshold"])
    if args.report:
        report_path = output_outside_repo(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(json.dumps({
        "output": str(output),
        "output_sha256": file_digest(output),
        **{key: report[key] for key in ("rows", "eligible", "ineligible", "threshold")},
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
