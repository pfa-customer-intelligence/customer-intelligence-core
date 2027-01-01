"""Churn KKBox v2 : étapes dans le temps, réglages, comparaison avec v1 (T37).

Trois étapes de même forme (mois d'expiration). Tout est choisi sur ``development`` ; ``test_a`` et ``test_b``
ne servent qu'une fois, avec la configuration figée ``configs/kkbox_churn_v2.json``.

Même règle de dates que ``dataset.partition`` : un label sert à l'apprentissage s'il est connu **avant** le début
de la validation, à la validation s'il est connu avant le début du test. ``test_kkbox_v2.py`` compare les deux.

Sous-commandes : ``search`` (réglages), ``single`` (chaque variable seule), ``ablation`` (retrait d'une famille),
``usage`` (mesure dans les conditions du score), ``evaluate`` (test d'une étape avec la configuration figée),
``package`` (manifeste et run MLflow du modèle adopté). Données et modèles restent hors du dépôt.
"""

import argparse
import json
import re
import time
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from sklearn.metrics import (
    average_precision_score, brier_score_loss, confusion_matrix, f1_score, log_loss, precision_score, recall_score,
    roc_auc_score,
)

from pipelines.feast.feature_definitions import FEATURE_FAMILIES_V2, FEATURE_VERSION_V2, FEATURES_V2

from .amount_reference import COLUMN, assign_bands, fit_bands
from .dataset import FEATURES as FEATURES_V1, HORIZON_DAYS, LABEL_VERSION
from .train import MODEL_PARAMS as V1_PARAMS, SEED, choose_threshold, decision_config, file_digest, output_outside_repo

CONFIG_PATH = Path(__file__).resolve().parent / "configs" / "kkbox_churn_v2.json"
TRAIN_MONTHS = 4
STAGES = {
    "development": {"train_end": "2016-06", "validation": "2016-08", "test": "2016-10"},
    "test_a": {"train_end": "2016-09", "validation": "2016-11", "test": "2017-01"},
    "test_b": {"train_end": "2016-10", "validation": "2016-12", "test": "2017-02"},
}
#: Trou de la source : le moyen de paiement 39 a environ 75 000 transactions par mois, moins de 2 000 de février à
#: juin 2016. Un renouvellement n'y est pas observable : ces expirations ne servent pas à l'apprentissage (v1 et v2).
SOURCE_GAP = {"payment_method_id": 39, "first_expiry": "2016-02-01", "last_expiry": "2016-06-30"}
ALGORITHMS = ("xgboost", "lightgbm")
MAX_ROUNDS, PATIENCE, MAX_TRIALS = 1500, 50, 30
THREADS = 8
TOP_SHARES = (0.05, 0.10)


def stage_plan(name: str) -> dict:
    """Mois et dates de transition d'une étape ; la validation commence la veille de sa première expiration."""
    stage = STAGES[name]
    start = lambda month: pd.Timestamp(f"{month}-01", tz="UTC") - pd.Timedelta(days=1)
    last = pd.Period(stage["train_end"], freq="M")
    end = (pd.Period(stage["test"], freq="M") + 1).to_timestamp().tz_localize("UTC")
    return {"train_months": [str(last - shift) for shift in reversed(range(TRAIN_MONTHS))],
            "validation_month": stage["validation"], "test_month": stage["test"],
            "validation_start": start(stage["validation"]), "test_start": start(stage["test"]),
            # Dernière expiration du mois, plus les 30 jours d'attente.
            "evaluation_at": end - pd.Timedelta(days=1) + pd.Timedelta(days=30)}


