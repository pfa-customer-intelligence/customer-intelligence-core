"""Défaut de paiement AmEx v2 : réglages, comparaison avec v1, scores (T38).

Variables, réglages et algorithme sont choisis par validation croisée à 3 plis **dans la partition d'apprentissage**.
La partition de validation sert à l'arrêt anticipé final et au seuil. Le test ne sert qu'une fois, avec la
configuration figée ``configs/amex_default_v2.json``.

Sous-commandes : ``search`` (réglages), ``compare`` (familles de variables, algorithmes et moyenne des deux),
``evaluate`` (entraînement final et test), ``package`` (manifeste et run MLflow du modèle adopté), ``score``
(scores par lots). Données et modèles restent hors du dépôt.
"""

import argparse
import json
import mmap
import re
import time
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from sklearn.metrics import (
    average_precision_score, brier_score_loss, confusion_matrix, f1_score, log_loss, precision_score, recall_score,
    roc_auc_score,
)
from sklearn.model_selection import StratifiedKFold, train_test_split

from .contract import LABEL_VERSION, SEED, SOURCE, TARGET_HORIZON_DAYS
from .dataset import file_digest, output_outside_repo
from .history import FAMILIES, FEATURE_VERSION_V2, FEATURES_V2
from .score import load_model as load_v1
from .train import choose_threshold, decision_config, transform

CONFIG_PATH = Path(__file__).resolve().parent / "configs" / "amex_default_v2.json"
ALGORITHMS = ("xgboost", "lightgbm")
FOLDS, MAX_TRIALS = 3, 30
MAX_ROUNDS, PATIENCE, THREADS = 6000, 100, 8
#: Gain net, fixé avant les essais : en moyenne au moins ce gain de PR-AUC, et un gain sur chacun des plis.
MIN_GAIN = 0.0005
#: Recherche avec un pas rapide, comparaison et modèle final avec un pas fin : mêmes autres réglages.
FAST = {"xgboost": {"learning_rate": 0.1, "max_bin": 64}, "lightgbm": {"learning_rate": 0.1, "max_bin": 63}}
FINE = {"xgboost": {"learning_rate": 0.05, "max_bin": 128}, "lightgbm": {"learning_rate": 0.05, "max_bin": 127}}
TOP_SHARES = (0.05, 0.10)
TOP_SHAP = 10


# --- Données ---------------------------------------------------------------------------------------------------

def load(folder: Path) -> dict:
    """Matrice projetée en mémoire, clés, partition et cible."""
    folder = Path(folder)
    description = json.loads((folder / "description.json").read_text(encoding="utf-8"))
    if description["feature_version"] != FEATURE_VERSION_V2 or tuple(description["features"]) != FEATURES_V2:
        raise ValueError("Matrice d'une autre version de variables.")
    with np.load(folder / "clients.npz") as clients:
        data = {name: clients[name] for name in ("key", "partition", "target")}
    return {**data, "matrix": np.load(folder / "matrice.npy", mmap_mode="r"), "categories": description["categories"]}


def take(matrix, rows, columns=None) -> np.ndarray:
    """Copie des lignes et colonnes demandées, par tranches : la matrice entière n'est jamais chargée."""
    width = matrix.shape[1] if columns is None else len(columns)
    result = np.empty((len(rows), width), dtype="float32")
    for start in range(0, len(rows), 20_000):
        block = matrix[rows[start:start + 20_000]]
        result[start:start + 20_000] = block if columns is None else block[:, columns]
        if isinstance(matrix, np.memmap):
            matrix._mmap.madvise(mmap.MADV_DONTNEED)  # sans cela, tout le fichier lu reste compté en mémoire
    return result


def columns_of(names) -> list[int]:
    position = {name: index for index, name in enumerate(FEATURES_V2)}
    return [position[name] for name in names]


def family_steps() -> dict:
    """Jeux de variables emboîtés : chaque étape ajoute une famille."""
    steps, names = {}, []
    for family, members in FAMILIES.items():
        names = [*names, *members]
        steps[family] = list(names)
    return steps


def training_rows(data: dict, sample: int | None = None) -> np.ndarray:
    """Lignes d'apprentissage, ou un échantillon stratifié de ``sample`` clients."""
    rows = np.flatnonzero(data["partition"] == "train")
    if sample and sample < len(rows):
        rows, _ = train_test_split(rows, train_size=sample, random_state=SEED, stratify=data["target"][rows])
    return np.sort(rows)


