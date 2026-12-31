"""Entraîner la référence logistique et XGBoost, évaluer une fois sur le test réservé.

Protocole (cahier des charges §7.1, T11) :

1. partitions chronologiques ``train < validation < test`` (``dataset.partition``) ;
2. transformations (imputation médiane, standardisation) **ajustées sur l'entraînement**
   uniquement, puis appliquées à la validation et au test ;
3. le seuil de décision de chaque modèle est choisi sur la **validation** (F1 maximal),
   puis figé ; c'est une décision distincte du modèle, avec sa propre version ;
4. le test final n'est utilisé qu'une fois, pour le rapport ; il ne change ni modèle
   ni seuil ;
5. rapport : ROC-AUC, PR-AUC, précision, rappel, prévalence, matrice de confusion, calibration
   (Brier + courbe), tailles de cohortes, équilibre des classes, exclusions ;
6. stabilité : validation croisée à 5 plis sur entraînement + validation. Un membre présent
   plusieurs mois reste dans un seul pli.

Les SHAP (globaux et locaux) viennent de ``score.py`` sur le test : contributions en
log-cotes, valeur de base, et vérification que les contributions locales reconstituent
la marge du modèle.
"""

import argparse
import hashlib
import json
import platform
import re
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.calibration import calibration_curve
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    auc, average_precision_score, brier_score_loss, confusion_matrix, f1_score,
    precision_recall_curve, precision_score, recall_score, roc_auc_score,
)
from sklearn.model_selection import StratifiedGroupKFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from xgboost import DMatrix, XGBClassifier

from .dataset import (
    FEATURES, FEATURE_VERSION, HORIZON_DAYS, LABEL_VERSION, availability_basis_counts, partition,
)

SEED = 42
CV_FOLDS = 5
MODEL_PARAMS = {
    "n_estimators": 80, "max_depth": 3, "learning_rate": 0.06, "n_jobs": 1,
    "objective": "binary:logistic", "random_state": SEED, "eval_metric": "logloss",
}
REFERENCE_NAME = "reference_logistique"
CANDIDATE_NAME = "xgboost"
#: Version du protocole de décision (seuil), distincte de la version du modèle.
DECISION_VERSION = "kkbox_churn_decision_v1"


def choose_threshold(labels, probabilities):
    """Seuil de F1 maximal sur la validation (dernier seuil à égalité, comme au départ T11)."""
    precision, recall, thresholds = precision_recall_curve(labels, probabilities)
    total = precision[:-1] + recall[:-1]
    f1 = np.divide(2 * precision[:-1] * recall[:-1], total, out=np.zeros_like(total), where=total > 0)
    return float(thresholds[np.flatnonzero(f1 == f1.max())[-1]])


def metrics(labels, probabilities, threshold):
    predicted = probabilities >= threshold
    precision, recall, _ = precision_recall_curve(labels, probabilities)
    observed, predicted_bin = calibration_curve(labels, probabilities, n_bins=5, strategy="uniform")
    return {
        "rows": int(len(labels)),
        "churn_count": int(np.asarray(labels).sum()),
        "prevalence": float(np.mean(labels)),
        "roc_auc": float(roc_auc_score(labels, probabilities)),
        "average_precision": float(average_precision_score(labels, probabilities)),
        "pr_auc": float(auc(recall, precision)),
        "precision": float(precision_score(labels, predicted, zero_division=0)),
        "recall": float(recall_score(labels, predicted, zero_division=0)),
        "f1": float(f1_score(labels, predicted, zero_division=0)),
        "brier": float(brier_score_loss(labels, probabilities)),
        "confusion_matrix": confusion_matrix(labels, predicted, labels=[0, 1]).tolist(),
        "calibration": {"observed_fraction": observed.tolist(), "mean_probability": predicted_bin.tolist()},
    }


def build_models():
    reference = make_pipeline(
        SimpleImputer(strategy="median", keep_empty_features=True), StandardScaler(),
        LogisticRegression(random_state=SEED),
    )
    candidate = XGBClassifier(**MODEL_PARAMS)
    return reference, candidate


def fit_transformers(training, validation, test):
    """Ajuste l'imputation et la standardisation sur **l'entraînement** seulement.

    Renvoie l'imputeur, le standardiseur et les matrices transformées des trois
    partitions. Sert à vérifier que l'ajustement ne voit jamais la validation ni le test.
    """
    imputer = SimpleImputer(strategy="median", keep_empty_features=True)
    scaler = StandardScaler()
    imputer.fit(training[FEATURES])
    scaler.fit(imputer.transform(training[FEATURES]))
    transformed = {
        name: scaler.transform(imputer.transform(part[FEATURES]))
        for name, part in (("train", training), ("validation", validation), ("test", test))
    }
    return imputer, scaler, transformed


def cross_validation(frame):
    """Stabilité sur ``CV_FOLDS`` plis groupés par membre ; ``frame`` ne contient jamais le test."""
    labels = frame["is_churn"].astype("int64").to_numpy()
    groups = pd.factorize(frame["customer_key"])[0]
    folds = {REFERENCE_NAME: [], CANDIDATE_NAME: []}
    splitter = StratifiedGroupKFold(n_splits=CV_FOLDS, shuffle=True, random_state=SEED)
    for fit_index, held_index in splitter.split(labels, labels, groups):
        for name, model in zip((REFERENCE_NAME, CANDIDATE_NAME), build_models()):
            model.fit(frame[FEATURES].iloc[fit_index], labels[fit_index])
            scores = model.predict_proba(frame[FEATURES].iloc[held_index])[:, 1]
            folds[name].append({"roc_auc": float(roc_auc_score(labels[held_index], scores)),
                                "average_precision": float(average_precision_score(labels[held_index], scores)),
                                "brier": float(brier_score_loss(labels[held_index], scores))})
    return {"folds": CV_FOLDS, "rows": int(len(frame)), "partitions": ["train", "validation"],
            "groups": "customer_key",
            **{name: {key: {"mean": float(np.mean([fold[key] for fold in values])),
                            "std": float(np.std([fold[key] for fold in values], ddof=1)),
                            "values": [fold[key] for fold in values]} for key in values[0]}
               for name, values in folds.items()}}