def load(folder: Path, months, before=None, through=None, sample: float = 1.0, skip_gap: bool = False) -> dict:
    """Lignes dont le label est connu à temps, en ``float32``. ``sample`` : part des membres, tirée sur leur clé.

    Un fichier par mois d'expiration : clés, label, variables v2. ``skip_gap`` écarte les labels non observables
    (``SOURCE_GAP``). Renvoie aussi le nombre de labels trop tardifs et de labels écartés.
    """
    connection = duckdb.connect()
    connection.execute("SET memory_limit='1500MB'; SET threads=4; SET TimeZone='UTC'")
    blocks, labels, members, late, gaps = [], [], [], 0, 0
    gap = (f"(payment_method_id IS NOT DISTINCT FROM {SOURCE_GAP['payment_method_id']} AND expires_at >= '{SOURCE_GAP['first_expiry']}' "
           f"AND expires_at < DATE '{SOURCE_GAP['last_expiry']}' + 1)") if skip_gap else "false"
    for month in months:
        path = str(Path(folder) / f"{month}.parquet")
        rule, value = ("label_known_at < ?", before) if before is not None else ("label_known_at <= ?", through)
        gaps += connection.execute(f"SELECT count(*) FROM '{path}' WHERE {rule} AND {gap}", [value]).fetchone()[0]
        kept = f"{rule} AND NOT {gap} AND hash(customer_key) % 1000 < {round(sample * 1000)}"
        late += connection.execute(f"SELECT count(*) FROM '{path}' WHERE NOT ({rule})", [value]).fetchone()[0]
        columns = ", ".join(f"{name}::FLOAT AS {name}" for name in FEATURES_V2)
        found = connection.execute(
            f"SELECT (hash(customer_key) >> 1)::BIGINT AS member, is_churn::TINYINT AS y, {columns} FROM '{path}' "
            f"WHERE {kept} ORDER BY customer_key, prediction_at", [value]).fetchnumpy()
        plain = lambda name: np.ma.filled(found.pop(name), np.nan)
        members.append(np.asarray(found.pop("member")))
        labels.append(np.asarray(found.pop("y")))
        blocks.append(np.column_stack([plain(name).astype("float32", copy=False) for name in FEATURES_V2]))
    connection.close()
    return {"x": np.concatenate(blocks), "y": np.concatenate(labels).astype("int8"),
            "member": np.concatenate(members), "late_labels": late, "unobservable_labels": gaps}


def load_stage(folder: Path, name: str, parts=("train", "validation", "test"), sample: float = 1.0) -> dict:
    plan = stage_plan(name)
    requests = {"train": dict(months=plan["train_months"], before=plan["validation_start"], sample=sample, skip_gap=True),
                "validation": dict(months=[plan["validation_month"]], before=plan["test_start"]),
                "test": dict(months=[plan["test_month"]], through=plan["evaluation_at"])}
    return {part: load(folder, **requests[part]) for part in parts}


def columns_of(names) -> list[int]:
    return [FEATURES_V2.index(name) for name in names]


def fit(algorithm: str, params: dict, rounds: int, train, validation=None, threads: int = THREADS):
    """Entraîne ; avec ``validation``, arrêt anticipé sur sa log loss. Renvoie (prédiction, tours retenus, modèle)."""
    (x, y), names = train, None
    if algorithm == "xgboost":
        import xgboost as xgb

        data = xgb.QuantileDMatrix(x, y)
        settings = {"objective": "binary:logistic", "eval_metric": "logloss", "tree_method": "hist", "seed": SEED,
                    "nthread": threads, **params}
        extra = {}
        if validation is not None:
            extra = {"evals": [(xgb.QuantileDMatrix(*validation, ref=data), "validation")],
                     "early_stopping_rounds": PATIENCE, "verbose_eval": False}
        model = xgb.train(settings, data, rounds, **extra)
        kept = model.best_iteration + 1 if validation is not None else rounds
        return lambda values: model.inplace_predict(values, iteration_range=(0, kept)), kept, model
    import lightgbm as lgb

    settings = {"objective": "binary", "metric": "binary_logloss", "seed": SEED, "num_threads": threads, "verbose": -1,
                "deterministic": True, "force_row_wise": True, **params}
    data = lgb.Dataset(x, y, free_raw_data=True)
    extra = {}
    if validation is not None:
        extra = {"valid_sets": [lgb.Dataset(*validation, reference=data)], "callbacks": [lgb.early_stopping(PATIENCE, verbose=False)]}
    model = lgb.train(settings, data, rounds, **extra)
    kept = model.best_iteration if validation is not None else rounds
    return lambda values: model.predict(values, num_iteration=kept, num_threads=threads), kept, model


