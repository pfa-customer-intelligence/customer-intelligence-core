"""Entraîner Kaplan-Meier (référence) et Cox (lifelines) sur Telco, évaluer une fois le test.

Protocole (T12) :

1. jeu de survie ``dataset.survival_frame`` : durée ``Tenure in Months``, événement
   ``Churn``, censure à droite des autres clients ;
2. découpage aléatoire 60/20/20 stratifié sur ``Churn`` (un seul trimestre : aucune
   partition chronologique possible) ;
3. transformations (imputation, standardisation, encodage) **ajustées sur
   l'apprentissage** seulement ;
4. Kaplan-Meier sur l'apprentissage ; Cox avec un ``penalizer`` choisi sur la validation
   (C-index de Harrell maximal), puis figé ;
5. le test final n'est utilisé qu'une fois, après le choix du modèle ;
6. rapport sur validation et test : C-index, Brier IPCW à 3, 6 et 12 mois, Brier intégré
   de 1 à 12 mois, calibration (moyenne de S(t) prédite contre Kaplan-Meier observé),
   effectifs, événements et part censurée.

L'IPCW est codé ici : la distribution de la censure G est un Kaplan-Meier des censures de
l'apprentissage (Graf et al., 1999).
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
from lifelines.utils import concordance_index

from .dataset import (
    DATA_ORIGIN, DURATION_UNIT, EXCLUDED_FROM_FEATURES, FEATURE_VERSION, FEATURES, HORIZONS_MONTHS, SEED, SOURCE,
    SPLIT_FRACTIONS, fit_preprocessor, partition_counts, read_telco, split, survival_frame, transform, verify_real_telco,
)

#: Grille du penalizer (ridge) de Cox ; tous > 0 car l'encodage garde des colonnes corrélées.
PENALIZERS = (0.001, 0.01, 0.1, 1.0)
#: Brier intégré sur les mois entiers de 1 à 12.
INTEGRATED_BRIER_MONTHS = tuple(range(1, 13))
MODEL_FILE = "model.pkl"
REFERENCE_NAME = "kaplan_meier"
CANDIDATE_NAME = "cox"
EXPERIMENT_NAME = "t12-telco-survival"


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

    def before(self, t) -> np.ndarray:
        """Limite à gauche en ``t`` (sauts en ``t`` exclus)."""
        index = np.searchsorted(self.times, np.asarray(t, dtype="float64"), side="left") - 1
        return np.where(index >= 0, self.values[np.clip(index, 0, None)] if len(self.values) else self.initial,
                        self.initial)


def kaplan_meier(durations, events) -> StepFunction:
    """Estimateur de Kaplan-Meier : S(t) = prod_{t_j <= t} (1 - d_j / n_j).

    ``n_j`` compte les individus de durée >= t_j ; un individu censuré en t_j reste à
    risque en t_j (censure après les événements simultanés).
    """
    durations = np.asarray(durations, dtype="float64")
    events = np.asarray(events, dtype=bool)
    if len(durations) == 0:
        raise ValueError("Kaplan-Meier sur un ensemble vide.")
    ordered = np.sort(durations)
    times = np.unique(durations[events])
    at_risk = len(durations) - np.searchsorted(ordered, times, side="left")
    deaths = np.array([np.count_nonzero(events & (durations == t)) for t in times], dtype="float64")
    return StepFunction(times, np.cumprod(1.0 - deaths / at_risk))


def censoring_distribution(durations, events) -> StepFunction:
    """G(t) = P(C > t), Kaplan-Meier où l'« événement » est la censure."""
    return kaplan_meier(durations, ~np.asarray(events, dtype=bool))


def brier_ipcw(durations, events, predicted_survival, t: float, censoring: StepFunction) -> float:
    """Score de Brier IPCW au temps ``t`` (Graf et al.).

    BS(t) = 1/n * sum[ S_i(t)^2 * 1(T_i <= t, d_i = 1) / G(T_i-)
                     + (1 - S_i(t))^2 * 1(T_i > t) / G(t) ].
    Les individus censurés avant ``t`` ne contribuent qu'au dénominateur ``n``.
    """
    durations = np.asarray(durations, dtype="float64")
    events = np.asarray(events, dtype=bool)
    survival = np.asarray(predicted_survival, dtype="float64")
    observed = events & (durations <= t)
    alive = durations > t
    weight_event = censoring.before(durations[observed])
    weight_alive = float(censoring.at(t))
    if (weight_event <= 0).any() or (alive.any() and weight_alive <= 0):
        raise ValueError(f"IPCW non défini en t={t} : G nul (plus de suivi de censure).")
    total = (survival[observed] ** 2 / weight_event).sum() + ((1.0 - survival[alive]) ** 2).sum() / weight_alive
    return float(total / len(durations))


def integrated_brier(brier_by_time: dict[float, float]) -> float:
    """Intégrale trapézoïdale du Brier, divisée par la longueur de l'intervalle."""
    times = np.array(sorted(brier_by_time), dtype="float64")
    values = np.array([brier_by_time[t] for t in sorted(brier_by_time)], dtype="float64")
    return float(np.trapezoid(values, times) / (times[-1] - times[0]))


def cox_cumulative_hazard(model: CoxPHFitter) -> StepFunction:
    baseline = model.baseline_cumulative_hazard_.iloc[:, 0]
    return StepFunction(baseline.index.to_numpy(dtype="float64"), baseline.to_numpy(dtype="float64"), initial=0.0)


def cox_survival(model: CoxPHFitter, matrix: pd.DataFrame, times) -> np.ndarray:
    """S(t | x) = exp(-H0(t) * exp(x beta)), matrice individus x temps."""
    hazard = model.predict_partial_hazard(matrix).to_numpy(dtype="float64")
    baseline = cox_cumulative_hazard(model).at(np.asarray(times, dtype="float64"))
    return np.exp(-np.outer(hazard, baseline))


