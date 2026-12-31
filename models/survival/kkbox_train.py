"""Survie KKBox : Kaplan-Meier (référence) et Cox avec entrée retardée, évalués une fois sur le test.

Protocole ``kkbox_survival_v1`` :

1. **durée** : jours depuis l'inscription jusqu'au premier départ observé (``kkbox.build_durations`` :
   expiration sans renouvellement dans les 30 jours) ou jusqu'à la censure, dernière expiration dont
   la fenêtre de 30 jours est couverte ;
2. **entrée retardée** (troncature à gauche) : jours entre l'inscription et la première transaction
   observée. Un membre inscrit en 2010 et vu à partir de 2015 n'est compté à risque qu'à partir de
   2015 : les fichiers ne montrent pas ceux qui sont partis avant ;
3. **variables** connues à l'entrée seulement : la première transaction observée et la fiche membre ;
4. découpage 60/20/20 par membre, stratifié sur l'événement, graine 42 ; transformations ajustées sur
   l'apprentissage ; pénalité choisie sur la validation (Brier moyen aux trois horizons), puis figée : le
   C-index ne voit que le rang, il ne distingue pas un modèle trop pénalisé ;
5. risque de base de Breslow avec l'ensemble à risque {entrée < t <= durée} ;
6. contrôle bloquant des départs prédits sur l'apprentissage ;
7. test utilisé une seule fois.

**Coefficients.** lifelines parcourt tout l'effectif à chaque durée quand ``entry_col`` est fourni : son
temps croît avec le carré du nombre de membres. ``fit_cox`` maximise la même vraisemblance partielle
(ex aequo selon Breslow) par Newton, en un passage par itération ; un test le compare à lifelines.

**Évaluation.** La censure est administrative : la même date de fin pour tous. Un membre entré au moins
h jours avant cette date est donc suivi jusqu'à h, et son départ avant h est connu sans pondération.
C-index entre membres à risque au même moment ; à 90, 180 et 365 jours après l'entrée : probabilité
moyenne prédite contre taux observé, Brier et calibration par tranche de risque.
"""

import argparse
import importlib
import json
import pickle
import platform
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from .dataset import SEED, SPLIT_FRACTIONS, build_preprocessor, partition_counts, split, typed_features
from .kkbox import DURATION_UNIT, _dates, build_durations
from .train import (
    CALIBRATION_BINS, EXPECTED_EVENTS_TOLERANCE, PENALIZERS, PREDICTED_DEPARTURES_TOLERANCE, StepFunction,
    breslow_cumulative_hazard, calibration_by_risk, file_digest, kaplan_meier, output_outside_repo, truncated_c_index,
)

SOURCE = "kkbox"
DATA_ORIGIN = "observed"
SURVIVAL_VERSION = "kkbox_survival_v1"
FEATURE_VERSION = "kkbox_survival_features_v1"
HORIZONS_DAYS = (90, 180, 365)
SAMPLE_SIZE = 200_000
MODEL_FILE = "model.pkl"
REFERENCE_NAME = "kaplan_meier"
CANDIDATE_NAME = "cox"
EXPERIMENT_NAME = "t33-kkbox-survival-v1"

NUMERIC_FEATURES = ["age", "payment_plan_days", "plan_list_price", "actual_amount_paid"]
CATEGORICAL_FEATURES = ["payment_method_id", "is_auto_renew", "city", "gender", "registered_via"]
FEATURES = NUMERIC_FEATURES + CATEGORICAL_FEATURES
#: Colonnes écartées, avec le motif.
EXCLUDED_FROM_FEATURES = {
    "msno": "identifiant",
    "registration_init_time": "origine de la durée : fixe aussi la durée maximale observable",
    "transaction_date": "date d'entrée : fixe la durée de suivi restante",
    "entry": "ancienneté à l'entrée : fait partie de la durée",
    "membership_expire_date": "première date de départ possible",
    "is_cancel": "connu après l'entrée (les transactions annulées ne fixent pas l'entrée)",
    "transactions suivantes": "connues après l'entrée",
    "user_logs": "écoutes postérieures à l'entrée",
    "is_churn": "cible publiée",
}
TRANSACTION_COLUMNS = ["msno", "transaction_date", "membership_expire_date", "is_cancel", "payment_method_id",
                       "payment_plan_days", "plan_list_price", "actual_amount_paid", "is_auto_renew"]