def v1_model(x, y):
    """Réglages de v1 inchangés (``train.MODEL_PARAMS``), ses quatre variables."""
    from xgboost import XGBClassifier

    model = XGBClassifier(**{**V1_PARAMS, "n_jobs": THREADS})
    model.fit(pd.DataFrame(x[:, columns_of(FEATURES_V1)], columns=FEATURES_V1), y)
    return lambda values: model.predict_proba(
        pd.DataFrame(values[:, columns_of(FEATURES_V1)], columns=FEATURES_V1))[:, 1]


def calibration(y, p, bins: int = 10) -> dict:
    """Dix groupes de même taille, du moins au plus risqué ; écart moyen pondéré (ECE)."""
    groups = np.array_split(np.argsort(p, kind="stable"), bins)
    predicted, observed = ([float(np.mean(values[g])) for g in groups] for values in (p, y))
    sizes = [len(g) for g in groups]
    return {"mean_probability": predicted, "observed_fraction": observed,
            "ece": float(np.average(np.abs(np.subtract(predicted, observed)), weights=sizes))}


def top_capture(y, p, share: float) -> float:
    """Part des départs parmi les ``share`` abonnés les plus à risque ; égalités à la limite partagées au prorata."""
    count = int(round(share * len(y)))
    limit = np.partition(p, len(p) - count)[len(p) - count]
    above, tied = p > limit, p == limit
    return float((y[above].sum() + y[tied].mean() * (count - above.sum())) / y.sum())


def measure(y, p, threshold: float) -> dict:
    y, p = np.asarray(y, dtype="float64"), np.asarray(p, dtype="float64")
    alerts = p >= threshold
    return {"rows": int(len(y)), "churn_count": int(y.sum()), "prevalence": float(y.mean()), "threshold": float(threshold),
            "roc_auc": float(roc_auc_score(y, p)), "average_precision": float(average_precision_score(y, p)),
            "precision": float(precision_score(y, alerts, zero_division=0)), "recall": float(recall_score(y, alerts)),
            "f1": float(f1_score(y, alerts)), "log_loss": float(log_loss(y, np.clip(p, 1e-7, 1 - 1e-7))),
            "brier": float(brier_score_loss(y, p)), "mean_probability": float(p.mean()),
            **{f"captured_top_{round(share * 100)}": top_capture(y, p, share) for share in TOP_SHARES},
            "confusion_matrix": confusion_matrix(y, alerts).tolist(), "calibration": calibration(y, p)}


class WeightedRanking:
    """PR-AUC et ROC-AUC pondérées, tri fait une seule fois : rend le rééchantillonnage rapide."""

    def __init__(self, y, p):
        self.order = np.argsort(-p, kind="stable")
        ranked = p[self.order]
        self.ends = np.append(np.flatnonzero(np.diff(ranked)), len(p) - 1)  # fin de chaque groupe d'égalités
        self.y = np.asarray(y, dtype="float64")[self.order]

    def scores(self, weights):
        w = weights[self.order]
        positives, total = np.cumsum(w * self.y)[self.ends], np.cumsum(w)[self.ends]
        gained = np.diff(positives, prepend=0.0)
        precision = np.divide(positives, total, out=np.zeros_like(total), where=total > 0)
        negatives = total - positives
        area = np.sum(np.diff(negatives, prepend=0.0) * (positives - gained / 2))
        return np.sum(gained * precision) / positives[-1], area / (positives[-1] * negatives[-1])


