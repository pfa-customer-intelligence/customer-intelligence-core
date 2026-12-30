"""Entraîner le churn Telco : référence logistique et XGBoost, test évalué une seule fois.

Protocole, fixé avant toute lecture du test (contrat ``docs/contracts/telco-churn-v1.md``) :

1. vrai export T01 seulement (``verify_real_telco``) ;
2. cible ``Churn`` ; variables ``survival_features_v2`` plus ``Tenure in Months`` ;
3. mêmes partitions que la survie T12 : 60/20/20 stratifié, graine 42 ;
4. transformations ajustées sur l'apprentissage seul ; paramètres XGBoost de T11 ;
5. seuil de chaque modèle : F1 maximal sur la validation, puis figé ;
6. validation croisée à 5 plis sur apprentissage + validation, pour la stabilité ;
7. test utilisé une fois, pour le rapport.

Telco est un jeu fictif d'un seul trimestre : aucune validation temporelle n'est possible.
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
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.model_selection import StratifiedKFold
from xgboost import DMatrix, XGBClassifier

from models.survival.dataset import (
    CATEGORICAL_FEATURES, DATA_ORIGIN, DURATION_COLUMN, EVENT_COLUMN, EXCLUDED_FROM_FEATURES, SEED, SOURCE,
    SPLIT_FRACTIONS, build_preprocessor, read_telco, split, survival_frame, typed_features, verify_real_telco,
)
from models.survival.dataset import NUMERIC_FEATURES as SURVIVAL_NUMERIC_FEATURES

from .train import (
    CANDIDATE_NAME, MODEL_PARAMS, REFERENCE_NAME, choose_threshold, file_digest, metrics, output_outside_repo,
)

FEATURE_VERSION = "telco_churn_features_v1"
NUMERIC_FEATURES = [*SURVIVAL_NUMERIC_FEATURES, DURATION_COLUMN]
#: ``survival_features_v2`` (sans ``Offer``) et l'ancienneté.
FEATURES = [*NUMERIC_FEATURES, *CATEGORICAL_FEATURES]
EXCLUDED = {name: reason for name, reason in EXCLUDED_FROM_FEATURES.items() if name != DURATION_COLUMN}
HORIZON = "trimestre observé"
DECISION_VERSION = "telco_churn_decision_v1"
EXPERIMENT_NAME = "t32-telco-churn"
MODEL_FILE = "model.ubj"
PREPROCESSOR_FILE = "preprocessor.joblib"
CV_FOLDS = 5
BOOTSTRAP_ROUNDS = 1000

if set(FEATURES) & set(EXCLUDED):
    raise RuntimeError("telco_churn_features_v1 contient une colonne exclue.")


def churn_frame(telco: pd.DataFrame) -> pd.DataFrame:
    """``customer_key``, ``event`` (cible ``Churn``) et variables, dans l'ordre de l'entrée."""
    frame = survival_frame(telco)
    return frame.rename(columns={"duration": DURATION_COLUMN})[["customer_key", "event", *FEATURES]]


def model_matrix(frame: pd.DataFrame) -> pd.DataFrame:
    return typed_features(frame, NUMERIC_FEATURES, CATEGORICAL_FEATURES)


def fit_models(training: pd.DataFrame):
    """Préprocesseur, référence et candidat ajustés sur ``training`` seulement."""
    preprocessor = build_preprocessor(NUMERIC_FEATURES, CATEGORICAL_FEATURES).fit(model_matrix(training))
    matrix, target = preprocessor.transform(model_matrix(training)), training["event"].astype("int64")
    reference = LogisticRegression(random_state=SEED, max_iter=1000).fit(matrix, target)
    candidate = XGBClassifier(**MODEL_PARAMS).fit(matrix, target)
    return preprocessor, reference, candidate


def telco_metrics(labels, probabilities, threshold) -> dict:
    return {**metrics(labels, probabilities, threshold), "roc_auc": float(roc_auc_score(labels, probabilities))}


def decision_config(model_name: str, threshold: float) -> dict:
    """Seuil versionné, distinct du modèle, avec son empreinte."""
    payload = json.dumps({"decision_version": DECISION_VERSION, "model": model_name, "threshold": threshold,
                          "horizon": HORIZON, "objective": "maximiser F1 sur la validation"},
                         sort_keys=True, ensure_ascii=False)
    return {"decision_version": DECISION_VERSION, "threshold": threshold,
            "fingerprint": hashlib.sha256(payload.encode("utf-8")).hexdigest()}


def cross_validation(frame: pd.DataFrame) -> dict:
    """Stabilité sur ``CV_FOLDS`` plis ; ``frame`` ne contient jamais le test."""
    folds = {REFERENCE_NAME: [], CANDIDATE_NAME: []}
    splitter = StratifiedKFold(n_splits=CV_FOLDS, shuffle=True, random_state=SEED)
    for fit_index, held_index in splitter.split(frame, frame["event"]):
        preprocessor, reference, candidate = fit_models(frame.iloc[fit_index])
        held = frame.iloc[held_index]
        matrix, labels = preprocessor.transform(model_matrix(held)), held["event"].to_numpy()
        for name, model in ((REFERENCE_NAME, reference), (CANDIDATE_NAME, candidate)):
            scores = model.predict_proba(matrix)[:, 1]
            folds[name].append({"roc_auc": float(roc_auc_score(labels, scores)),
                                "average_precision": float(average_precision_score(labels, scores)),
                                "brier": float(brier_score_loss(labels, scores))})
    return {"folds": CV_FOLDS, "rows": int(len(frame)), "partitions": ["train", "validation"],
            **{name: {key: {"mean": float(np.mean([fold[key] for fold in values])),
                            "std": float(np.std([fold[key] for fold in values], ddof=1)),
                            "values": [fold[key] for fold in values]} for key in values[0]}
               for name, values in folds.items()}}


def paired_bootstrap(labels, reference_scores, candidate_scores) -> dict:
    """Intervalle à 95 % des écarts XGBoost - référence sur les mêmes clients rééchantillonnés."""
    rng, labels = np.random.default_rng(SEED), np.asarray(labels)
    gaps = {"roc_auc": [], "average_precision": []}
    while len(gaps["roc_auc"]) < BOOTSTRAP_ROUNDS:
        index = rng.integers(0, len(labels), len(labels))
        if labels[index].min() == labels[index].max():
            continue
        for key, function in (("roc_auc", roc_auc_score), ("average_precision", average_precision_score)):
            gaps[key].append(function(labels[index], candidate_scores[index]) -
                             function(labels[index], reference_scores[index]))
    return {"rounds": BOOTSTRAP_ROUNDS,
            **{key: {"low": float(np.quantile(values, 0.025)), "high": float(np.quantile(values, 0.975))}
               for key, values in gaps.items()}}


def source_variable(transformed: str) -> str:
    """Variable d'origine d'une colonne transformée (``num__Age``, ``cat__Contract_One Year``)."""
    name = transformed.split("__", 1)[1]
    if name in NUMERIC_FEATURES:
        return name
    return next(feature for feature in CATEGORICAL_FEATURES if name.startswith(feature + "_"))


def shap_by_variable(booster, matrix: pd.DataFrame) -> tuple[pd.DataFrame, np.ndarray, float]:
    """TreeSHAP en log-cotes, sommé par variable d'origine ; renvoie aussi la base et l'écart à la marge."""
    data = DMatrix(matrix, feature_names=list(matrix.columns))
    contributions = booster.predict(data, pred_contribs=True).astype("float64")
    margin = booster.predict(data, output_margin=True).astype("float64")
    grouped = pd.DataFrame(0.0, index=matrix.index, columns=FEATURES)
    for position, column in enumerate(matrix.columns):
        grouped[source_variable(column)] += contributions[:, position]
    base = contributions[:, -1]
    gap = float(np.abs(grouped.sum(axis=1).to_numpy() + base - margin).max()) if len(matrix) else 0.0
    return grouped, base, gap


def train(parts: dict[str, pd.DataFrame]):
    """Ajuste sur ``train``, fixe les seuils sur ``validation``, évalue ``test`` une fois."""
    training, validation, test = (parts[name] for name in ("train", "validation", "test"))
    preprocessor, reference, candidate = fit_models(training)
    models = ((REFERENCE_NAME, reference), (CANDIDATE_NAME, candidate))
    report = {"transforms_fit_on": "train",
              "partitions": {name: {"rows": int(len(part)), "churners": int(part["event"].sum()),
                                    "prevalence": float(part["event"].mean())} for name, part in parts.items()}}
    matrix = preprocessor.transform(model_matrix(validation))
    for name, model in models:
        scores = model.predict_proba(matrix)[:, 1]
        threshold = choose_threshold(validation["event"], scores)
        report[name] = {"threshold": threshold, "decision_config": decision_config(name, threshold),
                        "validation": telco_metrics(validation["event"].to_numpy(), scores, threshold)}
    report["cross_validation"] = cross_validation(pd.concat([training, validation], ignore_index=True))

    # Le test n'intervient qu'ici : modèles et seuils sont figés.
    matrix, labels, test_scores = preprocessor.transform(model_matrix(test)), test["event"].to_numpy(), {}
    for name, model in models:
        test_scores[name] = model.predict_proba(matrix)[:, 1]
        report[name]["test"] = telco_metrics(labels, test_scores[name], report[name]["threshold"])
    report["test_gap_95"] = paired_bootstrap(labels, test_scores[REFERENCE_NAME], test_scores[CANDIDATE_NAME])
    values, base, gap = shap_by_variable(candidate.get_booster(), matrix)
    if gap > 1e-4:
        raise ValueError("Les contributions SHAP ne reconstituent pas la marge du modèle.")
    report["shap_mean_abs_log_odds"] = {name: float(value) for name, value in
                                        values.abs().mean().sort_values(ascending=False).items()}
    report["shap_base_log_odds"] = float(base[0])
    report["shap_reconstructs_margin"] = {"rows": int(len(test)), "max_abs_gap": gap, "consistent": True}
    return preprocessor, candidate, report


def _number(value: float, digits: int = 4) -> str:
    return f"{value:.{digits}f}".replace(".", ",")


def render_report(report: dict, metadata: dict) -> str:
    """Rapport Markdown agrégé : aucun identifiant ni ligne client."""
    reference, candidate = report[REFERENCE_NAME], report[CANDIDATE_NAME]
    lines = [
        "# T32 — Churn Telco v1", "",
        "Généré par `models/churn/telco_train.py` ([contrat](../../../docs/contracts/telco-churn-v1.md)). "
        "Telco est un jeu **fictif** (`data_origin = synthetic`) : ces chiffres ne valent pas pour de vrais clients.", "",
        "## Données et protocole", "",
        f"- Export T01 : {sum(part['rows'] for part in report['partitions'].values())} clients, SHA-256 `{metadata['dataset_sha256']['telco']}`.",
        f"- Code `{metadata['code_revision']}`, run MLflow `{metadata['model_version']}`, modèle `{metadata['model_sha256']}`.",
        f"- {len(FEATURES)} variables `{FEATURE_VERSION}` : `survival_features_v2` (sans `Offer`) et `{DURATION_COLUMN}`.",
        "- Seuil choisi sur la validation (F1 maximal), puis figé. Test utilisé une fois.", "",
        "| Partition | Clients | Départs | Part |", "| --- | ---: | ---: | ---: |",
    ]
    lines += [f"| {name} | {part['rows']} | {part['churners']} | {_number(100 * part['prevalence'], 1)} % |"
              for name, part in report["partitions"].items()]
    rows = (("roc_auc", "ROC-AUC"), ("average_precision", "PR-AUC (précision moyenne)"), ("pr_auc", "PR-AUC (trapèzes)"),
            ("precision", "Précision"), ("recall", "Rappel"), ("f1", "F1"), ("brier", "Brier"))
    for part, title in (("validation", "Validation"), ("test", "Test")):
        lines += ["", f"## {title}", "", "| Métrique | Régression logistique | XGBoost |", "| --- | ---: | ---: |"]
        lines += [f"| {label} | {_number(reference[part][key])} | {_number(candidate[part][key])} |" for key, label in rows]
        lines.append(f"| Seuil | {_number(reference['threshold'])} | {_number(candidate['threshold'])} |")
    gap = report["test_gap_95"]
    lines += ["", f"Écart XGBoost moins référence sur le test, intervalle à 95 % ({gap['rounds']} rééchantillonnages appariés) : "
              f"ROC-AUC [{_number(gap['roc_auc']['low'])} ; {_number(gap['roc_auc']['high'])}], "
              f"PR-AUC [{_number(gap['average_precision']['low'])} ; {_number(gap['average_precision']['high'])}].", "",
              "### Matrices de confusion (test)", "",
              "| Modèle | Vrais négatifs | Faux positifs | Faux négatifs | Vrais positifs |", "| --- | ---: | ---: | ---: | ---: |"]
    for label, values in (("Régression logistique", reference), ("XGBoost", candidate)):
        (tn, fp), (fn, tp) = values["test"]["confusion_matrix"]
        lines.append(f"| {label} | {tn} | {fp} | {fn} | {tp} |")
    lines += ["", "### Calibration (test, 5 intervalles)", "", "| Modèle | Probabilité moyenne prédite | Départs observés |",
              "| --- | ---: | ---: |"]
    for label, values in (("Régression logistique", reference), ("XGBoost", candidate)):
        curve = values["test"]["calibration"]
        lines += [f"| {label} | {_number(p, 3)} | {_number(o, 3)} |"
                  for p, o in zip(curve["mean_probability"], curve["observed_fraction"], strict=True)]
    folds = report["cross_validation"]
    lines += ["", f"## Stabilité ({folds['folds']} plis, apprentissage + validation, {folds['rows']} clients)", "",
              "| Métrique | Régression logistique | XGBoost |", "| --- | ---: | ---: |"]
    for key, label in (("roc_auc", "ROC-AUC"), ("average_precision", "PR-AUC"), ("brier", "Brier")):
        cells = [f"{_number(folds[name][key]['mean'])} ± {_number(folds[name][key]['std'])}" for name in (REFERENCE_NAME, CANDIDATE_NAME)]
        lines.append(f"| {label} | {cells[0]} | {cells[1]} |")
    check = report["shap_reconstructs_margin"]
    lines += ["", "## SHAP (XGBoost, test)", "",
              f"Les contributions reconstituent la marge sur {check['rows']} clients (écart maximal {check['max_abs_gap']:.1e}). "
              "Elles décrivent le modèle, pas une cause de départ.", "",
              "| Variable | Contribution absolue moyenne (log-cotes) |", "| --- | ---: |"]
    lines += [f"| `{name}` | {_number(value)} |" for name, value in list(report["shap_mean_abs_log_odds"].items())[:12]]
    lines += ["", "## Limites", "",
              "- Données fictives : aucun résultat sur données observées.",
              "- Un seul trimestre : découpage aléatoire, sans validation temporelle.",
              "- L'horizon est le trimestre observé. Le modèle n'annonce pas de date de départ.",
              "- Les scores publiés couvrent aussi les clients de l'apprentissage : ils y sont optimistes. "
              "Seule la partition test mesure la performance.", ""]
    return "\n".join(lines)


def run_training(telco_path: Path, output_dir: Path, code_revision: str, test_data: bool = False) -> dict:
    """Lecture, entraînement, manifeste, rapport et MLflow, hors du dépôt."""
    import mlflow

    if not re.fullmatch(r"[a-f0-9]{40}", code_revision):
        raise ValueError("Indiquer le SHA Git complet du code exécuté.")
    output = output_outside_repo(output_dir)
    if output.exists():
        raise ValueError("Choisir un nouveau dossier pour l'expérience.")
    telco = read_telco(telco_path)
    if not test_data:
        verify_real_telco(telco)
    preprocessor, candidate, report = train(split(churn_frame(telco)))
    metadata = {
        "source": SOURCE, "data_origin": DATA_ORIGIN, "feature_version": FEATURE_VERSION, "features": FEATURES,
        "excluded_columns": EXCLUDED, "target": EVENT_COLUMN, "horizon": HORIZON,
        "split": {"fractions": SPLIT_FRACTIONS, "seed": SEED, "stratified_on": EVENT_COLUMN,
                  "limit": "un seul trimestre : aucune validation temporelle"},
        "code_revision": code_revision, "python": platform.python_version(),
        "dataset_sha256": {"telco": file_digest(Path(telco_path))}, "test_data": test_data,
        "threshold": report[CANDIDATE_NAME]["threshold"], "decision_config": report[CANDIDATE_NAME]["decision_config"],
        "partitions": report["partitions"],
    }
    output.mkdir(parents=True)
    mlflow.set_tracking_uri(f"sqlite:///{(output / 'tracking.db').as_posix()}")
    experiment = mlflow.create_experiment(EXPERIMENT_NAME, artifact_location=(output / "artifacts").as_uri())
    with mlflow.start_run(experiment_id=experiment) as run:
        metadata["model_version"] = run.info.run_id
        candidate.save_model(output / MODEL_FILE)
        joblib.dump(preprocessor, output / PREPROCESSOR_FILE)
        metadata["model_sha256"] = file_digest(output / MODEL_FILE)
        metadata["preprocessor_sha256"] = file_digest(output / PREPROCESSOR_FILE)
        for name, content in (("model_metadata.json", metadata), ("evaluation.json", report)):
            (output / name).write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        (output / "report.md").write_text(render_report(report, metadata), encoding="utf-8")
        mlflow.log_params({**MODEL_PARAMS, "source": SOURCE, "data_origin": DATA_ORIGIN, "feature_version": FEATURE_VERSION,
                           "horizon": HORIZON, "code_revision": code_revision, "threshold": metadata["threshold"],
                           "decision_version": DECISION_VERSION,
                           "decision_fingerprint": metadata["decision_config"]["fingerprint"],
                           "telco_sha256": metadata["dataset_sha256"]["telco"],
                           "model_sha256": metadata["model_sha256"],
                           "preprocessor_sha256": metadata["preprocessor_sha256"]})
        for name in (REFERENCE_NAME, CANDIDATE_NAME):
            for part in ("validation", "test"):
                mlflow.log_metrics({f"{name}_{part}_{key}": value for key, value in report[name][part].items()
                                    if isinstance(value, (int, float))})
            mlflow.log_metrics({f"{name}_cv_{key}_mean": value["mean"] for key, value in report["cross_validation"][name].items()})
        for name in (MODEL_FILE, PREPROCESSOR_FILE, "model_metadata.json", "evaluation.json", "report.md"):
            mlflow.log_artifact(str(output / name))
    return metadata


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--telco", type=Path, required=True, help="telco_clean (.parquet ou .csv), export T01.")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--code-revision", required=True)
    parser.add_argument("--test-data", action="store_true", help="Jeu fabriqué par les tests : aucun résultat à publier.")
    args = parser.parse_args()
    try:
        run_training(args.telco, args.output_dir, args.code_revision, args.test_data)
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