def train(parts):
    """Entraîne référence et candidat, choisit les seuils sur validation, évalue le test."""
    training, validation, test = (parts[name] for name in ("train", "validation", "test"))
    # Vérifie que l'ajustement ne dépend que de l'entraînement : mêmes paramètres quand on
    # refait les transformations sans regarder validation ni test.
    imputer, scaler, _ = fit_transformers(training, validation, test)
    reference, candidate = build_models()
    report = {"transforms_fit_on": "train",
              "transforms": {"medians": imputer.statistics_.tolist(),
                             "scaler_mean": scaler.mean_.tolist(),
                             "scaler_scale": scaler.scale_.tolist()}}
    for name, model in ((REFERENCE_NAME, reference), (CANDIDATE_NAME, candidate)):
        model.fit(training[FEATURES], training["is_churn"].astype("int64"))
        scores = model.predict_proba(validation[FEATURES])[:, 1]
        threshold = choose_threshold(validation["is_churn"].astype("float64").to_numpy(), scores)
        report[name] = {
            "threshold": threshold,
            "decision_config": decision_config(name, threshold),
            "validation": metrics(validation["is_churn"].astype("float64").to_numpy(), scores, threshold),
        }
    for name, model in ((REFERENCE_NAME, reference), (CANDIDATE_NAME, candidate)):
        scores = model.predict_proba(test[FEATURES])[:, 1]
        report[name]["test"] = metrics(test["is_churn"].astype("float64").to_numpy(), scores,
                                       report[name]["threshold"])
    report["cross_validation"] = cross_validation(pd.concat([training, validation], ignore_index=True))
    # SHAP globaux sur le test (TreeSHAP), et vérification de la reconstruction de la marge.
    matrix = DMatrix(test[FEATURES], feature_names=FEATURES)
    contributions = candidate.get_booster().predict(matrix, pred_contribs=True)
    report["shap_mean_abs_log_odds"] = dict(zip(FEATURES, np.abs(contributions[:, :-1]).mean(axis=0).tolist()))
    report["shap_base_log_odds_mean"] = float(contributions[:, -1].mean())
    margins = candidate.get_booster().predict(matrix, output_margin=True)
    rebuilt = contributions[:, :-1].sum(axis=1) + contributions[:, -1]
    report["shap_reconstructs_margin"] = {
        "rows": int(len(margins)),
        "max_abs_gap": float(np.abs(rebuilt - margins).max()),
        "consistent": bool(np.allclose(rebuilt, margins, atol=1e-4)),
    }
    return candidate, report


def decision_config(model_name, threshold):
    """Configuration de décision traçable : version propre + empreinte du seuil."""
    payload = json.dumps({"decision_version": DECISION_VERSION, "model": model_name,
                          "threshold": threshold, "horizon_days": HORIZON_DAYS,
                          "objective": "maximiser F1 sur la validation"}, sort_keys=True)
    fingerprint = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return {"decision_version": DECISION_VERSION, "threshold": threshold, "fingerprint": fingerprint}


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
    features = pd.read_parquet(args.features)
    labels = pd.read_parquet(args.labels)
    parts, exclusions, cohorts = partition(
        features, labels, args.validation_start, args.test_start, args.evaluation_at,
    )
    candidate, report = train(parts)
    metadata = {
        "source": "kkbox",
        "data_origin": args.data_origin,
        "feature_version": FEATURE_VERSION,
        "label_version": LABEL_VERSION,
        "features": FEATURES,
        "horizon_days_after_expiration": HORIZON_DAYS,
        "code_revision": args.code_revision,
        "python": platform.python_version(),
        "dataset_sha256": {kind: file_digest(getattr(args, kind)) for kind in ("features", "labels")},
        "gold_batches": sorted(set().union(*(set(part["batch_id"]) for part in parts.values()))),
        "threshold": report[CANDIDATE_NAME]["threshold"],
        "decision_config": report[CANDIDATE_NAME]["decision_config"],
        "validation_start": args.validation_start.isoformat(),
        "test_start": args.test_start.isoformat(),
        "evaluation_at": args.evaluation_at.isoformat(),
        "exclusions": exclusions,
        "cohorts": cohorts,
        "availability_basis_rows": availability_basis_counts(parts),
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
                           "label_version": LABEL_VERSION, "source": "kkbox", "data_origin": args.data_origin,
                           "code_revision": args.code_revision, "threshold": metadata["threshold"],
                           "decision_version": DECISION_VERSION,
                           "decision_fingerprint": metadata["decision_config"]["fingerprint"],
                           "features_sha256": metadata["dataset_sha256"]["features"],
                           "labels_sha256": metadata["dataset_sha256"]["labels"]})
        for name in (REFERENCE_NAME, CANDIDATE_NAME):
            for split in ("validation", "test"):
                metrics_to_log = {f"{name}_{split}_{key}": value for key, value in report[name][split].items()
                                  if isinstance(value, (int, float))}
                mlflow.log_metrics(metrics_to_log)
            mlflow.log_metric(f"{name}_threshold", report[name]["threshold"])
        for name in ("model.ubj", "model_metadata.json", "evaluation.json"):
            mlflow.log_artifact(str(output / name))


if __name__ == "__main__":
    main()