MEMBER_COLUMNS = ["msno", "registration_init_time", "city", "bd", "gender", "registered_via"]


def sample_members(population, size: int = SAMPLE_SIZE, seed: int = SEED) -> np.ndarray:
    """Échantillon fixe : tirage sans remise dans la population triée, donc indépendant de l'ordre lu."""
    ordered = np.sort(np.asarray(population, dtype=object).astype(str))
    if len(ordered) <= size:
        return ordered
    return np.sort(np.random.default_rng(seed).choice(ordered, size=size, replace=False))


def entry_features(transactions: pd.DataFrame, members: pd.DataFrame) -> pd.DataFrame:
    """Première transaction non annulée et fiche de chaque membre : tout ce que le modèle peut voir.

    À date égale, l'expiration la plus lointaine puis l'ordre des valeurs départagent : le résultat ne
    dépend pas de l'ordre des lignes.
    """
    frame = transactions.loc[pd.to_numeric(transactions["is_cancel"], errors="coerce").eq(0), TRANSACTION_COLUMNS].copy()
    frame["msno"] = frame["msno"].astype(str)
    for name in ("transaction_date", "membership_expire_date"):
        frame[name] = _dates(frame[name])
    details = ["payment_method_id", "payment_plan_days", "plan_list_price", "actual_amount_paid", "is_auto_renew"]
    frame = frame.sort_values(["msno", "transaction_date", "membership_expire_date", *details],
                              ascending=[True, True, False, *[True] * len(details)], kind="stable")
    first = frame.drop_duplicates("msno")[["msno", "transaction_date", *details]]
    first = first.rename(columns={"transaction_date": "entry_at"})
    profile = members[MEMBER_COLUMNS].assign(msno=members["msno"].astype(str)).drop_duplicates("msno")
    profile = profile.rename(columns={"bd": "age"})
    profile["registration_init_time"] = _dates(profile["registration_init_time"])
    return first.merge(profile, on="msno", how="left").reset_index(drop=True)


def survival_frame(transactions: pd.DataFrame, members: pd.DataFrame,
                   coverage_through=None) -> tuple[pd.DataFrame, dict]:
    """Une ligne par membre suivi : clé, ``entry_at``, ``entry``, ``duration``, ``event``, variables."""
    durations, report = build_durations(transactions, members, coverage_through)
    known = entry_features(transactions, members)
    known["customer_key"] = "kkbox:" + known["msno"]
    frame = durations.merge(known[["customer_key", "entry_at", *FEATURES]], on="customer_key", how="left",
                            validate="one_to_one")
    raw_entry = (frame["entry_at"] - frame["registration_at"]).dt.days
    frame["entry"] = raw_entry.clip(lower=0).astype("float64")
    frame["duration"] = frame["duration_days"].astype("float64")
    followed = frame["duration"] > frame["entry"]
    report.update(trains_model=True, members_entering_before_registration=int(raw_entry.lt(0).sum()),
                  members_without_follow_up=int((~followed).sum()), members_followed=int(followed.sum()))
    columns = ["customer_key", "entry_at", "entry", "duration", "event", *FEATURES]
    return frame.loc[followed, columns].reset_index(drop=True), report


def fit_preprocessor(training: pd.DataFrame):
    return build_preprocessor(NUMERIC_FEATURES, CATEGORICAL_FEATURES).fit(
        typed_features(training, NUMERIC_FEATURES, CATEGORICAL_FEATURES))


def transform(preprocessor, frame: pd.DataFrame) -> pd.DataFrame:
    matrix = preprocessor.transform(typed_features(frame, NUMERIC_FEATURES, CATEGORICAL_FEATURES))
    matrix.index = frame.index
    return matrix.astype("float64")


