"""Survie KKBox évaluée comme elle est utilisée : sur les abonnés présents à une date passée.

``kkbox_train`` évalue le modèle depuis l'entrée de chaque membre. Le score et la CLV s'appliquent à des
abonnés déjà suivis, parfois depuis des années. Ce module se place à ``as_of`` : il calcule S(T + h) / S(T)
avec les seules transactions antérieures, puis compare aux départs observés dans les h jours suivants.

L'échantillon et la partition sont ceux de l'entraînement (même graine). Le modèle n'est jamais réajusté.
``as_of + 365 jours`` ne doit pas dépasser la dernière expiration dont le renouvellement est observable.
"""

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from .dataset import split
from .kkbox_predict import conditional_survival, load_model, member_state
from .kkbox_train import HORIZONS_DAYS, read_sample, survival_frame
from .train import calibration_by_risk, output_outside_repo


def landmark(transactions: pd.DataFrame, members: pd.DataFrame, model, as_of, frame: pd.DataFrame,
             population: dict, partition: str = "test") -> dict:
    """Départs prédits contre observés chez les abonnés de ``partition`` présents à ``as_of``.

    ``frame, population`` : résultat de ``survival_frame`` sur les mêmes membres, avec toute la couverture.
    """
    as_of = pd.Timestamp(as_of).normalize()
    if as_of + pd.Timedelta(days=max(HORIZONS_DAYS)) > pd.Timestamp(population["observable_expirations_through"]):
        raise ValueError("Suivi trop court après as_of pour l'horizon le plus long.")
    part = split(frame)[partition].set_index("customer_key")
    known = transactions.loc[pd.to_datetime(transactions["transaction_date"]).lt(as_of)
                             & ("kkbox:" + transactions["msno"].astype(str)).isin(part.index)]
    state = member_state(known, members, as_of).set_index("customer_key")
    present = state.loc[state["unavailable_reason"].isna() & state.index.isin(part.index)]
    tenure = present["tenure_days"].to_numpy()
    survival = conditional_survival(model, present, tenure, HORIZONS_DAYS)
    truth = part.loc[present.index]
    report = {"as_of": as_of.date().isoformat(), "partition": partition, "members": int(len(present)), "horizons": {}}
    for index, horizon in enumerate(HORIZONS_DAYS):
        inside = tenure + horizon <= model.max_training_duration
        departed = (truth["event"].eq(1) & (truth["duration"] <= tenure + horizon)).to_numpy(dtype="float64")[inside]
        predicted = 1 - survival[inside, index]
        report["horizons"][str(horizon)] = {
            "rows": int(inside.sum()), "departures": int(departed.sum()),
            "predicted_departure_rate": float(predicted.mean()), "observed_departure_rate": float(departed.mean()),
            "brier": float(np.mean((predicted - departed) ** 2)),
            "brier_constant_observed_rate": float(departed.mean() * (1 - departed.mean())),
            "calibration_by_risk": calibration_by_risk(predicted, departed, 10)}
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("transactions", "members", "model-dir", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--as-of", type=pd.Timestamp, action="append", required=True)
    parser.add_argument("--partition", choices=("validation", "test"), default="test")
    args = parser.parse_args()
    output = output_outside_repo(args.output)
    if output.exists():
        parser.error("Choisir un nouveau fichier.")
    model, metadata = load_model(args.model_dir)
    transactions, members, _ = read_sample(args.transactions, args.members, metadata["sample"]["size"],
                                           metadata["sample"]["seed"])
    frame, population = survival_frame(transactions, members, metadata["coverage_through"])
    report = {"model_version": metadata["model_version"], "evaluations": [
        landmark(transactions, members, model, as_of, frame, population, args.partition) for as_of in args.as_of]}
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    for row in report["evaluations"]:
        print(row["as_of"], row["partition"], row["members"], {
            h: {k: round(v[k], 4) for k in ("rows", "predicted_departure_rate", "observed_departure_rate", "brier",
                                            "brier_constant_observed_rate")} for h, v in row["horizons"].items()})


if __name__ == "__main__":
    main()