def folds(target, rows):
    """Plis stratifiés. Chaque pli : apprentissage, arrêt anticipé (10 % de l'apprentissage), mesure."""
    for fitting, held in StratifiedKFold(FOLDS, shuffle=True, random_state=SEED).split(rows, target[rows]):
        fitting, stopping = train_test_split(fitting, test_size=0.1, random_state=SEED, stratify=target[rows[fitting]])
        yield np.sort(rows[fitting]), np.sort(rows[stopping]), np.sort(rows[held])


# --- Modèles ---------------------------------------------------------------------------------------------------

def fit(algorithm: str, params: dict, train, stopping, rounds: int = MAX_ROUNDS):
    """Entraîne avec arrêt anticipé sur la log loss de ``stopping``. Renvoie (modèle tronqué, arbres retenus, arrêt déclenché).

    ``train`` et ``stopping`` sont des fonctions (variables, cible) : la matrice brute est libérée avant l'entraînement.
    """
    if algorithm == "xgboost":
        import xgboost as xgb

        data = xgb.QuantileDMatrix(*train(), max_bin=params.get("max_bin", 256))
        model = xgb.train({"objective": "binary:logistic", "eval_metric": "logloss", "tree_method": "hist", "seed": SEED,
                           "nthread": THREADS, **params}, data, rounds,
                          evals=[(xgb.QuantileDMatrix(*stopping(), ref=data, max_bin=params.get("max_bin", 256)), "arret")], early_stopping_rounds=PATIENCE, verbose_eval=False)
        kept, built = model.best_iteration + 1, model.num_boosted_rounds()
        return model[:kept], kept, built < rounds
    import lightgbm as lgb

    settings = {"objective": "binary", "metric": "binary_logloss", "seed": SEED, "num_threads": THREADS, "verbose": -1,
                "deterministic": True, "force_col_wise": True, **params}
    data = lgb.Dataset(*train(), params=settings).construct()
    held = lgb.Dataset(*stopping(), reference=data, params=settings).construct()
    model = lgb.train(settings, data, rounds, valid_sets=[held],
                      callbacks=[lgb.early_stopping(PATIENCE, verbose=False)])
    kept, built = model.best_iteration, model.current_iteration()
    return lgb.Booster(model_str=model.model_to_string(num_iteration=kept)), kept, built < rounds


def margin(algorithm: str, model, x) -> np.ndarray:
    if algorithm == "xgboost":
        return np.asarray(model.inplace_predict(x, predict_type="margin"), dtype="float64")
    return np.asarray(model.predict(x, raw_score=True, num_threads=THREADS), dtype="float64")


def contributions(algorithm: str, model, x) -> np.ndarray:
    """TreeSHAP en log-cotes : une colonne par variable, puis la valeur de base."""
    if algorithm == "xgboost":
        import xgboost as xgb

        return np.asarray(model.predict(xgb.DMatrix(x, nthread=THREADS), pred_contribs=True), dtype="float64")
    return np.asarray(model.predict(x, pred_contrib=True, num_threads=THREADS), dtype="float64")


def sigmoid(values) -> np.ndarray:
    return 1 / (1 + np.exp(-np.asarray(values, dtype="float64")))


def net_gain(new, old) -> bool:
    """Gain net de PR-AUC entre deux listes de plis (règle ``MIN_GAIN``)."""
    difference = np.subtract(new, old)
    return bool(difference.mean() >= MIN_GAIN and (difference > 0).all())


# --- Mesures ---------------------------------------------------------------------------------------------------

def calibration(y, p, bins: int = 10) -> dict:
    """Dix groupes de même taille, du moins au plus risqué ; écart moyen pondéré (ECE)."""
    groups = np.array_split(np.argsort(p, kind="stable"), bins)
    predicted, observed = ([float(np.mean(values[g])) for g in groups] for values in (p, y))
    return {"mean_probability": predicted, "observed_fraction": observed,
            "ece": float(np.average(np.abs(np.subtract(predicted, observed)), weights=[len(g) for g in groups]))}


