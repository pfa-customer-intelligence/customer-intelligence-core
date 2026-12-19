"""Entraîner la référence logistique et XGBoost T14, évaluer le défaut AmEx.

Protocole proposé (contrat T14 non encore validé dans ``docs/contracts/``) :

1. une ligne par client (dernier relevé + nombre de relevés), split **stratifié par
   client** 60 / 20 / 20 (graine 42) ; la validation temporelle est impossible car tous
   les derniers relevés sont en mars 2018 ;
2. imputation médiane (numériques), imputation constante + one-hot (catégorielles)
   et standardisation (référence) **ajustées sur l'entraînement uniquement** ;
3. seuil de décision de chaque modèle choisi sur la **validation** (F1 maximal, seuil
   le plus élevé à égalité), puis figé ;
4. test réservé utilisé une seule fois pour le rapport : PR-AUC (average precision et
   aire précision-rappel), ROC-AUC, précision, rappel, F1, balanced accuracy, Brier,
   matrice de confusion et calibration ;
5. SHAP TreeSHAP sur le test : contributions en log-odds, valeur de base, contrôle de
   reconstruction de la marge, classement global et contributions locales via ``score.py``.
"""

import argparse
import hashlib
import json
import platform
import re
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.calibration import calibration_curve
from sklearn.compose import ColumnTransformer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    auc, average_precision_score, balanced_accuracy_score, brier_score_loss, confusion_matrix,
    f1_score, precision_recall_curve, precision_score, recall_score, roc_auc_score,
)
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from xgboost import DMatrix, XGBClassifier

from .contract import (
    CATEGORICAL_FEATURES, DECISION_VERSION, FEATURES, FEATURE_VERSION, LABEL_VERSION,
    MODEL_FEATURES, NUMERIC_FEATURES, NUMERIC_MODEL_FEATURES, PARTITIONS, SEED, SOURCE,
    SPLIT_FRACTIONS, TARGET_DESCRIPTION, TARGET_HORIZON_DAYS,
)
from .dataset import (
    file_digest, output_outside_repo, partition_summary, split_dataset, validate_dataset,
)

REFERENCE_NAME = "reference_logistique"
CANDIDATE_NAME = "xgboost"
XGB_PARAMS = {
    "n_estimators": 300,
    "max_depth": 6,
    "learning_rate": 0.05,
    "subsample": 0.8,
    "colsample_bytree": 0.8,
    "min_child_weight": 5,
    "reg_lambda": 1.0,
    "tree_method": "hist",
    "objective": "binary:logistic",
    "eval_metric": "aucpr",
    "random_state": SEED,
    "n_jobs": 4,
}
XGB_EARLY_STOPPING_ROUNDS = 30
MISSING_CATEGORY = "__MANQUANT__"


def choose_threshold(labels, probabilities):
    """Seuil qui maximise F1 sur la validation (seuil le plus élevé à égalité)."""
    labels = np.asarray(labels, dtype="int8")
    probabilities = np.asarray(probabilities, dtype="float64")
    precision, recall, thresholds = precision_recall_curve(labels, probabilities)
    precision, recall = precision[:-1], recall[:-1]
    total = precision + recall
    f1 = np.divide(2 * precision * recall, total, out=np.zeros_like(total), where=total > 0)
    best = np.flatnonzero(np.isclose(f1, f1.max(), rtol=0, atol=1e-12))
    return float(thresholds[best[-1]])