def bootstrap_difference(y, members, new, old, threshold_new, threshold_old, draws: int = 1000, seed: int = SEED) -> dict:
    """Écart nouveau moins ancien, membres tirés avec remise ; intervalle à 95 % (percentiles)."""
    y, new, old = (np.asarray(values, dtype="float64") for values in (y, new, old))
    groups, code = np.unique(members, return_inverse=True)
    ranks, rng = (WeightedRanking(y, new), WeightedRanking(y, old)), np.random.default_rng(seed)
    squares = (new - y) ** 2 - (old - y) ** 2
    loss = lambda p: -np.where(y == 1, np.log(np.clip(p, 1e-7, 1)), np.log(np.clip(1 - p, 1e-7, 1)))
    losses = loss(new) - loss(old)
    alerts = (new >= threshold_new, old >= threshold_old)

    def f1(w, alert):
        return 2 * np.sum(w * y * alert) / (np.sum(w * alert) + np.sum(w * y))

    def differences(w):
        (ap_new, roc_new), (ap_old, roc_old) = (rank.scores(w) for rank in ranks)
        total, positives = w.sum(), np.sum(w * y)
        recall = [np.sum(w * y * alert) / positives for alert in alerts]
        return (ap_new - ap_old, roc_new - roc_old, np.sum(w * squares) / total, np.sum(w * losses) / total,
                f1(w, alerts[0]) - f1(w, alerts[1]), recall[0] - recall[1])

    names = ("average_precision", "roc_auc", "brier", "log_loss", "f1", "recall")
    point = differences(np.ones(len(y)))
    drawn = np.array([differences(np.bincount(rng.integers(0, len(groups), len(groups)), minlength=len(groups))[code]
                                  .astype("float64")) for _ in range(draws)])
    low, high = np.percentile(drawn, [2.5, 97.5], axis=0)
    return {"draws": draws, "members": int(len(groups)), "interval": 0.95,
            **{name: {"difference": float(point[i]), "low": float(low[i]), "high": float(high[i])}
               for i, name in enumerate(names)}}


def adoption(stages: dict) -> dict:
    """Critère fixé avant les tests : PR-AUC meilleure sur A et B (intervalle au-dessus de 0), Brier pas moins bon."""
    checks = {name: {"pr_auc_better": stage["difference_v2_v1"]["average_precision"]["low"] > 0,
                     "brier_not_worse": stage["models"]["v2"]["test"]["brier"] <= stage["models"]["v1"]["test"]["brier"]}
              for name, stage in stages.items()}
    complete = set(stages) == {"test_a", "test_b"}
    return {"checks": checks, "adopted": complete and all(all(check.values()) for check in checks.values())}


def trial_settings(algorithm: str, rng) -> dict:
    """Un tirage dans l'espace de recherche, fixé avant les essais."""
    log = lambda low, high: float(np.exp(rng.uniform(np.log(low), np.log(high))))
    if algorithm == "xgboost":
        return {"max_depth": int(rng.integers(4, 11)), "learning_rate": log(0.04, 0.2), "min_child_weight": log(1, 300),
                "subsample": float(rng.uniform(0.6, 1)), "colsample_bytree": float(rng.uniform(0.4, 1)),
                "reg_lambda": log(0.5, 50), "gamma": float(rng.choice([0, 0, 1, 5])), "max_bin": 256}
    return {"num_leaves": int(round(log(15, 400))), "learning_rate": log(0.04, 0.2), "min_data_in_leaf": int(round(log(50, 3000))),
            "bagging_fraction": float(rng.uniform(0.6, 1)), "bagging_freq": 1, "feature_fraction": float(rng.uniform(0.4, 1)),
            "lambda_l2": log(0.1, 50), "max_bin": 255}


def search(folder: Path, algorithm: str, trials: int, sample: float, output: Path) -> None:
    """Essais sur ``development`` : arrêt anticipé sur août 2016, classement sur la PR-AUC d'octobre 2016."""
    if trials > MAX_TRIALS:
        raise ValueError(f"{MAX_TRIALS} essais au plus par algorithme.")
    data = load_stage(folder, "development", sample=sample)
    train, validation, test = (data[name] for name in ("train", "validation", "test"))
    rng, rows = np.random.default_rng(SEED), []
    for number in range(trials):
        params, started = trial_settings(algorithm, rng), time.time()
        predict, rounds, _ = fit(algorithm, params, MAX_ROUNDS, (train["x"], train["y"]), (validation["x"], validation["y"]))
        scores = {name: predict(part["x"]) for name, part in (("validation", validation), ("test", test))}
        rows.append({"trial": number, "params": params, "rounds": rounds, "seconds": round(time.time() - started, 1),
                     **{f"{name}_{key}": value for name, part in (("validation", validation), ("test", test))
                        for key, value in (("average_precision", float(average_precision_score(part["y"], scores[name]))),
                                           ("log_loss", float(log_loss(part["y"], scores[name].astype("float64")))))}})
        print(json.dumps(rows[-1]), flush=True)
        output.write_text(json.dumps({"algorithm": algorithm, "member_sample": sample, "train_rows": len(train["y"]),
                                      "trials": rows}, indent=2) + "\n", encoding="utf-8")


