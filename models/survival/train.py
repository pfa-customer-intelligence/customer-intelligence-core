"""Entraîner Kaplan-Meier (référence) et Cox (lifelines) sur Telco, évaluer une fois le test.

Protocole ``survival_v2`` :

1. jeu de survie ``dataset.survival_frame`` : durée ``Tenure in Months``, événement ``Churn``,
   censure à droite des autres clients, **entrée retardée** ``max(durée - 3, 0)`` ;
2. découpage aléatoire 60/20/20 stratifié sur ``Churn`` (un seul trimestre : aucune
   partition chronologique possible) ;
3. transformations (imputation, standardisation, encodage) **ajustées sur l'apprentissage** ;
4. Kaplan-Meier et Cox avec entrée retardée ; ``penalizer`` choisi sur la validation (C-index
   maximal), puis figé ;
5. risque de base de Breslow calculé ici, avec l'ensemble à risque {entrée < t <= durée} :
   celui de lifelines 0.30.3 ignore ``entry_col`` et compte chacun à risque depuis 0 ;
6. contrôle bloquant : les départs prédits sur l'apprentissage doivent retrouver les départs
   observés ;
7. le test final n'est utilisé qu'une fois, après le choix du modèle.

Un client n'est observé que pendant sa fenêtre. L'évaluation porte donc sur elle : C-index entre
clients à risque au même moment, probabilité de départ dans la fenêtre contre départ observé
(moyenne, Brier, calibration par tranche de risque). Les Brier IPCW de la v1 sont retirés : ils
supposaient tous les clients suivis depuis le mois 0.
"""

import argparse
import hashlib
import importlib
import json
import pickle
import platform
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from lifelines import CoxPHFitter

from .dataset import (
    DATA_ORIGIN, DURATION_UNIT, EXCLUDED_FROM_FEATURES, FEATURE_VERSION, FEATURES, HORIZONS_MONTHS,
    OBSERVATION_WINDOW_MONTHS, SEED, SOURCE, SPLIT_FRACTIONS, fit_preprocessor, partition_counts, read_telco, split, survival_frame, transform, verify_real_telco,
)

#: Grille du penalizer (ridge) de Cox ; tous > 0 car l'encodage garde des colonnes corrélées.
PENALIZERS = (0.001, 0.01, 0.1, 1.0)
#: Version du protocole : v2 = entrée retardée. Un modèle v1 est refusé à la prédiction.
SURVIVAL_VERSION = "survival_v2"
#: Tranches de risque de la calibration.
CALIBRATION_BINS = 10
#: Contrôle bloquant sur l'apprentissage, écart relatif maximal au nombre de départs observés :
#: risques cumulés (égalité théorique de Breslow) et probabilités de départ.
EXPECTED_EVENTS_TOLERANCE = 0.01
PREDICTED_DEPARTURES_TOLERANCE = 0.25
MODEL_FILE = "model.pkl"
REFERENCE_NAME = "kaplan_meier"
CANDIDATE_NAME = "cox"
EXPERIMENT_NAME = "t32-telco-survival-v2"


@dataclass(frozen=True)
class StepFunction:
    """Fonction en escalier continue à droite : ``values[i]`` à partir de ``times[i]``."""

    times: np.ndarray
    values: np.ndarray
    initial: float = 1.0

    def at(self, t) -> np.ndarray:
        """Valeur en ``t`` (sauts en ``t`` inclus)."""
        index = np.searchsorted(self.times, np.asarray(t, dtype="float64"), side="right") - 1
        return np.where(index >= 0, self.values[np.clip(index, 0, None)] if len(self.values) else self.initial,
                        self.initial)


def at_risk(entries, durations, times) -> np.ndarray:
    """Effectif {entrée < t <= durée} à chaque temps."""
    times = np.asarray(times, dtype="float64")
    return (np.searchsorted(np.sort(entries), times, side="left")
            - np.searchsorted(np.sort(durations), times, side="left"))