class Ranking:
    """Mesures de classement pondérées ; le tri est fait une seule fois, le rééchantillonnage devient rapide."""

    def __init__(self, y, p):
        self.order = np.argsort(-np.asarray(p, dtype="float64"), kind="stable")
        ranked = np.asarray(p, dtype="float64")[self.order]
        self.ends = np.append(np.flatnonzero(np.diff(ranked)), len(ranked) - 1)  # fin de chaque groupe d'égalités
        self.y = np.asarray(y, dtype="float64")[self.order]

    def _weights(self, weights):
        return np.ones(len(self.y)) if weights is None else np.asarray(weights, dtype="float64")[self.order]

    def average_precision_and_roc(self, weights=None):
        w = self._weights(weights)
        positives, total = np.cumsum(w * self.y)[self.ends], np.cumsum(w)[self.ends]
        gained = np.diff(positives, prepend=0.0)
        precision = np.divide(positives, total, out=np.zeros_like(total), where=total > 0)
        negatives = total - positives
        area = np.sum(np.diff(negatives, prepend=0.0) * (positives - gained / 2))
        return np.sum(gained * precision) / positives[-1], area / (positives[-1] * negatives[-1])

    def amex(self, weights=None) -> float:
        """Métrique du concours AmEx : moyenne du Gini normalisé et des défauts captés dans les 4 % les plus à risque.

        Un client sans défaut compte 20 fois dans les deux parties, comme dans la règle du concours.
        """
        w = self._weights(weights)
        weighted = w * np.where(self.y == 1, 1.0, 20.0)
        cumulated, total = np.cumsum(weighted), weighted.sum()
        defaults = w * self.y
        captured = defaults[cumulated <= int(0.04 * total)].sum() / defaults.sum()

        def gini(y, each):
            found = np.cumsum(y * each) / np.sum(y * each)
            return np.sum((found - np.cumsum(each) / total) * each)

        best = np.argsort(-self.y, kind="stable")
        return float(0.5 * (gini(self.y, weighted) / gini(self.y[best], weighted[best]) + captured))


def top_capture(y, p, share: float) -> float:
    """Part des défauts parmi les ``share`` clients les plus à risque ; égalités à la limite partagées au prorata."""
    count = int(round(share * len(y)))
    limit = np.partition(p, len(p) - count)[len(p) - count]
    above, tied = p > limit, p == limit
    return float((y[above].sum() + y[tied].mean() * (count - above.sum())) / y.sum())


def measure(y, p, threshold: float) -> dict:
    y, p = np.asarray(y, dtype="float64"), np.asarray(p, dtype="float64")
    alerts = p >= threshold
    return {"rows": int(len(y)), "default_count": int(y.sum()), "prevalence": float(y.mean()), "threshold": float(threshold),
            "roc_auc": float(roc_auc_score(y, p)), "average_precision": float(average_precision_score(y, p)),
            "precision": float(precision_score(y, alerts, zero_division=0)), "recall": float(recall_score(y, alerts)),
            "f1": float(f1_score(y, alerts)), "log_loss": float(log_loss(y, np.clip(p, 1e-7, 1 - 1e-7))),
            "brier": float(brier_score_loss(y, p)), "amex_metric": Ranking(y, p).amex(),
            **{f"captured_top_{round(share * 100)}": top_capture(y, p, share) for share in TOP_SHARES},
            "confusion_matrix": confusion_matrix(y, alerts).tolist(), "calibration": calibration(y, p)}