def fit_cox(matrix: pd.DataFrame, part: pd.DataFrame, penalizer: float, max_iterations: int = 50,
            tolerance: float = 1e-9) -> pd.Series:
    """Coefficients de Cox avec entrée retardée, ex aequo selon Breslow, pénalité ridge.

    Maximise ``(log-vraisemblance partielle) / n - penalizer / 2 × |b|²``. Avec A_i l'accroissement du
    risque cumulé de base pendant que i est à risque, le gradient vaut ``Σ_départs x_i - Σ_i r_i A_i x_i``
    et l'information ``X' diag(r A) X - Σ_t d_t m_t m_t'`` où m_t est la moyenne pondérée des x à risque.
    """
    x = matrix.to_numpy(dtype="float64")
    entry, duration = part["entry"].to_numpy(dtype="float64"), part["duration"].to_numpy(dtype="float64")
    event = part["event"].to_numpy(dtype=bool)
    count, width = x.shape
    times, deaths = np.unique(duration[event], return_counts=True)
    # i est à risque aux temps d'indices [start, stop[ : entrée < t <= durée.
    start = np.searchsorted(times, entry, side="right")
    stop = np.searchsorted(times, duration, side="right")
    observed = x[event].sum(axis=0)

    def over_risk_sets(values):
        """Somme de ``values`` sur l'ensemble à risque de chaque temps."""
        steps = (np.bincount(start, weights=values, minlength=len(times) + 1)
                 - np.bincount(stop, weights=values, minlength=len(times) + 1))
        return np.cumsum(steps)[:len(times)]

    def evaluate(beta):
        linear = x @ beta
        shift = linear.max()  # évite un dépassement de capacité ; sans effet sur les rapports
        risk = np.exp(linear - shift)
        total = over_risk_sets(risk)
        value = linear[event].sum() - (deaths * (np.log(total) + shift)).sum()
        return value / count - penalizer / 2 * beta @ beta, risk, total

    beta = np.zeros(width)
    value, risk, total = evaluate(beta)
    for _ in range(max_iterations):
        hazard = np.concatenate([[0.0], np.cumsum(deaths / total)])
        weight = risk * (hazard[np.maximum(stop, start)] - hazard[start])
        means = np.column_stack([over_risk_sets(risk * x[:, j]) for j in range(width)]) / total[:, None]
        gradient = (observed - x.T @ weight) / count - penalizer * beta
        information = (x.T @ (x * weight[:, None]) - means.T @ (means * deaths[:, None])) / count
        step = np.linalg.solve(information + penalizer * np.eye(width), gradient)
        scale = 1.0
        while True:
            candidate = evaluate(beta + scale * step)
            if candidate[0] >= value - 1e-12 or scale < 1e-6:
                break
            scale /= 2
        beta = beta + scale * step
        gain, (value, risk, total) = candidate[0] - value, candidate
        if np.abs(scale * step).max() < tolerance or 0 <= gain < 1e-14:
            return pd.Series(beta, index=matrix.columns)
    raise ValueError("Cox : pas de convergence.")


@dataclass
class KkboxSurvivalModel:
    """Artefact : transformations, coefficients, risque de base, Kaplan-Meier de référence."""

    preprocessor: object
    coefficients: pd.Series
    baseline: StepFunction
    kaplan_meier: StepFunction
    penalizer: float
    max_training_duration: float

    def relative_risk(self, frame: pd.DataFrame) -> np.ndarray:
        return np.exp(transform(self.preprocessor, frame).to_numpy() @ self.coefficients.to_numpy())


def horizon_outcomes(part: pd.DataFrame, horizon: int, end_of_follow_up: pd.Timestamp) -> tuple[pd.DataFrame, np.ndarray]:
    """Membres suivis au moins ``horizon`` jours après leur entrée, et leur départ avant ce terme (0 ou 1)."""
    complete = part["entry_at"] + pd.Timedelta(days=horizon) <= end_of_follow_up
    kept = part.loc[complete]
    departed = kept["event"].eq(1) & (kept["duration"] <= kept["entry"] + horizon)
    return kept, departed.to_numpy(dtype="float64")


def departure_probability(baseline: StepFunction, entry, horizon: int, risk) -> np.ndarray:
    """1 - S(entrée + h) / S(entrée) = 1 - exp(-(H0(entrée + h) - H0(entrée)) × risque relatif)."""
    entry = np.asarray(entry, dtype="float64")
    return -np.expm1(-(baseline.at(entry + horizon) - baseline.at(entry)) * np.asarray(risk, dtype="float64"))


def reference_probability(reference: StepFunction, entry, horizon: int) -> np.ndarray:
    """Probabilité de départ de Kaplan-Meier avec entrée retardée, sans variable."""
    entry = np.asarray(entry, dtype="float64")
    start = reference.at(entry)
    return 1.0 - np.divide(reference.at(entry + horizon), start, out=np.zeros(len(entry)), where=start > 0)