def kaplan_meier(durations, events, entries=None) -> StepFunction:
    """Estimateur de Kaplan-Meier : S(t) = prod_{t_j <= t} (1 - d_j / n_j).

    ``n_j`` compte les individus tels que entrée < t_j <= durée (entrée 0 par défaut) ; un individu
    censuré en t_j reste à risque en t_j.
    """
    durations = np.asarray(durations, dtype="float64")
    events = np.asarray(events, dtype=bool)
    if len(durations) == 0:
        raise ValueError("Kaplan-Meier sur un ensemble vide.")
    entries = np.zeros(len(durations)) if entries is None else np.asarray(entries, dtype="float64")
    times, deaths = np.unique(durations[events], return_counts=True)
    return StepFunction(times, np.cumprod(1.0 - deaths / at_risk(entries, durations, times)))


def breslow_cumulative_hazard(durations, events, entries, relative_risk) -> StepFunction:
    """Risque cumulé de base H0(t) = sum_{t_j <= t} d_j / sum_{i : entrée_i < t_j <= durée_i} r_i."""
    durations, entries, risk = (np.asarray(v, dtype="float64") for v in (durations, entries, relative_risk))
    times, deaths = np.unique(durations[np.asarray(events, dtype=bool)], return_counts=True)

    def risk_before(values):
        """Somme des risques relatifs des individus dont ``values`` < t."""
        order = np.argsort(values, kind="stable")
        cumulative = np.concatenate([[0.0], np.cumsum(risk[order])])
        return cumulative[np.searchsorted(values[order], times, side="left")]

    return StepFunction(times, np.cumsum(deaths / (risk_before(entries) - risk_before(durations))), initial=0.0)


def truncated_c_index(entries, durations, events, risk) -> tuple[float | None, int]:
    """C-index de Harrell limité aux paires à risque au même moment, et leur nombre.

    Le départ de i en t_i est comparé à j si entrée_j < t_i et si j reste après t_i (durée_j > t_i,
    ou censuré en t_i). Paire concordante si i a le risque le plus fort ; égalité = 1/2.
    """
    entries, durations, risk = (np.asarray(v, dtype="float64") for v in (entries, durations, risk))
    events = np.asarray(events, dtype=bool)
    concordant, pairs = 0.0, 0
    for i in np.flatnonzero(events):
        t = durations[i]
        others = risk[(entries < t) & ((durations > t) | ((durations == t) & ~events))]
        pairs += len(others)
        concordant += np.count_nonzero(others < risk[i]) + 0.5 * np.count_nonzero(others == risk[i])
    return (float(concordant / pairs) if pairs else None), int(pairs)


def fit_cox(matrix: pd.DataFrame, part: pd.DataFrame, penalizer: float) -> CoxPHFitter:
    """Coefficients de Cox avec entrée retardée ; le risque de base se calcule à part (Breslow)."""
    frame = matrix.assign(**{name: part[name].to_numpy() for name in ("entry", "duration", "event")})
    return CoxPHFitter(penalizer=penalizer).fit(frame, duration_col="duration", event_col="event", entry_col="entry")


def relative_risk(cox: CoxPHFitter, matrix: pd.DataFrame) -> np.ndarray:
    return cox.predict_partial_hazard(matrix).to_numpy(dtype="float64")


def window_hazard(baseline: StepFunction, part: pd.DataFrame, risk) -> np.ndarray:
    """Risque cumulé de chaque client entre son entrée et sa durée."""
    return (baseline.at(part["duration"]) - baseline.at(part["entry"])) * np.asarray(risk, dtype="float64")


def calibration_by_risk(predicted, events, bins: int = CALIBRATION_BINS) -> list[dict]:
    """Probabilité moyenne prédite et taux observé, par tranche de probabilité prédite."""
    frame = pd.DataFrame({"predicted": predicted, "observed": np.asarray(events, dtype="float64")})
    groups = pd.qcut(frame["predicted"], bins, labels=False, duplicates="drop").fillna(0)
    return [{"rows": int(len(group)), "predicted": float(group["predicted"].mean()),
             "observed": float(group["observed"].mean())} for _, group in frame.groupby(groups)]


def evaluate(part: pd.DataFrame, risk, probability) -> dict:
    """Métriques d'une partition sur la fenêtre observée de chaque client.

    ``risk`` : plus grand = départ plus tôt (constant pour Kaplan-Meier) ; ``probability`` :
    probabilité de départ entre l'entrée et la durée.
    """
    events = part["event"].to_numpy(dtype="float64")
    probability = np.asarray(probability, dtype="float64")
    c_index, pairs = truncated_c_index(part["entry"], part["duration"], events, risk)
    return {
        "rows": int(len(part)),
        "events": int(events.sum()),
        "c_index_truncated": c_index,
        "comparable_pairs": pairs,
        "predicted_departure_rate": float(probability.mean()),
        "observed_departure_rate": float(events.mean()),
        "brier_window": float(np.mean((probability - events) ** 2)),
        "calibration_by_risk": calibration_by_risk(probability, events),
    }