def metrics(labels, probabilities, threshold, calibration_bins=10):
    """Métriques binaires tenant compte du déséquilibre, sans rééquilibrage."""
    labels = np.asarray(labels, dtype="int8")
    probabilities = np.asarray(probabilities, dtype="float64")
    if len(labels) == 0 or len(labels) != len(probabilities):
        raise ValueError("Labels et probabilités doivent être non vides et de même taille.")
    if not 0 <= threshold <= 1:
        raise ValueError("Le seuil doit être compris entre 0 et 1.")
    predicted = probabilities >= threshold
    precision_curve, recall_curve, _ = precision_recall_curve(labels, probabilities)
    tn, fp, fn, tp = confusion_matrix(labels, predicted, labels=[0, 1]).ravel()
    n_bins = min(calibration_bins, max(2, len(labels)))
    observed, mean_probability = calibration_curve(
        labels, probabilities, n_bins=n_bins, strategy="uniform"
    )
    return {
        "rows": int(len(labels)),
        "default_count": int(labels.sum()),
        "prevalence": float(labels.astype("float64").mean()),
        "threshold": float(threshold),
        "average_precision": float(average_precision_score(labels, probabilities)),
        "pr_auc": float(auc(recall_curve, precision_curve)),
        "roc_auc": float(roc_auc_score(labels, probabilities)),
        "precision": float(precision_score(labels, predicted, zero_division=0)),
        "recall": float(recall_score(labels, predicted, zero_division=0)),
        "f1": float(f1_score(labels, predicted, zero_division=0)),
        "balanced_accuracy": float(balanced_accuracy_score(labels, predicted)),
        "brier": float(brier_score_loss(labels, probabilities)),
        "predicted_positive_rate": float(predicted.mean()),
        "confusion_matrix": [[int(tn), int(fp)], [int(fn), int(tp)]],
        "calibration": {
            "n_bins": int(n_bins),
            "observed_fraction": [float(value) for value in observed],
            "mean_probability": [float(value) for value in mean_probability],
        },
    }


def decision_config(model_name, threshold):
    """Configuration de décision traçable : version propre + empreinte du seuil."""
    payload = json.dumps({
        "decision_version": DECISION_VERSION,
        "model": model_name,
        "threshold": threshold,
        "horizon_days": TARGET_HORIZON_DAYS,
        "label_version": LABEL_VERSION,
        "objective": "maximiser F1 sur la validation",
    }, sort_keys=True)
    fingerprint = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return {
        "decision_version": DECISION_VERSION,
        "threshold": float(threshold),
        "fingerprint": fingerprint,
    }


def prepare_model_features(frame):
    """Prépare les colonnes brutes pour sklearn sans perdre les manquants.

    Les catégorielles manquantes deviennent une modalité explicite ``__MANQUANT__``
    (encodée par one-hot) ; les numériques restent flottantes avec NaN, imputées
    ensuite par la médiane ajustée sur l'entraînement.
    """
    data = {}
    for name in NUMERIC_MODEL_FEATURES:
        data[name] = pd.to_numeric(frame[name], errors="coerce").astype("float32")
    for name in CATEGORICAL_FEATURES:
        series = frame[name].astype("object")
        data[name] = series.where(series.notna(), MISSING_CATEGORY).astype(str)
    return pd.DataFrame(data, index=frame.index)


def make_preprocessor(*, scale_numeric):
    """Imputation + encodage ajustés plus tard sur l'entraînement seulement."""
    numeric_steps = [("imputer", SimpleImputer(strategy="median", keep_empty_features=True))]
    if scale_numeric:
        numeric_steps.append(("scaler", StandardScaler()))
    numeric_pipe = Pipeline(numeric_steps)
    categorical_pipe = Pipeline([
        ("onehot", OneHotEncoder(
            handle_unknown="ignore", sparse_output=False, dtype=np.float32
        )),
    ])
    return ColumnTransformer(
        [
            ("num", numeric_pipe, list(NUMERIC_MODEL_FEATURES)),
            ("cat", categorical_pipe, list(CATEGORICAL_FEATURES)),
        ],
        remainder="drop",
        verbose_feature_names_out=False,
    )


def fit_preprocessor(training, *, scale_numeric):
    """Ajuste le préprocesseur sur la partition d'entraînement uniquement."""
    preprocessor = make_preprocessor(scale_numeric=scale_numeric)
    preprocessor.fit(prepare_model_features(training))
    return preprocessor


def transform(preprocessor, frame, *, dtype=np.float32):
    """Transforme les variables brutes d'un client en matrice dense."""
    matrix = preprocessor.transform(prepare_model_features(frame))
    return np.asarray(matrix, dtype=dtype)