def bootstrap_difference(y, new, old, threshold_new, threshold_old, draws: int = 1000, seed: int = SEED) -> dict:
    """Écart nouveau moins ancien, clients tirés avec remise (une ligne par client) ; intervalle à 95 %."""
    y, new, old = (np.asarray(values, dtype="float64") for values in (y, new, old))
    ranks, rng = (Ranking(y, new), Ranking(y, old)), np.random.default_rng(seed)
    squares = (new - y) ** 2 - (old - y) ** 2
    loss = lambda p: -np.where(y == 1, np.log(np.clip(p, 1e-7, 1)), np.log(np.clip(1 - p, 1e-7, 1)))
    losses, alerts = loss(new) - loss(old), (new >= threshold_new, old >= threshold_old)

    def differences(w):
        (ap_new, roc_new), (ap_old, roc_old) = (rank.average_precision_and_roc(w) for rank in ranks)
        total, positives = w.sum(), np.sum(w * y)
        hits = [np.sum(w * y * alert) for alert in alerts]
        f1 = [2 * hit / (np.sum(w * alert) + positives) for hit, alert in zip(hits, alerts)]
        return (ap_new - ap_old, roc_new - roc_old, np.sum(w * squares) / total, np.sum(w * losses) / total,
                f1[0] - f1[1], (hits[0] - hits[1]) / positives, ranks[0].amex(w) - ranks[1].amex(w))

    names = ("average_precision", "roc_auc", "brier", "log_loss", "f1", "recall", "amex_metric")
    point = differences(np.ones(len(y)))
    drawn = np.array([differences(np.bincount(rng.integers(0, len(y), len(y)), minlength=len(y)).astype("float64")) for _ in range(draws)])
    low, high = np.percentile(drawn, [2.5, 97.5], axis=0)
    return {"draws": draws, "clients": int(len(y)), "interval": 0.95,
            **{name: {"difference": float(point[i]), "low": float(low[i]), "high": float(high[i])} for i, name in enumerate(names)}}


def adoption(report: dict) -> dict:
    """Critère fixé avant le test : PR-AUC en progrès avec un intervalle au-dessus de 0, Brier pas moins bon."""
    checks = {"pr_auc_better": report["difference_v2_v1"]["average_precision"]["low"] > 0,
              "brier_not_worse": report["models"]["v2"]["test"]["brier"] <= report["models"]["v1"]["test"]["brier"]}
    return {"checks": checks, "adopted": all(checks.values())}


# --- Choix dans l'apprentissage ----------------------------------------------------------------------------------

def trial_settings(algorithm: str, rng) -> dict:
    """Un tirage dans l'espace de recherche, fixé avant les essais."""
    log = lambda low, high: float(np.exp(rng.uniform(np.log(low), np.log(high))))
    if algorithm == "xgboost":
        return {"max_depth": int(rng.integers(3, 8)), "min_child_weight": log(1, 100),
                "subsample": float(rng.uniform(0.6, 1)), "colsample_bytree": log(0.05, 0.6), "reg_lambda": log(1, 100),
                "reg_alpha": log(0.001, 10), **FAST[algorithm]}
    return {"num_leaves": int(round(log(8, 128))), "min_data_in_leaf": int(round(log(20, 2000))),
            "bagging_fraction": float(rng.uniform(0.6, 1)), "bagging_freq": 1, "feature_fraction": log(0.05, 0.6),
            "lambda_l2": log(0.1, 100), "lambda_l1": log(0.001, 10), **FAST[algorithm]}


def cross_validate(data: dict, rows, columns, algorithm: str, params: dict):
    """Mesures par pli et marges hors pli. Le pli mesuré ne sert ni à l'apprentissage ni à l'arrêt anticipé."""
    y, out, report = data["target"], np.full(len(data["target"]), np.nan), []
    for fitting, stopping, held in folds(y, rows):
        started = time.time()
        part = lambda selected: (take(data["matrix"], selected, columns), y[selected])
        model, kept, stopped = fit(algorithm, params, lambda: part(fitting), lambda: part(stopping))
        out[held] = margin(algorithm, model, take(data["matrix"], held, columns))
        p = sigmoid(out[held])
        report.append({"rounds": kept, "stopped_early": stopped, "average_precision": float(average_precision_score(y[held], p)),
                       "roc_auc": float(roc_auc_score(y[held], p)), "log_loss": float(log_loss(y[held], p)),
                       "brier": float(brier_score_loss(y[held], p)), "seconds": round(time.time() - started, 1)})
    return report, out


def summary(report: list[dict]) -> dict:
    return {name: float(np.mean([fold[name] for fold in report])) for name in ("average_precision", "roc_auc", "log_loss", "brier")}