def single(folder: Path, output: Path, sample: float = 0.3) -> None:
    """Chaque variable seule : petit modèle appris sur ``development``, mesuré sur août et octobre 2016."""
    data = load_stage(folder, "development", sample=sample)
    params = {"num_leaves": 15, "learning_rate": 0.1, "min_data_in_leaf": 200}
    report = {"prevalence": {name: float(data[name]["y"].mean()) for name in ("validation", "test")}, "features": {}}
    for index, name in enumerate(FEATURES_V2):
        predict, _, _ = fit("lightgbm", params, 40, (data["train"]["x"][:, [index]], data["train"]["y"]))
        report["features"][name] = {
            "missing_share": float(np.isnan(data["train"]["x"][:, index]).mean()),
            **{f"{part}_{metric.__name__}": float(metric(data[part]["y"], predict(data[part]["x"][:, [index]])))
               for part in ("validation", "test") for metric in (roc_auc_score, average_precision_score)}}
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def ablation(folder: Path, config: dict, output: Path, sample: float = 1.0) -> None:
    """Retire une famille à la fois ; mêmes réglages, arrêt anticipé sur août, mesure sur octobre 2016."""
    data = load_stage(folder, "development", sample=sample)
    used = config["features"]
    cases = {"toutes": used, **{family: [name for name in used if name not in names]
                                for family, names in FEATURE_FAMILIES_V2.items() if set(names) & set(used)}}
    report = {}
    for case, names in cases.items():
        columns = columns_of(names)
        predict, rounds, _ = fit(config["algorithm"], config["params"], MAX_ROUNDS, (data["train"]["x"][:, columns], data["train"]["y"]),
                                 (data["validation"]["x"][:, columns], data["validation"]["y"]))
        scores = predict(data["test"]["x"][:, columns])
        report[case] = {"features": len(names), "rounds": rounds, "roc_auc": float(roc_auc_score(data["test"]["y"], scores)),
                        "average_precision": float(average_precision_score(data["test"]["y"], scores)),
                        "brier": float(brier_score_loss(data["test"]["y"], scores))}
        print(case, json.dumps(report[case]), flush=True)
        output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def usage(folder: Path, path: Path, config: dict, output: Path) -> None:
    """Modèles de ``development`` mesurés dans les conditions du score : 0 à 30 jours avant l'expiration."""
    data = load_stage(folder, "development", parts=("train",))["train"]
    columns = columns_of(config["features"])
    predict, _, _ = fit(config["algorithm"], config["params"], config["rounds"], (data["x"][:, columns], data["y"]))
    old = v1_model(data["x"], data["y"])
    part = load(Path(path).parent, [Path(path).stem], through=pd.Timestamp("2100-01-01", tz="UTC"))
    with duckdb.connect() as connection:
        connection.execute("SET TimeZone='UTC'")
        days = connection.execute(f"SELECT date_diff('day', prediction_at, expires_at) AS d FROM '{path}' "
                                  "ORDER BY customer_key, prediction_at").fetchnumpy()["d"]
    scores, report = {"v2": predict(part["x"][:, columns]), "v1": old(part["x"])}, {"rows": len(days)}
    for label, low, high in (("0-30", 0, 30), ("0-1", 0, 1), ("2-7", 2, 7), ("8-14", 8, 14), ("15-22", 15, 22), ("23-30", 23, 30)):
        kept = (days >= low) & (days <= high)
        report[label] = {"rows": int(kept.sum()), "prevalence": float(part["y"][kept].mean()), **{
            key: {"average_precision": float(average_precision_score(part["y"][kept], p[kept])),
                  "roc_auc": float(roc_auc_score(part["y"][kept], p[kept])), "mean_probability": float(p[kept].mean()),
                  "brier": float(brier_score_loss(part["y"][kept], p[kept]))} for key, p in scores.items()}}
        print(label, json.dumps(report[label]), flush=True)
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def load_config(path: Path = CONFIG_PATH) -> dict:
    config = json.loads(Path(path).read_text(encoding="utf-8"))
    if config["feature_version"] != FEATURE_VERSION_V2 or config["label_version"] != LABEL_VERSION:
        raise ValueError("Configuration d'une autre version de variables ou de labels.")
    if not set(config["features"]) <= set(FEATURES_V2) or config["algorithm"] not in ALGORITHMS:
        raise ValueError("Variables ou algorithme inconnus.")
    if (config["train_months"], config["stages"], config["source_gap"]) != (TRAIN_MONTHS, STAGES, SOURCE_GAP):
        raise ValueError("Les étapes du code et de la configuration figée diffèrent.")
    return config