def _feature_names(preprocessor):
    names = [str(name) for name in preprocessor.get_feature_names_out()]
    if len(names) != len(set(names)):
        raise ValueError("Noms de variables transformées non uniques.")
    return names


def train_models(parts, *, xgb_params=None, early_stopping_rounds=XGB_EARLY_STOPPING_ROUNDS,
                 calibration_bins=10):
    """Entraîne les deux modèles, choisit les seuils sur validation, évalue le test."""
    for name in PARTITIONS:
        if name not in parts or len(parts[name]) == 0:
            raise ValueError(f"Partition absente ou vide : {name}.")
        if parts[name]["target"].nunique() != 2:
            raise ValueError(f"La partition {name} doit contenir les deux classes.")
    training, validation, test = (parts[name] for name in PARTITIONS)
    train_target = training["target"].astype("int64").to_numpy()
    validation_target = validation["target"].astype("int64").to_numpy()

    # Référence : imputation médiane + standardisation + régression logistique.
    reference_pre = fit_preprocessor(training, scale_numeric=True)
    reference_train = transform(reference_pre, training)
    reference_model = LogisticRegression(
        random_state=SEED, max_iter=2000, solver="lbfgs", class_weight=None
    )
    reference_model.fit(reference_train, train_target)
    del reference_train
    reference_matrix = {
        name: transform(reference_pre, parts[name]) for name in ("validation", "test")
    }

    # Candidat : imputation médiane + one-hot + XGBoost (arrêt anticipé sur validation).
    candidate_pre = fit_preprocessor(training, scale_numeric=False)
    feature_names = _feature_names(candidate_pre)
    candidate_train = transform(candidate_pre, training)
    candidate_validation = transform(candidate_pre, validation)
    params = {**XGB_PARAMS, **(xgb_params or {})}
    estimator_kwargs = dict(params)
    if early_stopping_rounds:
        estimator_kwargs["early_stopping_rounds"] = int(early_stopping_rounds)
    candidate_model = XGBClassifier(**estimator_kwargs)
    candidate_model.fit(
        candidate_train, train_target,
        eval_set=[(candidate_validation, validation_target)],
        verbose=False,
    )
    del candidate_train
    candidate_test = transform(candidate_pre, test)
    candidate_matrices = {"validation": candidate_validation, "test": candidate_test}

    # XGBClassifier prédit avec les arbres 0..best_iteration. On fige ce Booster tronqué
    # pour que l'évaluation, SHAP et le scoring utilisent exactement le même modèle.
    full_booster = candidate_model.get_booster()
    if early_stopping_rounds:
        best_iteration = int(candidate_model.best_iteration)
    else:
        best_iteration = full_booster.num_boosted_rounds() - 1
    if not 0 <= best_iteration < full_booster.num_boosted_rounds():
        raise ValueError("best_iteration incohérent avec le Booster XGBoost entraîné.")
    booster = full_booster[: best_iteration + 1]
    if booster.num_boosted_rounds() != best_iteration + 1:
        raise ValueError("Troncature du Booster XGBoost incohérente.")
    candidate_dmatrices = {
        name: DMatrix(candidate_matrices[name], feature_names=feature_names)
        for name in ("validation", "test")
    }
    del candidate_matrices, candidate_validation, candidate_test

    def predict_probabilities(name, split):
        if name == REFERENCE_NAME:
            return np.asarray(
                reference_model.predict_proba(reference_matrix[split])[:, 1], dtype="float64"
            )
        return np.asarray(booster.predict(candidate_dmatrices[split]), dtype="float64")

    report = {}
    for name in (REFERENCE_NAME, CANDIDATE_NAME):
        validation_probability = predict_probabilities(name, "validation")
        threshold = choose_threshold(validation["target"], validation_probability)
        report[name] = {
            "threshold": threshold,
            "decision_config": decision_config(name, threshold),
            "validation": metrics(
                validation["target"], validation_probability, threshold, calibration_bins
            ),
        }
        test_probability = predict_probabilities(name, "test")
        report[name]["test"] = metrics(
            test["target"], test_probability, threshold, calibration_bins
        )

    # SHAP TreeSHAP sur le test (XGBoost), en log-odds, avec contrôle de la marge.
    matrix_test = candidate_dmatrices["test"]
    contributions = booster.predict(matrix_test, pred_contribs=True)
    margins = booster.predict(matrix_test, output_margin=True)
    if contributions.ndim != 2 or contributions.shape[1] != len(feature_names) + 1:
        raise ValueError("Dimensions SHAP inattendues pour le modèle XGBoost.")
    rebuilt = contributions[:, :-1].sum(axis=1) + contributions[:, -1]
    max_abs_gap = float(np.abs(rebuilt - margins).max())
    consistent = bool(np.allclose(rebuilt, margins, atol=1e-4))
    if not consistent:
        raise ValueError("Les contributions SHAP ne reconstituent pas la marge du modèle.")
    mean_abs = np.abs(contributions[:, :-1]).mean(axis=0)
    mean_signed = contributions[:, :-1].mean(axis=0)
    global_shap = {
        feature: {
            "mean_abs_log_odds": float(abs_value),
            "mean_signed_log_odds": float(signed_value),
        }
        for feature, abs_value, signed_value in zip(feature_names, mean_abs, mean_signed)
    }
    top_features = sorted(
        global_shap.items(), key=lambda item: (-item[1]["mean_abs_log_odds"], item[0])
    )[:20]
    report["shap_base_log_odds_mean"] = float(contributions[:, -1].mean())
    report["shap_reconstructs_margin"] = {
        "rows": int(len(margins)),
        "max_abs_gap": max_abs_gap,
        "consistent": consistent,
    }
    report["shap_top_features"] = [
        {"feature": feature, **values} for feature, values in top_features
    ]
    report["shap_global"] = global_shap

    return {
        "reference_model": reference_model,
        "candidate_booster": booster,
        "candidate_estimator": candidate_model,
        "preprocessors": {"reference": reference_pre, CANDIDATE_NAME: candidate_pre},
        "feature_names": {"reference": _feature_names(reference_pre), CANDIDATE_NAME: feature_names},
        "report": report,
        "xgb_params": params,
        "best_iteration": best_iteration,
    }