def evaluate(part: pd.DataFrame, risk, probability, end_of_follow_up: pd.Timestamp) -> dict:
    """``probability(membres, h, position)`` : probabilité de départ dans les h jours après l'entrée."""
    risk = np.asarray(risk, dtype="float64")
    c_index, pairs = truncated_c_index(part["entry"], part["duration"], part["event"], risk)
    report = {"rows": int(len(part)), "events": int(part["event"].sum()), "c_index_truncated": c_index,
              "comparable_pairs": pairs, "horizons": {}}
    for horizon in HORIZONS_DAYS:
        kept, departed = horizon_outcomes(part, horizon, end_of_follow_up)
        predicted = probability(kept, horizon, risk[part.index.get_indexer(kept.index)])
        report["horizons"][str(horizon)] = {
            "rows": int(len(kept)), "departures": int(departed.sum()),
            "predicted_departure_rate": float(predicted.mean()), "observed_departure_rate": float(departed.mean()),
            "brier": float(np.mean((predicted - departed) ** 2)),
            "calibration_by_risk": calibration_by_risk(predicted, departed, CALIBRATION_BINS),
        }
    return report


def check_training_departures(baseline, training, risk, end_of_follow_up) -> dict:
    """Contrôle bloquant : départs prédits sur l'apprentissage contre départs observés.

    La somme des risques cumulés de chaque membre pendant son suivi égale les départs observés si le
    risque de base respecte l'entrée. À chaque horizon, la somme des probabilités doit rester proche
    des départs observés chez les membres suivis jusqu'au bout.
    """
    observed = int(training["event"].sum())
    expected = float(((baseline.at(training["duration"]) - baseline.at(training["entry"])) * risk).sum())
    report = {"observed_departures": observed, "expected_departures_cumulative_hazard": expected, "horizons": {}}
    if abs(expected / observed - 1) > EXPECTED_EVENTS_TOLERANCE:
        raise ValueError(f"Risque de base incohérent : {expected:.1f} départs attendus pour {observed} observés.")
    for horizon in HORIZONS_DAYS:
        kept, departed = horizon_outcomes(training, horizon, end_of_follow_up)
        predicted = float(departure_probability(baseline, kept["entry"], horizon,
                                                risk[training.index.get_indexer(kept.index)]).sum())
        report["horizons"][str(horizon)] = {"rows": int(len(kept)), "observed_departures": int(departed.sum()),
                                            "predicted_departures": predicted}
        if not departed.sum() or abs(predicted / departed.sum() - 1) > PREDICTED_DEPARTURES_TOLERANCE:
            raise ValueError(f"Départs prédits à {horizon} jours trop loin de l'observé : {predicted:.1f} pour "
                             f"{departed.sum():.0f}.")
    return report


