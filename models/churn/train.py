"""Train a reference and an XGBoost candidate, then evaluate once on the final fold."""

import argparse
import hashlib
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd
from sklearn.calibration import calibration_curve
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    auc, average_precision_score, brier_score_loss, confusion_matrix, f1_score,
    precision_recall_curve, precision_score, recall_score,
)
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from xgboost import DMatrix, XGBClassifier

from .dataset import FEATURES, FEATURE_VERSION, HORIZON_DAYS, partition

SEED = 42
MODEL_PARAMS = {
    "n_estimators": 80, "max_depth": 3, "learning_rate": 0.06, "n_jobs": 1,
    "objective": "binary:logistic", "random_state": SEED, "eval_metric": "logloss",
}


def choose_threshold(labels, probabilities):
    precision, recall, thresholds = precision_recall_curve(labels, probabilities)
    total = precision[:-1] + recall[:-1]
    f1 = np.divide(2 * precision[:-1] * recall[:-1], total, out=np.zeros_like(total), where=total > 0)
    return float(thresholds[np.flatnonzero(f1 == f1.max())[-1]])


def metrics(labels, probabilities, threshold):
    predicted = probabilities >= threshold
    precision, recall, _ = precision_recall_curve(labels, probabilities)
    observed, predicted_bin = calibration_curve(labels, probabilities, n_bins=5, strategy="uniform")
    return {
        "rows": len(labels),
        "prevalence": float(labels.mean()),
        "average_precision": float(average_precision_score(labels, probabilities)),
        "pr_auc": float(auc(recall, precision)),
        "precision": float(precision_score(labels, predicted, zero_division=0)),
        "recall": float(recall_score(labels, predicted, zero_division=0)),
        "f1": float(f1_score(labels, predicted, zero_division=0)),
        "brier": float(brier_score_loss(labels, probabilities)),
        "confusion_matrix": confusion_matrix(labels, predicted, labels=[0, 1]).tolist(),
        "calibration": {"observed_fraction": observed.tolist(), "mean_probability": predicted_bin.tolist()},
    }


def train(parts):
    training, validation, test = (parts[name] for name in ("train", "validation", "test"))
    reference = make_pipeline(
        SimpleImputer(strategy="median", keep_empty_features=True), StandardScaler(),
        LogisticRegression(random_state=SEED),
    )
    candidate = XGBClassifier(**MODEL_PARAMS)
    report = {}
    for name, model in (("reference_logistique", reference), ("xgboost", candidate)):
        model.fit(training[FEATURES], training["is_churn"])
        scores = model.predict_proba(validation[FEATURES])[:, 1]
        threshold = choose_threshold(validation["is_churn"], scores)
        report[name] = {"threshold": threshold, "validation": metrics(validation["is_churn"], scores, threshold)}
    for name, model in (("reference_logistique", reference), ("xgboost", candidate)):
        scores = model.predict_proba(test[FEATURES])[:, 1]
        report[name]["test"] = metrics(test["is_churn"], scores, report[name]["threshold"])
    matrix = DMatrix(test[FEATURES], feature_names=FEATURES)
    contributions = candidate.get_booster().predict(matrix, pred_contribs=True)
    report["shap_mean_abs_log_odds"] = dict(zip(FEATURES, np.abs(contributions[:, :-1]).mean(axis=0).tolist()))
    return candidate, report


def file_digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def output_outside_repo(path):
    resolved = path.resolve()
    if resolved.is_relative_to(Path(__file__).resolve().parents[2]):
        raise ValueError("Les artefacts doivent être stockés hors du dépôt.")
    return resolved


def main():
    import mlflow

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--features", type=Path, required=True)
    parser.add_argument("--labels", type=Path, required=True)
    for name in ("validation-start", "test-start", "evaluation-at"):
        parser.add_argument(f"--{name}", type=pd.Timestamp, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--code-revision", required=True)
    parser.add_argument("--data-origin", choices=("observed", "synthetic"), required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{40}", args.code_revision):
        parser.error("Indiquer le SHA Git complet du code exécuté.")

    output = output_outside_repo(args.output_dir)
    if output.exists():
        parser.error("Choisir un nouveau dossier pour l'expérience.")
    parts, exclusions = partition(
        pd.read_parquet(args.features), pd.read_parquet(args.labels),
        args.validation_start, args.test_start, args.evaluation_at,
    )
    candidate, report = train(parts)
    metadata = {
        "source": "kkbox",
        "data_origin": args.data_origin,
        "feature_version": FEATURE_VERSION,
        "features": FEATURES,
        "horizon_days_after_expiration": HORIZON_DAYS,
        "code_revision": args.code_revision,
        "dataset_sha256": {kind: file_digest(getattr(args, kind)) for kind in ("features", "labels")},
        "gold_batches": sorted(set().union(*(set(part["batch_id"]) for part in parts.values()))),
        "threshold": report["xgboost"]["threshold"],
        "validation_start": args.validation_start.isoformat(),
        "test_start": args.test_start.isoformat(),
        "evaluation_at": args.evaluation_at.isoformat(),
        "exclusions": exclusions,
    }
    output.mkdir(parents=True)
    mlflow.set_tracking_uri(f"sqlite:///{(output / 'tracking.db').as_posix()}")
    experiment = mlflow.create_experiment("t11-kkbox-churn", artifact_location=(output / "artifacts").as_uri())
    with mlflow.start_run(experiment_id=experiment) as run:
        metadata["model_version"] = run.info.run_id
        candidate.save_model(output / "model.ubj")
        metadata["model_sha256"] = file_digest(output / "model.ubj")
        for name, content in (("model_metadata.json", metadata), ("evaluation.json", report)):
            (output / name).write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
        mlflow.log_params({**MODEL_PARAMS, "horizon_days": HORIZON_DAYS, "feature_version": FEATURE_VERSION,
                           "source": "kkbox", "data_origin": args.data_origin,
                           "code_revision": args.code_revision, "threshold": metadata["threshold"]})
        for name in ("reference_logistique", "xgboost"):
            for split in ("validation", "test"):
                metrics_to_log = {f"{name}_{split}_{key}": value for key, value in report[name][split].items()
                                  if isinstance(value, (int, float))}
                mlflow.log_metrics(metrics_to_log)
        for name in ("model.ubj", "model_metadata.json", "evaluation.json"):
            mlflow.log_artifact(str(output / name))


if __name__ == "__main__":
    main()