def _percent(value):
    return f"{100 * value:.2f} %"


def _format_float(value, digits=4):
    return f"{value:.{digits}f}"


def render_report(report, metadata):
    """Rapport Markdown agrégé, sans aucune donnée client."""
    lines = [
        "# T14 — Rapport d'évaluation du défaut de paiement AmEx v1",
        "",
        "> Généré par `models/default/train.py`. Contrat T14 **proposé**, à valider dans "
        "`docs/contracts/`.",
        "",
        "## Cadrage",
        "",
        f"- **Cible** : `{TARGET_DESCRIPTION}`.",
        f"- **Source** : export Silver AmEx T03 (`source = {SOURCE}`), sans jointure avec une "
        "autre source et sans utilisation du churn.",
        f"- **Origine des données** : `{metadata['data_origin']}` ; "
        f"**version du modèle** : `{metadata['model_version']}` ; "
        f"**révision du code** : `{metadata['code_revision']}`.",
        f"- **Empreinte du jeu client** : `{metadata['dataset_sha256']}`.",
        f"- **Variables** : {len(FEATURES)} variables du dernier relevé "
        f"({len(NUMERIC_FEATURES)} numériques, {len(CATEGORICAL_FEATURES)} catégorielles) "
        f"+ `n_statements`, soit {len(MODEL_FEATURES)} variables du modèle ; aucune variable "
        "d'identifiant, de date, de source ou de cible.",
        f"- **Arrêt anticipé XGBoost** : itération retenue `{metadata['xgboost_best_iteration']}` "
        f"sur `{metadata['xgboost_params']['n_estimators']}` estimateurs configurés ; le Booster "
        "est tronqué à `best_iteration + 1` arbres pour l'évaluation, SHAP et le scoring.",
        f"- **Découpage** : stratifié par client, {SPLIT_FRACTIONS['train']:.0%} entraînement / "
        f"{SPLIT_FRACTIONS['validation']:.0%} validation / {SPLIT_FRACTIONS['test']:.0%} test, "
        f"graine {SEED}. La validation temporelle est impossible : tous les derniers relevés "
        "sont en mars 2018 et aucune cohorte antérieure de labels n'est disponible.",
        "- **Déséquilibre** : prévalence réelle conservée, aucun rééquilibrage ni "
        "échantillonnage ; le seuil est choisi sur la validation (F1 maximal) puis figé ; "
        "le test n'est utilisé qu'une fois.",
        "",
        "## Effectifs par partition",
        "",
        "| Partition | Clients | Défauts | Prévalence |",
        "| :--- | ---: | ---: | ---: |",
    ]
    for name in PARTITIONS:
        summary = metadata["partitions"][name]
        lines.append(
            f"| {name} | {summary['rows']} | {summary['defaults']} | "
            f"{_percent(summary['prevalence'])} |"
        )

    lines.extend([
        "",
        "## Métriques",
    ])
    key_rows = [
        ("average_precision", "PR-AUC (average precision)"),
        ("pr_auc", "PR-AUC (aire précision-rappel)"),
        ("roc_auc", "ROC-AUC"),
        ("threshold", "Seuil de décision"),
        ("precision", "Précision"),
        ("recall", "Rappel"),
        ("f1", "F1"),
        ("balanced_accuracy", "Balanced accuracy"),
        ("brier", "Brier"),
        ("predicted_positive_rate", "Part de positifs prédits"),
    ]
    for split in ("validation", "test"):
        lines.extend(["", f"### {split.capitalize()}", ""])
        lines.extend(["| Métrique | Référence logistique | XGBoost |", "| :--- | ---: | ---: |"])
        for key, label in key_rows:
            left = report[REFERENCE_NAME][split][key]
            right = report[CANDIDATE_NAME][split][key]
            lines.append(
                f"| {label} | {_format_float(left, 6)} | {_format_float(right, 6)} |"
            )

    lines.extend([
        "",
        "## Matrices de confusion (test)",
        "",
        "| Modèle | Vrais négatifs | Faux positifs | Faux négatifs | Vrais positifs |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ])
    for name in (REFERENCE_NAME, CANDIDATE_NAME):
        matrix = report[name]["test"]["confusion_matrix"]
        lines.append(
            f"| {name} | {matrix[0][0]} | {matrix[0][1]} | {matrix[1][0]} | {matrix[1][1]} |"
        )

    lines.extend([
        "",
        "## Calibration (test, probabilités moyennes par intervalle)",
        "",
    ])
    for name in (REFERENCE_NAME, CANDIDATE_NAME):
        calibration = report[name]["test"]["calibration"]
        lines.append(
            f"**{name}** ({calibration['n_bins']} intervalles demandés, non vides affichés) :"
        )
        lines.append("")
        lines.append("| Probabilité moyenne prédite | Fraction observée de défauts |")
        lines.append("| ---: | ---: |")
        for mean_probability, observed in zip(
            calibration["mean_probability"], calibration["observed_fraction"]
        ):
            lines.append(f"| {_format_float(mean_probability, 4)} | {_format_float(observed, 4)} |")
        lines.append("")

    lines.extend([
        "## Explications SHAP (XGBoost, test)",
        "",
        f"- Valeur de base moyenne (log-odds) : `{report['shap_base_log_odds_mean']:.4f}`.",
        f"- Contrôle de reconstruction de la marge : "
        f"{report['shap_reconstructs_margin']['rows']} lignes, écart absolu maximal "
        f"`{report['shap_reconstructs_margin']['max_abs_gap']:.2e}`, "
        f"conforme = `{report['shap_reconstructs_margin']['consistent']}`.",
        "",
        "| Variable transformée | Contribution absolue moyenne (log-odds) | Contribution signée moyenne |",
        "| :--- | ---: | ---: |",
    ])
    for item in report["shap_top_features"]:
        lines.append(
            f"| `{item['feature']}` | {item['mean_abs_log_odds']:.5f} | "
            f"{item['mean_signed_log_odds']:.5f} |"
        )

    lines.extend([
        "",
        "## Limites",
        "",
        "- **Pas de validation temporelle** : tous les derniers relevés sont en mars 2018 ; "
        "le split stratifié par client mesure la performance sur cette cohorte, pas sur une "
        "période future.",
        "- **Défaut, pas churn** : la cible est le défaut de paiement à 120 jours ; aucune "
        "conclusion de churn n'est tirée.",
        "- **Historiques courts** : 72 879 clients ont moins de 13 relevés et leur taux de "
        "défaut est plus élevé (40,3 % contre 23,2 %) ; `n_statements` est fourni mais aucune "
        "correction d'échantillonnage n'est appliquée.",
        "- **Valeurs manquantes** : 13 colonnes dépassent 95 % de manquants ; l'imputation "
        "médiane ou constante est ajustée sur l'entraînement et ne fabrique pas de mesure "
        "métier.",
        "- **Modèle simple** : la v1 utilise le dernier relevé et le nombre de relevés ; les "
        "agrégats d'historique plus riches sont une amélioration ultérieure, pas une "
        "information cachée.",
        "- **Explications** : SHAP décrit les contributions du modèle sur cette cohorte, sans "
        "interprétation causale ; les variables AmEx sont anonymisées.",
        "",
    ])
    return "\n".join(lines)


def build_metadata(result, dataset, dataset_path, *, data_origin, code_revision, model_version=None):
    report = result["report"]
    return {
        "source": SOURCE,
        "data_origin": data_origin,
        "target": TARGET_DESCRIPTION,
        "horizon_days": TARGET_HORIZON_DAYS,
        "feature_version": FEATURE_VERSION,
        "label_version": LABEL_VERSION,
        "features": list(MODEL_FEATURES),
        "numeric_features": list(NUMERIC_MODEL_FEATURES),
        "categorical_features": list(CATEGORICAL_FEATURES),
        "transformed_features": list(result["feature_names"][CANDIDATE_NAME]),
        "transformed_feature_count": len(result["feature_names"][CANDIDATE_NAME]),
        "seed": SEED,
        "split_fractions": SPLIT_FRACTIONS,
        "partitions": partition_summary(dataset),
        "rows": int(len(dataset)),
        "defaults": int(dataset["target"].sum()),
        "prevalence": float(dataset["target"].astype("float64").mean()),
        "dataset_sha256": file_digest(dataset_path),
        "code_revision": code_revision,
        "python": platform.python_version(),
        "model_version": model_version,
        "threshold": report[CANDIDATE_NAME]["threshold"],
        "decision_config": report[CANDIDATE_NAME]["decision_config"],
        "xgboost_params": result["xgb_params"],
        "xgboost_best_iteration": result["best_iteration"],
        "model_sha256": None,
        "preprocessor_sha256": None,
        "reference_sha256": None,
        "note": "Contrat T14 proposé, à valider dans docs/contracts/.",
    }


def main():
    try:
        import mlflow
    except ModuleNotFoundError as exc:
        raise SystemExit(
            "mlflow est requis pour T14 : installer models/default/requirements.txt "
            "(mlflow==3.17.2) après accord."
        ) from exc

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, required=True,
                        help="Jeu client T14 produits par models.default.dataset (hors dépôt).")
    parser.add_argument("--output-dir", type=Path, required=True,
                        help="Dossier de l'expérience, hors dépôt.")
    parser.add_argument("--report", type=Path, required=True,
                        help="Rapport Markdown agrégé généré (sans donnée client).")
    parser.add_argument("--data-origin", choices=("observed", "synthetic"), required=True)
    parser.add_argument("--code-revision", required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{40}", args.code_revision):
        parser.error("--code-revision doit être un SHA Git complet de 40 caractères hexadécimaux.")

    output = output_outside_repo(args.output_dir)
    if output.exists():
        parser.error("Choisir un nouveau dossier d'expérience (il existe déjà).")
    dataset = pd.read_parquet(args.dataset)
    dataset = validate_dataset(dataset)
    dataset_sha256 = file_digest(args.dataset)
    parts = split_dataset(dataset)
    result = train_models(parts)
    report = result["report"]

    output.mkdir(parents=True)
    model_path = output / "model.ubj"
    preprocessor_path = output / "xgboost_preprocessor.joblib"
    reference_path = output / "reference_logistique.joblib"
    result["candidate_booster"].save_model(str(model_path))
    joblib.dump(result["preprocessors"][CANDIDATE_NAME], preprocessor_path)
    joblib.dump(
        {"preprocessor": result["preprocessors"]["reference"], "model": result["reference_model"]},
        reference_path,
    )

    metadata = build_metadata(
        result, dataset, args.dataset, data_origin=args.data_origin,
        code_revision=args.code_revision,
    )
    metadata["model_sha256"] = file_digest(model_path)
    metadata["preprocessor_sha256"] = file_digest(preprocessor_path)
    metadata["reference_sha256"] = file_digest(reference_path)

    tracking_uri = f"sqlite:///{(output / 'tracking.db').as_posix()}"
    mlflow.set_tracking_uri(tracking_uri)
    experiment_id = mlflow.create_experiment(
        "t14-amex-default", artifact_location=(output / "artifacts").as_uri()
    )
    with mlflow.start_run(experiment_id=experiment_id) as run:
        metadata["model_version"] = run.info.run_id
        report_text = render_report(report, metadata)
        (output / "report.md").write_text(report_text, encoding="utf-8")
        (output / "model_metadata.json").write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (output / "evaluation.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(report_text, encoding="utf-8")

        params_to_log = {
            **{f"xgb_{key}": value for key, value in result["xgb_params"].items()},
            "horizon_days": TARGET_HORIZON_DAYS,
            "feature_version": FEATURE_VERSION,
            "label_version": LABEL_VERSION,
            "decision_version": DECISION_VERSION,
            "decision_fingerprint": metadata["decision_config"]["fingerprint"],
            "source": SOURCE,
            "data_origin": args.data_origin,
            "code_revision": args.code_revision,
            "threshold": metadata["threshold"],
            "seed": SEED,
            "xgboost_best_iteration": result["best_iteration"],
            "dataset_sha256": dataset_sha256,
            "rows": int(len(dataset)),
        }
        mlflow.log_params(params_to_log)
        for name in (REFERENCE_NAME, CANDIDATE_NAME):
            for split in ("validation", "test"):
                numeric_metrics = {
                    f"{name}_{split}_{key}": value
                    for key, value in report[name][split].items()
                    if isinstance(value, (int, float))
                }
                mlflow.log_metrics(numeric_metrics)
            mlflow.log_metric(f"{name}_threshold", report[name]["threshold"])
        mlflow.log_metric("shap_max_abs_gap", report["shap_reconstructs_margin"]["max_abs_gap"])
        for artifact in (
            model_path, preprocessor_path, reference_path,
            output / "model_metadata.json", output / "evaluation.json", output / "report.md",
        ):
            mlflow.log_artifact(str(artifact))

    print(json.dumps({
        "model_version": metadata["model_version"],
        "model_sha256": metadata["model_sha256"],
        "preprocessor_sha256": metadata["preprocessor_sha256"],
        "threshold": metadata["threshold"],
        "report": str(args.report),
        "validation_average_precision": {
            name: round(report[name]["validation"]["average_precision"], 6)
            for name in (REFERENCE_NAME, CANDIDATE_NAME)
        },
        "test_average_precision": {
            name: round(report[name]["test"]["average_precision"], 6)
            for name in (REFERENCE_NAME, CANDIDATE_NAME)
        },
        "test_roc_auc": {
            name: round(report[name]["test"]["roc_auc"], 6)
            for name in (REFERENCE_NAME, CANDIDATE_NAME)
        },
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