def search(folder: Path, algorithm: str, trials: int, sample: int, output: Path) -> None:
    """Essais en validation croisée sur un échantillon de l'apprentissage ; reprend après le dernier essai écrit."""
    if trials > MAX_TRIALS:
        raise ValueError(f"{MAX_TRIALS} essais au plus par algorithme.")
    data, rng = load(folder), np.random.default_rng(SEED)
    selected = training_rows(data, sample)
    data, rows = {"matrix": take(data["matrix"], selected), "target": data["target"][selected]}, np.arange(len(selected))
    done = json.loads(output.read_text(encoding="utf-8"))["trials"] if output.exists() else []
    for number in range(trials):
        params = trial_settings(algorithm, rng)
        if number < len(done):
            if done[number]["params"] != params:
                raise ValueError("Les essais déjà écrits viennent d'un autre espace de recherche.")
            continue
        report, _ = cross_validate(data, rows, None, algorithm, params)
        done.append({"trial": number, "params": params, **summary(report), "folds": report})
        print(json.dumps({"essai": number, **summary(report), "arbres": [fold["rounds"] for fold in report],
                          "secondes": sum(fold["seconds"] for fold in report)}), flush=True)
        output.write_text(json.dumps({"algorithm": algorithm, "sample": len(rows), "trials": done}, indent=1) + "\n", encoding="utf-8")


def best_trial(path: Path) -> dict:
    return max(json.loads(Path(path).read_text(encoding="utf-8"))["trials"], key=lambda trial: trial["average_precision"])


def compare(folder: Path, searches: list[Path], output: Path) -> dict:
    """Sur tout l'apprentissage : familles ajoutées une à une, puis les deux algorithmes et leur moyenne.

    Les familles sont comparées avec l'algorithme arrivé en tête de la recherche.
    """
    best = dict(zip(ALGORITHMS, map(best_trial, searches)))
    params = {name: {**trial["params"], **FINE[name]} for name, trial in best.items()}
    leader, other = sorted(ALGORITHMS, key=lambda name: -best[name]["average_precision"])
    data = load(folder)
    rows, steps = training_rows(data), family_steps()
    y, report, margins = data["target"], {"params": params, "leader": leader, "families": {}, "algorithms": {}}, {}
    precisions = lambda part: [fold["average_precision"] for fold in part]

    def save():
        output.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    for family, names in steps.items():
        result, out = cross_validate(data, rows, columns_of(names), leader, params[leader])
        report["families"][family] = {"features": len(names), **summary(result), "folds": result}
        margins[family] = out
        print(family, json.dumps(summary(result)), flush=True)
        save()
    kept = next(iter(steps))
    for family in list(steps)[1:]:
        if net_gain(precisions(report["families"][family]["folds"]), precisions(report["families"][kept]["folds"])):
            kept = family
    report["kept_family"] = kept
    second, out = cross_validate(data, rows, columns_of(steps[kept]), other, params[other])
    parts = {leader: report["families"][kept]["folds"], other: second, "average": []}
    for _, _, held in folds(y, rows):
        p = sigmoid((margins[kept][held] + out[held]) / 2)
        parts["average"].append({"average_precision": float(average_precision_score(y[held], p)), "roc_auc": float(roc_auc_score(y[held], p)),
                                 "log_loss": float(log_loss(y[held], p)), "brier": float(brier_score_loss(y[held], p))})
    report["algorithms"] = {name: {**summary(part), "folds": part} for name, part in parts.items()}
    # À gain égal, XGBoost reste : même outil que v1. La moyenne (en log-cotes, SHAP exact) doit battre le modèle retenu.
    algorithm = "lightgbm" if net_gain(precisions(parts["lightgbm"]), precisions(parts["xgboost"])) else "xgboost"
    report["kept_models"] = list(ALGORITHMS) if net_gain(precisions(parts["average"]), precisions(parts[algorithm])) else [algorithm]
    print(json.dumps({"famille": kept, "modeles": report["kept_models"], **{name: part["average_precision"] for name, part in report["algorithms"].items()}}), flush=True)
    save()
    return report


# --- Configuration figée, test, scores -----------------------------------------------------------------------------

def load_config(path: Path = CONFIG_PATH) -> dict:
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    if config["feature_version"] != FEATURE_VERSION_V2 or config["label_version"] != LABEL_VERSION:
        raise ValueError("Configuration d'une autre version de variables ou de labels.")
    if config["families"] != list(FAMILIES)[:len(config["families"])] or not set(config["models"]) <= set(ALGORITHMS) or not config["models"]:
        raise ValueError("Familles ou algorithmes inconnus.")
    if (config["seed"], config["max_rounds"], config["patience"]) != (SEED, MAX_ROUNDS, PATIENCE):
        raise ValueError("Le code et la configuration figée diffèrent.")
    if config["features"] != config_features(config):
        raise ValueError("La liste des variables et les familles diffèrent.")
    return config


