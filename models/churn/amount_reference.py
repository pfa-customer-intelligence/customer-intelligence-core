"""Référence simple du churn KKBox : taux de départ par tranche de ``paid_amount_30d`` (T33).

Montant nul à part, puis déciles des montants positifs calculés sur l'apprentissage. La
probabilité d'un abonnement est le taux de départ de sa tranche dans l'apprentissage.
Seuil choisi sur la validation comme pour les autres modèles. Aucun réglage.

Point de comparaison seulement, ajouté après lecture du test : le modèle publié, son seuil
et ses scores n'en dépendent pas.
"""

import argparse
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

from .dataset import partition
from .train import choose_threshold, file_digest, metrics, output_outside_repo

COLUMN = "paid_amount_30d"
DECILES = 10


def fit_bands(amounts, labels):
    """Bornes (déciles des montants positifs, doublons fusionnés) et taux de départ par tranche."""
    amounts, labels = np.asarray(amounts, dtype="float64"), np.asarray(labels, dtype="float64")
    if np.isnan(amounts).any() or (amounts < 0).any():
        raise ValueError(f"{COLUMN} doit être connu et positif ou nul.")
    positive = amounts[amounts > 0]
    if not len(positive) or len(positive) == len(amounts):
        raise ValueError("L'apprentissage doit contenir des montants nuls et des montants positifs.")
    # Bornes intérieures, « inférieur ou égal » ; un montant hors de l'apprentissage va dans la tranche extrême.
    # Bornes prises parmi les montants observés : aucune tranche n'est vide.
    edges = np.unique(np.quantile(positive, np.arange(1, DECILES) / DECILES, method="inverted_cdf"))
    edges = edges[edges < positive.max()]
    bands = assign_bands(amounts, edges)
    rates = np.array([labels[bands == band].mean() for band in range(len(edges) + 2)])
    return edges, rates


def assign_bands(amounts, edges):
    """0 pour un montant nul, puis 1 à ``len(edges) + 1`` par montant croissant."""
    amounts = np.asarray(amounts, dtype="float64")
    return np.where(amounts > 0, 1 + np.searchsorted(edges, amounts, side="left"), 0)


def evaluate(parts):
    """Ajuste sur l'apprentissage, choisit le seuil sur la validation, mesure validation et test."""
    data = {name: (parts[name][COLUMN].to_numpy(dtype="float64"), parts[name]["is_churn"].astype("float64").to_numpy())
            for name in ("train", "validation", "test")}
    edges, rates = fit_bands(*data["train"])
    bands = {name: assign_bands(amounts, edges) for name, (amounts, _) in data.items()}
    threshold = choose_threshold(data["validation"][1], rates[bands["validation"]])
    limits = [0.0, *edges.tolist(), None]
    return {
        "column": COLUMN, "threshold": threshold,
        "bands": [{"above": None if band == 0 else limits[band - 1], "up_to": 0.0 if band == 0 else limits[band],
                   "rate_train": float(rates[band]),
                   **{f"rows_{name}": int((bands[name] == band).sum()) for name in data},
                   **{f"rate_{name}": float(data[name][1][bands[name] == band].mean()) if (bands[name] == band).any() else None
                      for name in ("validation", "test")}} for band in range(len(rates))],
        **{name: metrics(data[name][1], rates[bands[name]], threshold) for name in ("validation", "test")},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--features", type=Path, required=True)
    parser.add_argument("--labels", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True,
                        help="Expérience de train.py : mêmes fichiers et mêmes dates exigés.")
    parser.add_argument("--code-revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-f0-9]{40}", args.code_revision):
        parser.error("Indiquer le SHA Git complet du code exécuté.")
    output = output_outside_repo(args.output)
    if output.exists():
        parser.error("Choisir un nouveau fichier de sortie.")
    metadata = json.loads((args.model_dir / "model_metadata.json").read_text(encoding="utf-8"))
    digests = {kind: file_digest(getattr(args, kind)) for kind in ("features", "labels")}
    if digests != metadata["dataset_sha256"]:
        parser.error("Les fichiers ne sont pas ceux de l'expérience comparée.")
    parts, _, _ = partition(pd.read_parquet(args.features), pd.read_parquet(args.labels),
                            *(pd.Timestamp(metadata[name]) for name in ("validation_start", "test_start", "evaluation_at")))
    rows = {name: len(parts[name]) for name in parts}
    if rows != {name: metadata["cohorts"][name]["rows"] for name in rows}:
        parser.error("Les partitions diffèrent de celles de l'expérience comparée.")
    report = {"compared_with": metadata["model_version"], "code_revision": args.code_revision,
              "dataset_sha256": digests, "added_after_test": True, **evaluate(parts)}
    output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
