"""Entraîner la référence logistique et XGBoost du défaut AmEx, évaluer sur le test réservé.

Protocole (cahier des charges §7.1, T14 ; contrat ``amex_default_dataset_v1``) :

1. entrées : relevés T03 et labels T03 (ou vues Gold ``gold_amex_statements`` et
   ``gold_amex_labels``), contrôlées (source ``amex``, clé unique, cible 0/1) ; le label
   est rattaché au **véritable dernier relevé** de sa cohorte (``dataset.py``) ;
2. partitions **aléatoires, stratifiées sur la cible et par client**, graine 42 :
   ``train`` 60 %, ``validation`` 20 %, ``test`` 20 % réservé ;
3. transformations (médiane d'imputation, standardisation) **ajustées sur
   l'entraînement** uniquement, appliquées à la validation et au test ;
4. le seuil de décision de chaque modèle est choisi sur la **validation** (F1 maximal),
   puis figé ; c'est une décision distincte du modèle, versionnée ;
5. le test final n'est utilisé qu'une fois, pour le rapport : il ne change ni modèle
   ni seuil ;
6. rapport : prévalence, Average Precision (définition ``sklearn`` : moyenne pondérée
   des précisions par le rappel, soit l'aire sous la courbe précision-rappel), PR-AUC
   (aire au trapèze de la courbe précision-rappel), précision, rappel, F1, Brier,
   calibration par intervalles, matrice de confusion, effectifs et équilibre des
   classes, exclusions ; la métrique Kaggle AmEx est publiée **à part** avec ses
   pondérations officielles (``kaggle_metric.py``).

Les variables sont anonymisées (``B_*``, ``D_*``, ``P_*``, ``R_*``, ``S_*``) : aucune
sémantique n'est inventée. Les 13 colonnes à plus de 95 % de NULL restent des
variables, imputées par la médiane d'entraînement.

**Limite de généralisation temporelle** : tous les derniers relevés documentés sont en
mars 2018. Un découpage chronologique dégénère en une seule cohorte. Le découpage par
client mesure la performance sur cette cohorte ; il ne prouve ni la généralisation à
une autre période, ni la stabilité des variables dans le temps. Une validation hors
période exige une autre cohorte étiquetée.

Le score produit est un **score expérimental de défaut AmEx**, distinct du churn et de
toute décision réelle de crédit.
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
    precision_recall_curve, precision_score, recall_score,
)
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler
from xgboost import DMatrix, XGBClassifier

from .contract import (
    DATA_ORIGIN, DATASET_VERSION, DECISION_VERSION, FEATURE_VERSION, LABEL_COLUMN,
    NEARLY_EMPTY_THRESHOLD, check_manifest, file_digest, output_outside_repo,
)
from .dataset import (
    SEED, build_dataset, feature_names, split_by_customer,
)
from .kaggle_metric import kaggle_amex_metric

MODEL_PARAMS = {
    "n_estimators": 120, "max_depth": 4, "learning_rate": 0.05, "subsample": 0.8,
    "colsample_bytree": 0.8, "min_child_weight": 5.0, "n_jobs": 1,
    "objective": "binary:logistic", "random_state": SEED, "eval_metric": "logloss",
}
REFERENCE_NAME = "reference_logistique"
CANDIDATE_NAME = "xgboost"
#: Objectif du choix de seuil, sur la validation.
THRESHOLD_OBJECTIVE = "maximiser F1 sur la validation"
#: Personnalisé : le déséquilibre est traité par PR-AUC / Average Precision, pas de rééchantillonnage.


def choose_threshold(labels, probabilities):
    """Seuil de F1 maximal sur la validation (dernier seuil à égalité, comme T11)."""
    precision, recall, thresholds = precision_recall_curve(labels, probabilities)
    total = precision[:-1] + recall[:-1]
    f1 = np.divide(2 * precision[:-1] * recall[:-1], total, out=np.zeros_like(total), where=total > 0)
    return float(thresholds[np.flatnonzero(f1 == f1.max())[-1]])


def _calibration(labels, probabilities, bins=5):
    observed, mean_probability = calibration_curve(labels, probabilities, n_bins=bins,
                                                   strategy="uniform")
    # Effectif et taux observé par intervalle, pour lire la calibration sans ambiguïté.
    edges = np.linspace(0.0, 1.0, bins + 1)
    counts = []
    for low, high in zip(edges[:-1], edges[1:]):
        mask = (probabilities >= low) & (probabilities < high) if high < 1.0 \
            else (probabilities >= low) & (probabilities <= high)
        counts.append(int(mask.sum()))
    return {
        "observed_fraction": observed.tolist(),
        "mean_probability": mean_probability.tolist(),
        "bin_edges": edges.tolist(),
        "bin_rows": counts,
        "strategy": "uniform",
        "bins": bins,
    }


def metrics(labels, probabilities, threshold):
    """Métriques de déséquilibre au seuil donné, plus Brier et calibration.

    ``average_precision`` : ``sklearn.metrics.average_precision_score`` — moyenne pondérée
    par le rappel des précisions aux seuils (aire par marches de la courbe
    précision-rappel). ``pr_auc`` : aire au trapèze sous la même courbe. Les deux
    supposent les probabilités comparables ; la prévalence est rappelée pour lire le
    hasard (PR-AUC au hasard ≈ prévalence).
    """
    labels = np.asarray(labels, dtype="float64")
    probabilities = np.asarray(probabilities, dtype="float64")
    predicted = probabilities >= threshold
    precision, recall, _ = precision_recall_curve(labels, probabilities)
    return {
        "rows": int(len(labels)),
        "default_count": int(labels.sum()),
        "prevalence": float(labels.mean()),
        "average_precision": float(average_precision_score(labels, probabilities)),
        "pr_auc": float(auc(recall, precision)),
        "precision": float(precision_score(labels, predicted, zero_division=0)),
        "recall": float(recall_score(labels, predicted, zero_division=0)),
        "f1": float(f1_score(labels, predicted, zero_division=0)),
        "brier": float(brier_score_loss(labels, probabilities)),
        "confusion_matrix": confusion_matrix(labels, predicted, labels=[0, 1]).tolist(),
        "calibration": _calibration(labels, probabilities),
        "kaggle_amex": kaggle_amex_metric(labels, probabilities),
    }


def decision_config(model_name, threshold):
    """Configuration de décision traçable : version propre + empreinte du seuil."""
    payload = json.dumps({"decision_version": DECISION_VERSION, "model": model_name,
                          "threshold": threshold, "objective": THRESHOLD_OBJECTIVE,
                          "source": "amex"}, sort_keys=True)
    fingerprint = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return {"decision_version": DECISION_VERSION, "threshold": threshold, "fingerprint": fingerprint}


def build_models():
    """Référence simple (logistique + imputation + standardisation) et candidat XGBoost."""
    reference = make_pipeline(
        SimpleImputer(strategy="median", keep_empty_features=True), StandardScaler(),
        LogisticRegression(random_state=SEED, max_iter=2000),
    )
    candidate = XGBClassifier(**MODEL_PARAMS)
    return reference, candidate


def fit_transformers(training, validation, test, features):
    """Ajuste imputation et standardisation sur **l'entraînement** seulement.

    Retourne l'imputeur, le standardiseur et les matrices transformées des trois
    partitions. Sert à vérifier que l'ajustement ne voit jamais la validation ni le test.
    """
    imputer = SimpleImputer(strategy="median", keep_empty_features=True)
    scaler = StandardScaler()
    imputer.fit(training[features])
    scaler.fit(imputer.transform(training[features]))
    transformed = {
        name: scaler.transform(imputer.transform(part[features]))
        for name, part in (("train", training), ("validation", validation), ("test", test))
    }
    return imputer, scaler, transformed


def train(parts, features):
    """Entraîne référence et candidat, choisit les seuils sur validation, évalue le test."""
    training, validation, test = (parts[name] for name in ("train", "validation", "test"))
    labels_train = training[LABEL_COLUMN].astype("float64").to_numpy()
    labels_validation = validation[LABEL_COLUMN].astype("float64").to_numpy()
    labels_test = test[LABEL_COLUMN].astype("float64").to_numpy()
    if len(training) == 0 or len(validation) == 0 or len(test) == 0:
        raise ValueError("Chaque partition doit être non vide.")
    for name, labels in (("train", labels_train), ("validation", labels_validation),
                         ("test", labels_test)):
        if len(set(labels.tolist())) < 2:
            raise ValueError(f"La partition {name} doit garder les deux classes.")

    imputer, scaler, transformed = fit_transformers(training, validation, test, features)
    report = {
        "dataset_version": DATASET_VERSION,
        "feature_version": FEATURE_VERSION,
        "source": "amex",
        "score_kind": "score_experimental_de_defaut_amex",
        "not_churn": True,
        "labels": "target = défaut de paiement 120 jours après le dernier relevé (T03), "
                  "rattaché au véritable dernier relevé de la cohorte",
        "transforms_fit_on": "train",
        "transforms": {"imputation": "mediane", "standardisation": "StandardScaler",
                       "medians": imputer.statistics_.tolist(),
                       "scaler_mean": scaler.mean_.tolist(),
                       "scaler_scale": scaler.scale_.tolist()},
        "threshold_objective": THRESHOLD_OBJECTIVE,
        "generalization_limit": (
            "Derniers relevés tous en mars 2018 : découpage aléatoire stratifié par client, "
            "pas de validation temporelle possible ; le pouvoir de généralisation à une autre "
            "période n'est pas mesuré."),
        "models": {},
    }
    fitted = {}
    for name, model in ((REFERENCE_NAME, build_models()[0]), (CANDIDATE_NAME, build_models()[1])):
        model.fit(training[features], labels_train.astype("int64"))
        validation_scores = model.predict_proba(validation[features])[:, 1]
        threshold = choose_threshold(labels_validation, validation_scores)
        fitted[name] = model
        report["models"][name] = {
            "threshold": threshold,
            "decision_config": decision_config(name, threshold),
            "validation": metrics(labels_validation, validation_scores, threshold),
        }
    for name, model in fitted.items():
        test_scores = model.predict_proba(test[features])[:, 1]
        report["models"][name]["test"] = metrics(labels_test, test_scores,
                                                 report["models"][name]["threshold"])

    candidate = fitted[CANDIDATE_NAME]
    matrix = DMatrix(test[features], feature_names=features)
    contributions = candidate.get_booster().predict(matrix, pred_contribs=True)
    report["shap_mean_abs_log_odds"] = dict(
        zip(features, np.abs(contributions[:, :-1]).mean(axis=0).tolist()))
    report["shap_base_log_odds_mean"] = float(contributions[:, -1].mean())
    margins = candidate.get_booster().predict(matrix, output_margin=True)
    rebuilt = contributions[:, :-1].sum(axis=1) + contributions[:, -1]
    report["shap_reconstructs_margin"] = {
        "rows": int(len(margins)),
        "max_abs_gap": float(np.abs(rebuilt - margins).max()),
        "consistent": bool(np.allclose(rebuilt, margins, atol=1e-4)),
    }
    return candidate, report, fitted


def near_empty_features(features, training):
    """Variables dont plus de 95 % des valeurs sont NULL sur l'entraînement (T03)."""
    share = training[features].isna().mean()
    return sorted(share[share >= NEARLY_EMPTY_THRESHOLD].index.tolist())