def config_features(config: dict) -> list[str]:
    return family_steps()[config["families"][-1]]


def model_path(folder: Path, algorithm: str) -> Path:
    return Path(folder) / {"xgboost": "model.ubj", "lightgbm": "model.txt"}[algorithm]


def read_models(folder: Path, algorithms) -> dict:
    models = {}
    for algorithm in algorithms:
        if algorithm == "xgboost":
            from xgboost import Booster

            models[algorithm] = Booster({"nthread": THREADS})
            models[algorithm].load_model(str(model_path(folder, algorithm)))
        else:
            from lightgbm import Booster

            models[algorithm] = Booster(model_file=str(model_path(folder, algorithm)))
    return models


def mean_margin(models: dict, x) -> np.ndarray:
    """Marge du modèle publié : celle du modèle unique, ou la moyenne des marges."""
    return np.mean([margin(algorithm, model, x) for algorithm, model in models.items()], axis=0)


def v1_probabilities(folder: Path, clients: Path, keys) -> tuple[dict, dict]:
    """Probabilités de v1 et de la référence logistique pour ``keys``, avec leurs seuils de validation."""
    booster, preprocessor, names, metadata = load_v1(folder)
    reference = joblib.load(Path(folder) / "reference_logistique.joblib")
    evaluation = json.loads((Path(folder) / "evaluation.json").read_text(encoding="utf-8"))
    frame = pd.read_parquet(clients, filters=[("partition", "==", "test")]).sort_values("customer_key").reset_index(drop=True)
    if frame["customer_key"].tolist() != list(keys):
        raise ValueError("Les clients de test de v1 et de v2 diffèrent.")
    from xgboost import DMatrix

    return ({"v1": np.asarray(booster.predict(DMatrix(transform(preprocessor, frame), feature_names=names)), dtype="float64"),
             "logistic": reference["model"].predict_proba(transform(reference["preprocessor"], frame))[:, 1]},
            {"v1": metadata["threshold"], "logistic": evaluation["reference_logistique"]["threshold"]})