def evaluate(folder: Path, name: str, config: dict, output: Path, code_revision: str, draws: int = 1000) -> dict:
    """Entraîne v1, v2 et la référence sur la même étape ; seuils pris sur sa validation ; mesure son test."""
    output.mkdir(parents=True)
    plan, data = stage_plan(name), load_stage(folder, name)
    train, validation, test = (data[part] for part in ("train", "validation", "test"))
    columns = columns_of(config["features"])
    predict, _, model = fit(config["algorithm"], config["params"], config["rounds"], (train["x"][:, columns], train["y"]))
    # Un abonné sans ligne avant la demande n'a pas de montant : 0, comme dans l'extraction v1 (0 à 11 lignes par mois).
    amount = lambda part: np.nan_to_num(part["x"][:, FEATURES_V2.index(COLUMN)], nan=0.0)
    edges, rates = fit_bands(amount(train), train["y"])
    models = {"v2": lambda part: predict(part["x"][:, columns]), "v1": None,
              "amount_bands": lambda part: rates[assign_bands(amount(part), edges)]}
    old = v1_model(train["x"], train["y"])
    models["v1"] = lambda part: old(part["x"])
    report = {"stage": name, "code_revision": code_revision, "feature_version": FEATURE_VERSION_V2, "label_version": LABEL_VERSION,
              "plan": {key: value.isoformat() if isinstance(value, pd.Timestamp) else value for key, value in plan.items()},
              "rows": {part: {"rows": len(data[part]["y"]), "churn_count": int(data[part]["y"].sum()),
                              "late_labels": data[part]["late_labels"],
                              "unobservable_labels": data[part]["unobservable_labels"]} for part in data}, "models": {}}
    scores = {}
    for key, predictor in models.items():
        on_validation, scores[key] = predictor(validation), predictor(test)
        threshold = choose_threshold(validation["y"], on_validation)
        report["models"][key] = {"validation": measure(validation["y"], on_validation, threshold),
                                 "test": measure(test["y"], scores[key], threshold)}
    limit = lambda key: report["models"][key]["test"]["threshold"]
    report["difference_v2_v1"] = bootstrap_difference(test["y"], test["member"], scores["v2"], scores["v1"], limit("v2"), limit("v1"), draws)
    path = output / ("model.ubj" if config["algorithm"] == "xgboost" else "model.txt")
    model.save_model(str(path))
    report["model_sha256"] = file_digest(path)
    np.savez_compressed(output / "scores.npz", y=test["y"], member=test["member"], **scores)
    (output / "evaluation.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def package(folders: dict, config: dict, data_origin: str = "observed") -> dict:
    """Rend publiable le modèle de ``test_b`` : manifeste lu par ``score.py`` et run MLflow. Refuse un modèle non adopté."""
    import mlflow

    reports = {name: json.loads((Path(folder) / "evaluation.json").read_text(encoding="utf-8")) for name, folder in folders.items()}
    decision = adoption(reports)
    if not decision["adopted"]:
        raise ValueError("v2 n'est pas adopté : v1 reste publié.")
    report, folder = reports["test_b"], Path(folders["test_b"]).resolve()
    model = folder / ("model.ubj" if config["algorithm"] == "xgboost" else "model.txt")
    if file_digest(model) != report["model_sha256"]:
        raise ValueError("Le modèle ne correspond pas à l'évaluation.")
    threshold = report["models"]["v2"]["test"]["threshold"]
    metadata = {"source": "kkbox", "data_origin": data_origin, "feature_version": config["feature_version"],
                "label_version": config["label_version"], "features": config["features"], "algorithm": config["algorithm"],
                "params": config["params"], "rounds": config["rounds"], "horizon_days_after_expiration": HORIZON_DAYS,
                "code_revision": report["code_revision"], "threshold": threshold, "plan": report["plan"], "cohorts": report["rows"],
                "decision_config": decision_config(config["algorithm"], threshold), "adoption": decision["checks"],
                "model_sha256": report["model_sha256"]}
    mlflow.set_tracking_uri(f"sqlite:///{(folder / 'tracking.db').as_posix()}")
    experiment = mlflow.create_experiment("t37-kkbox-churn-v2", artifact_location=(folder / "artifacts").as_uri())
    with mlflow.start_run(experiment_id=experiment) as run:
        metadata["model_version"] = run.info.run_id
        (folder / "model_metadata.json").write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        mlflow.log_params({**config["params"], **{key: metadata[key] for key in (
            "source", "data_origin", "feature_version", "label_version", "algorithm", "rounds", "code_revision", "threshold")},
            "decision_version": metadata["decision_config"]["decision_version"]})
        for stage, content in reports.items():
            mlflow.log_metrics({f"{stage}_{key}_{name}": value for key, parts in content["models"].items()
                                for name, value in parts["test"].items() if isinstance(value, (int, float))})
        for name in (model.name, "model_metadata.json", "evaluation.json"):
            mlflow.log_artifact(str(folder / name))
    return metadata


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("search", "single", "ablation", "usage", "evaluate", "package"))
    parser.add_argument("--months", type=Path, help="Dossier : un Parquet par mois d'expiration.")
    parser.add_argument("--output", type=Path, help="Nouvelle sortie, hors du dépôt.")
    parser.add_argument("--test-a", type=Path, help="Dossier écrit par evaluate, étape test_a.")
    parser.add_argument("--test-b", type=Path, help="Dossier écrit par evaluate, étape test_b : modèle à publier.")
    parser.add_argument("--algorithm", choices=ALGORITHMS)
    parser.add_argument("--trials", type=int, default=MAX_TRIALS)
    parser.add_argument("--sample", type=float, default=1.0, help="Part des membres d'apprentissage.")
    parser.add_argument("--usage-file", type=Path, help="Fichier joint issu de cohorts.py --usage-at.")
    parser.add_argument("--stage", choices=STAGES)
    parser.add_argument("--config", type=Path, default=CONFIG_PATH)
    parser.add_argument("--code-revision")
    args = parser.parse_args()
    if args.command == "package":
        package({"test_a": args.test_a, "test_b": args.test_b}, load_config(args.config))
        return
    if args.months is None or args.output is None:
        parser.error("Indiquer --months et --output.")
    output = output_outside_repo(args.output)
    if output.exists():
        parser.error("Choisir une nouvelle sortie.")
    if args.command == "search":
        search(args.months, args.algorithm, args.trials, args.sample, output)
    elif args.command == "single":
        single(args.months, output, args.sample)
    elif args.command == "ablation":
        ablation(args.months, json.loads(args.config.read_text(encoding="utf-8")), output, args.sample)
    elif args.command == "usage":
        usage(args.months, args.usage_file, json.loads(args.config.read_text(encoding="utf-8")), output)
    else:
        if not re.fullmatch(r"[a-f0-9]{40}", args.code_revision or ""):
            parser.error("Indiquer le SHA Git complet du code exécuté.")
        evaluate(args.months, args.stage, load_config(args.config), output, args.code_revision)


if __name__ == "__main__":
    main()