def fit_cox(matrix: pd.DataFrame, part: pd.DataFrame, penalizer: float) -> CoxPHFitter:
    frame = matrix.assign(duration=part["duration"].to_numpy(), event=part["event"].to_numpy())
    return CoxPHFitter(penalizer=penalizer).fit(frame, duration_col="duration", event_col="event")


def evaluate(part: pd.DataFrame, risk_scores, survival_at, censoring: StepFunction) -> dict:
    """Métriques d'une partition.

    ``risk_scores`` : plus grand = départ plus tôt (constant pour Kaplan-Meier).
    ``survival_at(times)`` : matrice individus x temps de S(t | x).
    """
    durations = part["duration"].to_numpy(dtype="float64")
    events = part["event"].to_numpy(dtype=bool)
    horizons = sorted(set(HORIZONS_MONTHS) | set(INTEGRATED_BRIER_MONTHS))
    survival = survival_at(horizons)
    brier = {t: brier_ipcw(durations, events, survival[:, i], t, censoring) for i, t in enumerate(horizons)}
    observed = kaplan_meier(durations, events)
    return {
        "rows": int(len(part)),
        "events": int(events.sum()),
        "censored_fraction": float((~events).mean()),
        "c_index_harrell": float(concordance_index(durations, -np.asarray(risk_scores, dtype="float64"), events)),
        "brier_ipcw": {str(t): brier[t] for t in HORIZONS_MONTHS},
        "integrated_brier_1_12": integrated_brier({t: brier[t] for t in INTEGRATED_BRIER_MONTHS}),
        "calibration": {
            str(t): {"predicted_mean_survival": float(survival[:, horizons.index(t)].mean()),
                     "observed_kaplan_meier": float(observed.at(t))}
            for t in HORIZONS_MONTHS
        },
    }


@dataclass
class SurvivalModel:
    """Artefact sauvegardé : transformations, Cox retenu, Kaplan-Meier de référence."""

    preprocessor: object
    cox: CoxPHFitter
    kaplan_meier: StepFunction
    penalizer: float
    max_training_duration: float


def train(parts: dict[str, pd.DataFrame]) -> tuple[SurvivalModel, dict]:
    """Ajuste sur ``train``, choisit le penalizer sur ``validation``, évalue ``test`` une fois."""
    training, validation, test = (parts[name] for name in ("train", "validation", "test"))
    preprocessor = fit_preprocessor(training)
    matrices = {name: transform(preprocessor, part) for name, part in parts.items()}
    censoring = censoring_distribution(training["duration"], training["event"].astype(bool))
    reference = kaplan_meier(training["duration"], training["event"].astype(bool))

    search = []
    for penalizer in PENALIZERS:
        model = fit_cox(matrices["train"], training, penalizer)
        risk = model.predict_partial_hazard(matrices["validation"]).to_numpy()
        score = concordance_index(validation["duration"], -risk, validation["event"])
        search.append({"penalizer": penalizer, "validation_c_index_harrell": float(score)})
    best = max(search, key=lambda row: (row["validation_c_index_harrell"], row["penalizer"]))
    cox = fit_cox(matrices["train"], training, best["penalizer"])
    model = SurvivalModel(preprocessor, cox, reference, best["penalizer"], float(training["duration"].max()))

    report = {
        "transforms_fit_on": "train",
        "censoring_distribution_fit_on": "train",
        "split": {"method": "aléatoire stratifié sur Churn", "fractions": SPLIT_FRACTIONS, "seed": SEED,
                  "limit": "un seul trimestre Telco : aucune partition chronologique possible"},
        "partitions": partition_counts(parts),
        "penalizer_search": search,
        "selected_penalizer": best["penalizer"],
        "horizons_months": list(HORIZONS_MONTHS),
        "integrated_brier_months": [INTEGRATED_BRIER_MONTHS[0], INTEGRATED_BRIER_MONTHS[-1]],
        REFERENCE_NAME: {},
        CANDIDATE_NAME: {},
    }
    # Le test n'intervient qu'ici, une fois le modèle figé.
    for name, part in (("validation", validation), ("test", test)):
        matrix = matrices[name]
        report[REFERENCE_NAME][name] = evaluate(
            part, np.zeros(len(part)),
            lambda times, n=len(part): np.tile(reference.at(np.asarray(times, dtype="float64")), (n, 1)),
            censoring,
        )
        report[CANDIDATE_NAME][name] = evaluate(
            part, cox.predict_partial_hazard(matrix).to_numpy(),
            lambda times, m=matrix: cox_survival(cox, m, times), censoring,
        )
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
        "feature_version": FEATURE_VERSION,
        "features": FEATURES,
        "excluded_columns": EXCLUDED_FROM_FEATURES,
        "duration": "Tenure in Months",
        "event": "Churn = 1 (départ dans le trimestre) ; sinon censure à droite à l'ancienneté",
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
                           "penalizer": model.penalizer, "seed": SEED, "code_revision": code_revision,
                           "horizons_months": ",".join(map(str, HORIZONS_MONTHS)),
                           "telco_sha256": metadata["dataset_sha256"]["telco"],
                           "model_sha256": metadata["model_sha256"]})
        for name in (REFERENCE_NAME, CANDIDATE_NAME):
            for part in ("validation", "test"):
                values = report[name][part]
                metrics = {f"{name}_{part}_c_index": values["c_index_harrell"],
                           f"{name}_{part}_integrated_brier_1_12": values["integrated_brier_1_12"]}
                metrics.update({f"{name}_{part}_brier_{t}m": v for t, v in values["brier_ipcw"].items()})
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