def check_training_departures(hazard: np.ndarray, events) -> dict:
    """Contrôle bloquant : départs prédits sur l'apprentissage contre départs observés.

    La somme des risques cumulés égale les départs observés si le risque de base respecte
    l'entrée. La somme des probabilités 1 - exp(-H) est un peu plus basse, car 1 - exp(-H) < H :
    le risque continu admet plusieurs événements par client, une probabilité non.
    """
    observed = float(np.sum(events))
    expected, predicted = float(np.sum(hazard)), float(np.sum(-np.expm1(-hazard)))
    report = {"observed_departures": int(observed), "expected_departures_cumulative_hazard": expected,
              "predicted_departures_probability": predicted}
    if abs(expected / observed - 1) > EXPECTED_EVENTS_TOLERANCE:
        raise ValueError(f"Risque de base incohérent : {expected:.1f} départs attendus pour {observed:.0f} observés.")
    if abs(predicted / observed - 1) > PREDICTED_DEPARTURES_TOLERANCE:
        raise ValueError(f"Départs prédits trop loin de l'observé : {predicted:.1f} pour {observed:.0f}.")
    return report


@dataclass
class SurvivalModel:
    """Artefact sauvegardé : transformations, Cox retenu, son risque de base, Kaplan-Meier de référence."""

    preprocessor: object
    cox: CoxPHFitter
    baseline: StepFunction
    kaplan_meier: StepFunction
    penalizer: float
    max_training_duration: float


def cox_survival(model: SurvivalModel, matrix: pd.DataFrame, times) -> np.ndarray:
    """S(t | x) = exp(-H0(t) * exp(x beta)), matrice individus x temps."""
    return np.exp(-np.outer(relative_risk(model.cox, matrix), model.baseline.at(times)))


def train(parts: dict[str, pd.DataFrame]) -> tuple[SurvivalModel, dict]:
    """Ajuste sur ``train``, choisit le penalizer sur ``validation``, évalue ``test`` une fois."""
    training, validation, test = (parts[name] for name in ("train", "validation", "test"))
    preprocessor = fit_preprocessor(training)
    matrices = {name: transform(preprocessor, part) for name, part in parts.items()}
    reference = kaplan_meier(training["duration"], training["event"], training["entry"])

    search = []
    for penalizer in PENALIZERS:
        risk = relative_risk(fit_cox(matrices["train"], training, penalizer), matrices["validation"])
        score, _ = truncated_c_index(validation["entry"], validation["duration"], validation["event"], risk)
        search.append({"penalizer": penalizer, "validation_c_index_truncated": score})
    best = max(search, key=lambda row: (row["validation_c_index_truncated"], row["penalizer"]))
    cox = fit_cox(matrices["train"], training, best["penalizer"])
    training_risk = relative_risk(cox, matrices["train"])
    baseline = breslow_cumulative_hazard(training["duration"], training["event"], training["entry"], training_risk)
    model = SurvivalModel(preprocessor, cox, baseline, reference, best["penalizer"], float(training["duration"].max()))

    report = {
        "survival_version": SURVIVAL_VERSION,
        "observation_window_months": OBSERVATION_WINDOW_MONTHS,
        "transforms_fit_on": "train",
        "split": {"method": "aléatoire stratifié sur Churn", "fractions": SPLIT_FRACTIONS, "seed": SEED,
                  "limit": "un seul trimestre Telco : aucune partition chronologique possible"},
        "partitions": partition_counts(parts),
        "penalizer_search": search,
        "selected_penalizer": best["penalizer"],
        "horizons_months": list(HORIZONS_MONTHS),
        "training_check": check_training_departures(window_hazard(baseline, training, training_risk),
                                                    training["event"]),
        REFERENCE_NAME: {},
        CANDIDATE_NAME: {},
    }
    # Le test n'intervient qu'ici, une fois le modèle figé.
    for name, part in (("validation", validation), ("test", test)):
        risk = relative_risk(cox, matrices[name])
        start = reference.at(part["entry"])
        remaining = np.divide(reference.at(part["duration"]), start, out=np.zeros(len(part)), where=start > 0)
        report[REFERENCE_NAME][name] = evaluate(part, np.zeros(len(part)), 1.0 - remaining)
        report[CANDIDATE_NAME][name] = evaluate(part, risk, -np.expm1(-window_hazard(baseline, part, risk)))
    report["cox_coefficients"] = {name: float(value) for name, value in cox.params_.items()}
    return model, report