def train(parts: dict[str, pd.DataFrame], end_of_follow_up: pd.Timestamp) -> tuple[KkboxSurvivalModel, dict]:
    """Ajuste sur ``train``, choisit la pénalité sur ``validation``, évalue ``test`` une fois."""
    training, validation, test = (parts[name] for name in ("train", "validation", "test"))
    preprocessor = fit_preprocessor(training)
    matrix, validation_matrix = transform(preprocessor, training), transform(preprocessor, validation)
    reference = kaplan_meier(training["duration"], training["event"], training["entry"])
    search, fitted = [], {}
    for penalizer in PENALIZERS:
        fitted[penalizer] = fit_cox(matrix, training, penalizer)
        base = breslow_cumulative_hazard(training["duration"], training["event"], training["entry"],
                                         np.exp(matrix.to_numpy() @ fitted[penalizer].to_numpy()))
        risk = np.exp(validation_matrix.to_numpy() @ fitted[penalizer].to_numpy())
        c_index, _ = truncated_c_index(validation["entry"], validation["duration"], validation["event"], risk)
        briers = []
        for horizon in HORIZONS_DAYS:
            kept, departed = horizon_outcomes(validation, horizon, end_of_follow_up)
            predicted = departure_probability(base, kept["entry"], horizon, risk[validation.index.get_indexer(kept.index)])
            briers.append(float(np.mean((predicted - departed) ** 2)))
        search.append({"penalizer": penalizer, "validation_mean_brier": float(np.mean(briers)),
                       "validation_c_index_truncated": c_index})
    best = min(search, key=lambda row: (row["validation_mean_brier"], row["penalizer"]))["penalizer"]
    risk = np.exp(matrix.to_numpy() @ fitted[best].to_numpy())
    baseline = breslow_cumulative_hazard(training["duration"], training["event"], training["entry"], risk)
    model = KkboxSurvivalModel(preprocessor, fitted[best], baseline, reference, best, float(training["duration"].max()))
    report = {
        "survival_version": SURVIVAL_VERSION, "transforms_fit_on": "train",
        "split": {"method": "aléatoire par membre, stratifié sur l'événement", "fractions": SPLIT_FRACTIONS, "seed": SEED},
        "partitions": partition_counts(parts), "penalizer_search": search, "selected_penalizer": best,
        "horizons_days": list(HORIZONS_DAYS), "end_of_follow_up": end_of_follow_up.date().isoformat(),
        "training_check": check_training_departures(baseline, training, risk, end_of_follow_up),
        REFERENCE_NAME: {}, CANDIDATE_NAME: {},
    }
    # Le test n'intervient qu'ici, une fois le modèle figé.
    for name, part in (("validation", validation), ("test", test)):
        report[REFERENCE_NAME][name] = evaluate(
            part, np.zeros(len(part)), lambda kept, h, _: reference_probability(reference, kept["entry"], h),
            end_of_follow_up)
        report[CANDIDATE_NAME][name] = evaluate(
            part, model.relative_risk(part), lambda kept, h, r: departure_probability(baseline, kept["entry"], h, r),
            end_of_follow_up)
    report["cox_coefficients"] = {name: float(value) for name, value in model.coefficients.items()}
    return model, report


def duration_encoding(frame: pd.DataFrame) -> dict:
    """Recherche de variables qui encodent la durée : part de variance expliquée (rapport de corrélation).

    ``duration`` et ``entry`` : R² d'une moyenne par modalité (numériques en 20 tranches). ``event_only_after`` :
    modalités d'au moins 100 membres où tous, ou aucun, sont partis.
    """
    result = {}
    for name in FEATURES:
        values = frame[name]
        if name in NUMERIC_FEATURES and values.nunique() > 20:
            values = pd.qcut(pd.to_numeric(values), 20, duplicates="drop").astype(str)
        groups = values.astype("string").fillna("manquant")
        row = {"modalites": int(groups.nunique())}
        for target in ("duration", "entry"):
            means = frame[target].groupby(groups).transform("mean")
            variance = float(frame[target].var(ddof=0))
            row[f"r2_{target}"] = float(means.var(ddof=0) / variance) if variance else 0.0
        rates = frame["event"].groupby(groups).agg(["mean", "size"])
        row["modalites_sans_melange_depart_censure"] = int((rates["mean"].isin([0.0, 1.0]) & rates["size"].ge(100)).sum())
        result[name] = row
    return result


def read_sample(transactions_path: Path, members_path: Path, size: int, seed: int = SEED):
    """Transactions et fiches de l'échantillon, lues avec DuckDB sans charger tout l'historique."""
    import duckdb

    connection = duckdb.connect()
    connection.execute("SET memory_limit='3GB'; SET threads=4")
    population = connection.execute("SELECT DISTINCT msno FROM read_parquet(?) WHERE is_cancel = 0",
                                    [str(transactions_path)]).fetchnumpy()["msno"]
    kept = pd.DataFrame({"msno": sample_members(population, size, seed)})
    connection.register("kept", kept)
    transactions = connection.execute(f"SELECT {', '.join(TRANSACTION_COLUMNS)} FROM read_parquet(?) SEMI JOIN kept "
                                      "USING (msno)", [str(transactions_path)]).df()
    members = connection.execute(f"SELECT {', '.join(MEMBER_COLUMNS)} FROM read_parquet(?) SEMI JOIN kept USING (msno)",
                                 [str(members_path)]).df()
    connection.close()
    return transactions, members, {"population": int(len(population)), "size": int(len(kept)), "seed": seed}