def evaluate(folder: Path, v1_folder: Path, clients: Path, config: dict, output: Path, code_revision: str, draws: int = 1000) -> dict:
    """Entraînement final, arrêt anticipé et seuil sur la validation, puis test ; une seule fois."""
    output.mkdir(parents=True)
    data, names = load(folder), config_features(config)
    columns, y = columns_of(names), data["target"]
    rows = {part: np.flatnonzero(data["partition"] == part) for part in ("train", "validation", "test")}
    report = {"code_revision": code_revision, "feature_version": FEATURE_VERSION_V2, "label_version": LABEL_VERSION,
              "features": len(names), "rows": {part: {"rows": len(r), "default_count": int(y[r].sum())} for part, r in rows.items()},
              "training": {}, "models": {}}
    for algorithm in config["models"]:
        started = time.time()
        model, kept, stopped = fit(algorithm, config["params"][algorithm], lambda: (take(data["matrix"], rows["train"], columns), y[rows["train"]]),
                                   lambda: (take(data["matrix"], rows["validation"], columns), y[rows["validation"]]))
        if not stopped:
            raise ValueError("L'arrêt anticipé ne s'est pas déclenché : augmenter MAX_ROUNDS avant de mesurer le test.")
        model.save_model(str(model_path(output, algorithm)))
        report["training"][algorithm] = {"rounds": kept, "max_rounds": MAX_ROUNDS, "stopped_early": stopped, "seconds": round(time.time() - started)}
        print(algorithm, json.dumps(report["training"][algorithm]), flush=True)
    models = read_models(output, config["models"])
    on_validation = sigmoid(mean_margin(models, take(data["matrix"], rows["validation"], columns)))
    threshold = choose_threshold(y[rows["validation"]], on_validation)
    scores, limits = v1_probabilities(v1_folder, clients, data["key"][rows["test"]])
    scores["v2"], limits["v2"] = sigmoid(mean_margin(models, take(data["matrix"], rows["test"], columns))), threshold
    target = y[rows["test"]]
    report["models"] = {name: {"test": measure(target, p, limits[name])} for name, p in scores.items()}
    report["models"]["v2"]["validation"] = measure(y[rows["validation"]], on_validation, threshold)
    report["difference_v2_v1"] = bootstrap_difference(target, scores["v2"], scores["v1"], limits["v2"], limits["v1"], draws)
    report["adoption"] = adoption(report)
    report["model_sha256"] = {algorithm: file_digest(model_path(output, algorithm)) for algorithm in config["models"]}
    np.savez_compressed(output / "scores.npz", y=target, key=data["key"][rows["test"]], **scores)
    (output / "evaluation.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return report


def package(folder: Path, config: dict, data_origin: str = "observed") -> dict:
    """Rend publiable le modèle mesuré : manifeste et run MLflow. Refuse un modèle non adopté."""
    import mlflow

    folder = Path(folder).resolve()
    report = json.loads((folder / "evaluation.json").read_text(encoding="utf-8"))
    if not report["adoption"]["adopted"]:
        raise ValueError("v2 n'est pas adopté : v1 reste publié.")
    if report["model_sha256"] != {algorithm: file_digest(model_path(folder, algorithm)) for algorithm in config["models"]}:
        raise ValueError("Le modèle ne correspond pas à l'évaluation.")
    threshold = report["models"]["v2"]["test"]["threshold"]
    metadata = {"source": SOURCE, "data_origin": data_origin, "feature_version": FEATURE_VERSION_V2, "label_version": LABEL_VERSION,
                "features": config_features(config), "models": config["models"], "params": {name: config["params"][name] for name in config["models"]},
                "training": report["training"], "horizon_days": TARGET_HORIZON_DAYS, "code_revision": report["code_revision"],
                "threshold": threshold, "decision_config": decision_config("+".join(config["models"]), threshold),
                "adoption": report["adoption"]["checks"], "model_sha256": report["model_sha256"]}
    mlflow.set_tracking_uri(f"sqlite:///{(folder / 'tracking.db').as_posix()}")
    experiment = mlflow.create_experiment("t38-amex-default-v2", artifact_location=(folder / "artifacts").as_uri())
    with mlflow.start_run(experiment_id=experiment) as run:
        metadata["model_version"] = run.info.run_id
        (folder / "model_metadata.json").write_text(json.dumps(metadata, indent=1) + "\n", encoding="utf-8")
        mlflow.log_params({**{f"{name}_{key}": value for name in config["models"] for key, value in config["params"][name].items()},
                           **{key: metadata[key] for key in ("source", "data_origin", "feature_version", "label_version", "code_revision", "threshold")},
                           "algorithm": "+".join(config["models"]), "feature_count": len(metadata["features"]),
                           "decision_version": metadata["decision_config"]["decision_version"]})
        mlflow.log_metrics({f"test_{name}_{key}": value for name, parts in report["models"].items()
                            for key, value in parts["test"].items() if isinstance(value, (int, float))})
        for name in (*(model_path(folder, algorithm).name for algorithm in config["models"]), "model_metadata.json", "evaluation.json"):
            mlflow.log_artifact(str(folder / name))
    return metadata


def strongest(values: np.ndarray, names: list[str], count: int = TOP_SHAP) -> list[str]:
    """Par client, les ``count`` contributions les plus fortes en valeur absolue, en JSON, de la plus forte à la moins forte."""
    order = np.argsort(-np.abs(values), axis=1, kind="stable")[:, :count]
    return [json.dumps({names[index]: round(float(row[index]), 6) for index in chosen}) for row, chosen in zip(values, order)]


def score(folder: Path, clients: Path, model_folder: Path, output: Path, batch: int = 20_000) -> dict:
    """Scores de tous les clients, par lots. Écrit les 10 contributions les plus fortes, jamais toutes les colonnes."""
    model_folder = Path(model_folder)
    metadata = json.loads((model_folder / "model_metadata.json").read_text(encoding="utf-8"))
    if metadata["feature_version"] != FEATURE_VERSION_V2 or metadata["source"] != SOURCE:
        raise ValueError("Le modèle ne correspond pas au contrat AmEx v2.")
    if metadata["model_sha256"] != {algorithm: file_digest(model_path(model_folder, algorithm)) for algorithm in metadata["models"]}:
        raise ValueError("Le modèle ne correspond pas à l'empreinte du manifeste.")
    data, models, names = load(folder), read_models(model_folder, metadata["models"]), metadata["features"]
    columns, decision = columns_of(names), metadata["decision_config"]
    dates = pq.read_table(clients, columns=["customer_key", "prediction_at"]).sort_by("customer_key")
    if dates["customer_key"].to_pylist() != data["key"].tolist():
        raise ValueError("Les clients de la matrice et du jeu v1 diffèrent.")
    total, gap, writer, strength = len(data["key"]), 0.0, None, np.zeros(len(names))
    alerts, mean = 0, 0.0
    partial = output.with_suffix(".partiel")
    for start in range(0, total, batch):
        rows = np.arange(start, min(start + batch, total))
        x = take(data["matrix"], rows, columns)
        margins = mean_margin(models, x)
        shap = np.mean([contributions(algorithm, model, x) for algorithm, model in models.items()], axis=0)
        gap = max(gap, float(np.abs(shap.sum(axis=1) - margins).max()))
        if gap > 1e-3:
            raise ValueError("Les contributions SHAP ne reconstituent pas la marge du modèle.")
        p = sigmoid(margins)
        strength, alerts, mean = strength + np.abs(shap[:, :-1]).sum(axis=0), alerts + int((p >= metadata["threshold"]).sum()), mean + p.sum()
        constant = lambda value: pa.array([value] * len(rows))
        table = pa.table({"customer_key": data["key"][rows].tolist(), "prediction_at": dates["prediction_at"].slice(start, len(rows)).combine_chunks(),
                          "model_version": constant(metadata["model_version"]), "data_origin": constant(metadata["data_origin"]),
                          "feature_version": constant(FEATURE_VERSION_V2), "threshold": constant(metadata["threshold"]),
                          "decision_version": constant(decision["decision_version"]), "decision_fingerprint": constant(decision["fingerprint"]),
                          "probability": p, "risk_class": (p >= metadata["threshold"]).astype("int8"),
                          "shap_base_log_odds": shap[:, -1], "shap_top": strongest(shap[:, :-1], names)})
        writer = writer or pq.ParquetWriter(partial, table.schema, compression="zstd")
        writer.write_table(table)
        print(json.dumps({"clients": int(rows[-1]) + 1, "ecart_shap": gap}), flush=True)
    writer.close()
    partial.rename(output)
    order = np.argsort(-strength)[:30]
    return {"rows": total, "threshold": metadata["threshold"], "risk_class_1": alerts, "probability_mean": float(mean / total),
            "shap_max_gap": gap, "shap_mean_abs_log_odds": {names[index]: float(strength[index] / total) for index in order}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("search", "compare", "evaluate", "package", "score"))
    parser.add_argument("--matrix", type=Path, help="Dossier matrice écrit par models.default.history.")
    parser.add_argument("--output", type=Path, help="Nouvelle sortie, hors du dépôt.")
    parser.add_argument("--algorithm", choices=ALGORITHMS)
    parser.add_argument("--trials", type=int, default=MAX_TRIALS)
    parser.add_argument("--sample", type=int, default=40_000, help="Clients d'apprentissage tirés pour search.")
    parser.add_argument("--search", type=Path, nargs=2, metavar=("XGBOOST", "LIGHTGBM"), help="Résultats de search, pour compare.")
    parser.add_argument("--clients", type=Path, help="Jeu client v1.")
    parser.add_argument("--v1", type=Path, help="Dossier d'expérience v1.")
    parser.add_argument("--model-dir", type=Path, help="Dossier écrit par evaluate.")
    parser.add_argument("--code-revision")
    args = parser.parse_args()
    if args.command == "package":
        package(args.model_dir, load_config())
        return
    output = output_outside_repo(args.output)
    if output.exists() and args.command != "search":
        parser.error("Choisir une nouvelle sortie.")
    if args.command == "search":
        search(args.matrix, args.algorithm, args.trials, args.sample, output)
    elif args.command == "compare":
        compare(args.matrix, args.search, output)
    elif args.command == "score":
        report = score(args.matrix, args.clients, args.model_dir, output)
        output.with_suffix(".json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    else:
        if not re.fullmatch(r"[a-f0-9]{40}", args.code_revision or ""):
            parser.error("Indiquer le SHA Git complet du code exécuté.")
        evaluate(args.matrix, args.v1, args.clients, load_config(), output, args.code_revision)


if __name__ == "__main__":
    main()