def file_digest(path: Path) -> str:
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def output_outside_repo(path: Path) -> Path:
    resolved = Path(path).resolve()
    if resolved.is_relative_to(Path(__file__).resolve().parents[2]):
        raise ValueError("Les artefacts doivent être stockés hors du dépôt.")
    return resolved


def run_training(telco_path: Path, output_dir: Path, code_revision: str, test_data: bool = False) -> dict:
    """Chaîne complète : lecture, entraînement, manifeste, évaluation, MLflow (hors dépôt).

    ``test_data`` lève le contrôle du vrai export et marque le manifeste ; réservé aux tests.
    """
    import mlflow

    if not re.fullmatch(r"[a-f0-9]{40}", code_revision):
        raise ValueError("Indiquer le SHA Git complet du code exécuté.")
    output = output_outside_repo(output_dir)
    if output.exists():
        raise ValueError("Choisir un nouveau dossier pour l'expérience.")
    telco = read_telco(telco_path)
    if not test_data:
        verify_real_telco(telco)
    parts = split(survival_frame(telco))
    model, report = train(parts)
    metadata = {
        "source": SOURCE,
        "data_origin": DATA_ORIGIN,
        "survival_version": SURVIVAL_VERSION,
        "feature_version": FEATURE_VERSION,
        "features": FEATURES,
        "excluded_columns": EXCLUDED_FROM_FEATURES,
        "duration": "Tenure in Months",
        "event": "Churn = 1 (départ dans le trimestre) ; sinon censure à droite à l'ancienneté",
        "entry": "max(Tenure in Months - 3, 0) : fenêtre d'observation supposée de 3 mois",
        "duration_unit": DURATION_UNIT,
        "horizons_months": list(HORIZONS_MONTHS),
        "max_training_duration_months": model.max_training_duration,
        "penalizer": model.penalizer,
        "reference_model": REFERENCE_NAME,
        "model": CANDIDATE_NAME,
        "code_revision": code_revision,
        "python": platform.python_version(),
        "dataset_sha256": {"telco": file_digest(telco_path)},
        "test_data": test_data,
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
        mlflow.log_params({"source": SOURCE, "data_origin": DATA_ORIGIN, "feature_version": FEATURE_VERSION,
                           "survival_version": SURVIVAL_VERSION, "penalizer": model.penalizer, "seed": SEED, "code_revision": code_revision,
                           "horizons_months": ",".join(map(str, HORIZONS_MONTHS)),
                           "telco_sha256": metadata["dataset_sha256"]["telco"],
                           "model_sha256": metadata["model_sha256"]})
        for name in (REFERENCE_NAME, CANDIDATE_NAME):
            for part in ("validation", "test"):
                values = report[name][part]
                metrics = {f"{name}_{part}_{key}": values[key] for key in
                           ("c_index_truncated", "predicted_departure_rate", "observed_departure_rate", "brier_window")}
                mlflow.log_metrics(metrics)
        for name in (MODEL_FILE, "model_metadata.json", "evaluation.json"):
            mlflow.log_artifact(str(output / name))
    return metadata


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--telco", type=Path, required=True, help="telco_clean (.parquet ou .csv).")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--code-revision", required=True)
    parser.add_argument("--test-data", action="store_true", help="Jeu fabriqué par les tests : aucun résultat à publier.")
    args = parser.parse_args()
    # Sous ``python -m``, ce module s'appelle ``__main__`` : le pickle doit référencer les
    # classes du module importable, sinon predict ne peut pas le relire.
    canonical = importlib.import_module("models.survival.train")
    try:
        canonical.run_training(args.telco, args.output_dir, args.code_revision, args.test_data)
    except ValueError as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