def run_training(transactions_path: Path, members_path: Path, output_dir: Path, code_revision: str, coverage_through,
                 sample_size: int = SAMPLE_SIZE, data_origin: str = DATA_ORIGIN) -> dict:
    """Chaîne complète ; ``data_origin = synthetic`` est réservé aux jeux fabriqués par les tests."""
    import mlflow

    if not re.fullmatch(r"[a-f0-9]{40}", code_revision):
        raise ValueError("Indiquer le SHA Git complet du code exécuté.")
    output = output_outside_repo(output_dir)
    if output.exists():
        raise ValueError("Choisir un nouveau dossier pour l'expérience.")
    transactions, members, sample = read_sample(transactions_path, members_path, sample_size)
    frame, population = survival_frame(transactions, members, coverage_through)
    del transactions, members
    end = pd.Timestamp(population["observable_expirations_through"])
    parts = split(frame)
    model, report = train(parts, end)
    report["sample"], report["population"] = sample, population
    report["duration_encoding_train"] = duration_encoding(parts["train"])
    metadata = {
        "source": SOURCE, "data_origin": data_origin, "survival_version": SURVIVAL_VERSION,
        "feature_version": FEATURE_VERSION, "features": FEATURES, "excluded_columns": EXCLUDED_FROM_FEATURES,
        "duration": "jours depuis l'inscription", "event": "premier départ observé (30 jours sans renouvellement)",
        "entry": "jours entre l'inscription et la première transaction observée", "duration_unit": DURATION_UNIT,
        "horizons_days": list(HORIZONS_DAYS), "max_training_duration_days": model.max_training_duration,
        "penalizer": model.penalizer, "reference_model": REFERENCE_NAME, "model": CANDIDATE_NAME,
        "code_revision": code_revision, "python": platform.python_version(), "sample": sample,
        "coverage_through": population["coverage_through"],
        "dataset_sha256": {"transactions": file_digest(transactions_path), "members": file_digest(members_path)},
        "partitions": report["partitions"],
    }
    output.mkdir(parents=True)
    mlflow.set_tracking_uri(f"sqlite:///{(output / 'tracking.db').as_posix()}")
    experiment = mlflow.create_experiment(EXPERIMENT_NAME, artifact_location=(output / "artifacts").as_uri())
    with mlflow.start_run(experiment_id=experiment) as run:
        metadata["model_version"] = run.info.run_id
        with (output / MODEL_FILE).open("wb") as handle:
            pickle.dump(model, handle)
        metadata["model_sha256"] = file_digest(output / MODEL_FILE)
        for name, content in (("model_metadata.json", metadata), ("evaluation.json", report)):
            (output / name).write_text(json.dumps(content, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        mlflow.log_params({"source": SOURCE, "data_origin": data_origin, "feature_version": FEATURE_VERSION,
                           "survival_version": SURVIVAL_VERSION, "penalizer": model.penalizer, "seed": SEED,
                           "sample_size": sample["size"], "code_revision": code_revision,
                           "model_sha256": metadata["model_sha256"]})
        for name in (REFERENCE_NAME, CANDIDATE_NAME):
            for part in ("validation", "test"):
                values = report[name][part]
                metrics = {f"{name}_{part}_c_index_truncated": values["c_index_truncated"]}
                for horizon, row in values["horizons"].items():
                    metrics.update({f"{name}_{part}_{key}_{horizon}d": row[key] for key in
                                    ("predicted_departure_rate", "observed_departure_rate", "brier")})
                mlflow.log_metrics(metrics)
        for name in (MODEL_FILE, "model_metadata.json", "evaluation.json"):
            mlflow.log_artifact(str(output / name))
    return metadata


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--transactions", type=Path, required=True, help="transactions_clean Parquet (historique complet).")
    parser.add_argument("--members", type=Path, required=True, help="members_clean Parquet.")
    parser.add_argument("--coverage-through", type=pd.Timestamp, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--code-revision", required=True)
    parser.add_argument("--sample-size", type=int, default=SAMPLE_SIZE)
    parser.add_argument("--data-origin", choices=("observed", "synthetic"), default=DATA_ORIGIN)
    args = parser.parse_args()
    # Le pickle doit référencer le module importable, pas ``__main__``.
    canonical = importlib.import_module("models.survival.kkbox_train")
    try:
        canonical.run_training(args.transactions, args.members, args.output_dir, args.code_revision,
                               args.coverage_through, args.sample_size, args.data_origin)
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
