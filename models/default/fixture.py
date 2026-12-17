"""Fixture AmEx reproductible : déroule toute la chaîne T14 hors des données réelles.

La remise réelle T03 (``statements.parquet`` 4,2 Go et ``labels.parquet``, ou les vues
Gold) n'est pas présente sur cette machine. La fixture reproduit la **forme** du jeu
AmEx pour vérifier le code, les contrats et la reproductibilité : elle ne produit
aucun résultat sur données observées.

Elle est explicitement étiquetée ``synthetic`` (``is_synthetic = true``, ``source =
'amex'``) et ne se confond pas avec la remise réelle (``is_synthetic = false``). Taille
par défaut : 600 clients, 18 mois de relevés de mars 2017 à mars 2018, dernier relevé
en mars 2018 comme dans la remise réelle, prévalence d'environ 26 %. Variables :
les trois historiques ``P_2``, ``B_1``, ``D_39`` (liées au défaut par un signal
faible) plus ``B_2``..``B_10``, ``D_40``..``D_45`` et ``S_3`` (bruit et valeurs
manquantes), pour vérifier l'imputation, la sélection et SHAP.

La graine est fixe : la même commande redonne les mêmes fichiers. Aucun identifiant
réel n'est utilisé (identifiants ``SYN-``).
"""

import argparse
import json
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from .contract import DATE_COLUMN, ID_COLUMN, output_outside_repo

FIXTURE_VERSION = "amex_default_fixture_v1"
DEFAULT_CUSTOMERS = 600
DEFAULT_SEED = 42
DEFAULT_MONTHS = 18
#: Variables de la fixture : historiques, variables de bruit, variables presque vides.
HISTORIC = ("P_2", "B_1", "D_39")
NOISE = ("B_2", "B_3", "B_4", "B_5", "B_6", "B_7", "D_40", "D_41", "D_42", "D_43", "S_3")
NEAR_EMPTY = ("D_44", "D_45")
COLUMNS = HISTORIC + NOISE + NEAR_EMPTY


def make_fixture(output_dir, customers=DEFAULT_CUSTOMERS, seed=DEFAULT_SEED,
                 months=DEFAULT_MONTHS, prevalence=0.26):
    """Écrit ``statements.parquet``, ``labels.parquet`` et ``manifest.json`` dans ``output_dir``.

    Retourne le manifeste (agrégé, sans identifiant). Chaque client a une date de dernier
    relevé en mars 2018 ; les derniers relevés sont tous en mars 2018 comme dans T03.
    """
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)
    last_month = pd.Timestamp(date(2018, 3, 1))
    end_dates = [last_month + pd.Timedelta(days=int(day)) for day in rng.integers(0, 31, size=customers).astype("int64")]
    # Historiques courts : 15 % des clients ont 3 à 12 relevés, les autres 13 à 18.
    lengths = np.where(rng.random(customers) < 0.15, rng.integers(3, 13, size=customers),
                       rng.integers(13, months + 1, size=customers))
    records = []
    labels = []
    for index in range(customers):
        identifier = f"SYN-{index:06d}"
        length = int(lengths[index])
        last = end_dates[index]
        risk = rng.normal()
        target = int(risk + rng.normal(0, 0.8) > 0.65)
        # Signal faible des trois historiques vers le défaut, bruit normal, quelques NULL.
        for month in range(length):
            statement_date = (last - pd.DateOffset(months=length - 1 - month)).normalize()
            p2 = np.nan if rng.random() < 0.01 else float(1000 + 400 * risk + rng.normal(0, 300))
            b1 = float(5000 + 2000 * risk + rng.normal(0, 1500) + 10 * month)
            d39 = float(max(0.0, 0.5 + 0.3 * risk + rng.normal(0, 0.4)))
            row = {"source": "amex", "is_synthetic": True, ID_COLUMN: identifier,
                   DATE_COLUMN: statement_date.date(), "P_2": p2, "B_1": b1, "D_39": d39}
            for column in NOISE:
                row[column] = float(rng.normal(100, 50))
            for column in NEAR_EMPTY:
                row[column] = np.nan if rng.random() < 0.97 else float(rng.normal())
            records.append(row)
        labels.append({"source": "amex", ID_COLUMN: identifier, "target": target})
    statements = pd.DataFrame(records)
    label_frame = pd.DataFrame(labels)
    # Prévalence cible : le bruit de risque ne la garantit pas ; on étiquette par le score latent.
    _force_prevalence(label_frame, prevalence, rng)
    statements = statements.sort_values([ID_COLUMN, DATE_COLUMN]).reset_index(drop=True)
    statements.to_parquet(output / "statements.parquet", index=False)
    label_frame = label_frame.sort_values(ID_COLUMN).reset_index(drop=True)
    label_frame.to_parquet(output / "labels.parquet", index=False)
    from .contract import file_digest
    manifest = {
        "description": "Fixture synthétique AmEx T14 (forme T03, aucun résultat observé).",
        "fixture_version": FIXTURE_VERSION,
        "source": "amex",
        "data_origin": "synthetic",
        "is_simulated": True,
        "seed": seed,
        "customers": customers,
        "statements": int(len(statements)),
        "labels": int(len(label_frame)),
        "prevalence_target": float(label_frame["target"].mean()),
        "columns": ["source", "is_synthetic", ID_COLUMN, DATE_COLUMN, *COLUMNS],
        "sorties": [
            {"fichier": "statements.parquet", "lignes": int(len(statements)),
             "sha256": file_digest(output / "statements.parquet")},
            {"fichier": "labels.parquet", "lignes": int(len(label_frame)),
             "sha256": file_digest(output / "labels.parquet")},
        ],
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def _force_prevalence(label_frame, prevalence, rng):
    """Étiquette exactement ``round(prevalence * n)`` défauts (prévalence reproductible)."""
    count = len(label_frame)
    positives = int(round(prevalence * count))
    order = rng.permutation(count)
    label_frame.loc[order[:positives], "target"] = 1
    label_frame.loc[order[positives:], "target"] = 0
    label_frame["target"] = label_frame["target"].astype("int64")


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--customers", type=int, default=DEFAULT_CUSTOMERS)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--months", type=int, default=DEFAULT_MONTHS)
    args = parser.parse_args()
    output = output_outside_repo(args.output)
    manifest = make_fixture(output, args.customers, args.seed, args.months)
    print(json.dumps({"statements": manifest["statements"], "labels": manifest["labels"],
                      "prevalence_target": manifest["prevalence_target"]}, indent=2))


if __name__ == "__main__":
    main()