def main():
    import mlflow

    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--statements", type=Path, required=True,
                        help="statements.parquet T03 (ou Parquet exporté de gold_amex_statements).")
    parser.add_argument("--labels", type=Path, required=True,
                        help="labels.parquet T03 (ou Parquet exporté de gold_amex_labels).")
    parser.add_argument("--as-of", type=pd.Timestamp, required=True,
                        help="Date de référence des variables (2018-03-31 pour la remise T03).")
    parser.add_argument("--manifest", type=Path,
                        help="manifest.json de T03 : empreintes et lignes contrôlées.")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--code-revision", required=True)
    parser.add_argument("--data-origin", choices=("observed", "synthetic"), default=DATA_ORIGIN)
    parser.add_argument("--batch-id",
                        help="Lot de la remise (T05/T06) ; None pour un fichier T03 sans lot.")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{40}", args.code_revision):
        parser.error("Indiquer le SHA Git complet du code exécuté.")
    output = output_outside_repo(args.output_dir)
    if output.exists():
        parser.error("Choisir un nouveau dossier pour l'expérience.")

    manifest = None
    if args.manifest is not None:
        manifest = check_manifest(args.manifest, args.statements, args.labels)

    frame, dataset_report = build_dataset(args.statements, args.labels, args.as_of)
    features = feature_names(frame)
    if not features:
        parser.error("Aucune variable AmEx dans le jeu.")
    parts, split_report = split_by_customer(frame)
    candidate, report, _ = train(parts, features)

    report["partitions"] = split_report
    report["dataset"] = dataset_report
    report["features"] = features
    report["near_empty_features"] = near_empty_features(features, parts["train"])
    report["near_empty_threshold"] = NEARLY_EMPTY_THRESHOLD

    metadata = {
        "source": "amex",
        "model_kind": "defaut_amex",
        "score_kind": "score_experimental_de_defaut_amex",
        "not_churn": True,
        "batch_id": args.batch_id,
        "data_origin": args.data_origin,
        "feature_version": FEATURE_VERSION,
        "dataset_version": DATASET_VERSION,
        "decision_version": DECISION_VERSION,
        "features": features,
        "feature_columns": report["dataset"]["feature_columns"],
        "label_column": LABEL_COLUMN,
        "as_of": pd.Timestamp(args.as_of).date().isoformat(),
        "code_revision": args.code_revision,
        "python": platform.python_version(),
        "dataset_sha256": {
            "statements": file_digest(args.statements), "labels": file_digest(args.labels),
            "manifest": file_digest(args.manifest) if args.manifest else None,
        },
        "dataset_sha256_manifest": manifest.source_sha256 if manifest else None,
        "manifest_lines": manifest.lines if manifest else None,
        "dataset_report": dataset_report,
        "partitions": split_report,
        "threshold": report["models"][CANDIDATE_NAME]["threshold"],
        "decision_config": report["models"][CANDIDATE_NAME]["decision_config"],
        "reference": {"name": REFERENCE_NAME, "threshold": report["models"][REFERENCE_NAME]["threshold"],
                      "decision_config": report["models"][REFERENCE_NAME]["decision_config"]},
        "model_params": MODEL_PARAMS,
    }

    output.mkdir(parents=True)
    mlflow.set_tracking_uri(f"sqlite:///{(output / 'tracking.db').as_posix()}")
    experiment = mlflow.create_experiment("t14-amex-default",
                                          artifact_location=(output / "artifacts").as_uri())
    with mlflow.start_run(experiment_id=experiment) as run:
        metadata["model_version"] = run.info.run_id
        candidate.save_model(output / "model.ubj")
        metadata["model_sha256"] = file_digest(output / "model.ubj")
        frame.to_parquet(output / "dataset.parquet", index=False)
        for name, part in parts.items():
            part[["customer_key"]].to_parquet(output / f"partition-{name}.parquet", index=False)
        (output / "model_metadata.json").write_text(
            json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (output / "evaluation.json").write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        mlflow.log_params({
            **{f"xgboost_{key}": value for key, value in MODEL_PARAMS.items()},
            "source": "amex", "data_origin": args.data_origin,
            "batch_id": args.batch_id or "",
            "feature_version": FEATURE_VERSION, "dataset_version": DATASET_VERSION,
            "code_revision": args.code_revision, "as_of": metadata["as_of"],
            "threshold": metadata["threshold"],
            "decision_version": DECISION_VERSION,
            "decision_fingerprint": metadata["decision_config"]["fingerprint"],
            "features_sha256": metadata["dataset_sha256"]["statements"],
            "labels_sha256": metadata["dataset_sha256"]["labels"],
            "dataset_rows": int(len(frame)),
            "dataset_rows_labeled": int(len(parts["train"]) + len(parts["validation"]) + len(parts["test"])),
            "dataset_prevalence": dataset_report["prevalence"],
            "seed": SEED,
        })
        for name in (REFERENCE_NAME, CANDIDATE_NAME):
            for split in ("validation", "test"):
                values = report["models"][name][split]
                for key in ("average_precision", "pr_auc", "precision", "recall", "f1", "brier",
                            "prevalence"):
                    mlflow.log_metric(f"{name}_{split}_{key}", float(values[key]))
                mlflow.log_metric(f"{name}_{split}_kaggle_amex", float(values["kaggle_amex"]["value"]))
            mlflow.log_metric(f"{name}_threshold", report["models"][name]["threshold"])
        for name in ("model.ubj", "model_metadata.json", "evaluation.json"):
            mlflow.log_artifact(str(output / name))

    print(json.dumps({"model_version": metadata["model_version"],
                      "threshold": metadata["threshold"],
                      "reference_test_ap": report["models"][REFERENCE_NAME]["test"]["average_precision"],
                      "candidate_test_ap": report["models"][CANDIDATE_NAME]["test"]["average_precision"]},
                     indent=2))


def _digest(path):
    return file_digest(Path(path))


if __name__ == "__main__":
    main()