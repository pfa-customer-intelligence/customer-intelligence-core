"""Génère un jeu synthétique minimal pour la recette Feast → entraînement → scoring → MLflow.

Aucune donnée cliente réelle : clés, dates et valeurs sont fabriquées. La sortie est
écrite hors du dépôt (par défaut ``../data/churn``, à côté du dépôt).

Produit :

- ``facts_transactions.parquet`` et ``facts_user_logs.parquet`` : faits synthétiques
  datés, au schéma des tables ``staging`` de T06 ;
- ``snapshots.parquet`` : snapshots dérivés des faits par le même calcul que
  l'adaptateur Gold (fenêtre de 30 jours UTC, un snapshot par lot) ;
- ``requests.parquet`` : demandes ``customer_key``, ``prediction_at`` (une par client
  et par cohorte mensuelle, décembre 2016 à mai 2017) ;
- ``labels.parquet`` : labels KKBox synthétiques (``expires_at``, ``label_known_at``,
  ``is_churn``) ;
- ``gold_seed.sql`` : mêmes faits et journal T09 en SQL PostgreSQL pour ``--gold``.

Exemple depuis la racine du dépôt :

    python -m pipelines.feast.make_fixture --output ../data/churn --seed 42
"""

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from .feature_definitions import FEATURE_VERSION, FEATURES

#: Mois de cohortes : la prédiction tombe le 20 du mois suivant, la fenêtre porte sur le mois.
COHORTS = ["2016-12", "2017-01", "2017-02", "2017-03", "2017-04", "2017-05"]


def to_utc(value):
    """Instant UTC depuis un timestamp déjà avec fuseau, ou une chaîne ISO 8601."""
    stamp = pd.Timestamp(value)
    return stamp if stamp.tzinfo is not None else stamp.tz_localize("UTC")


def _month_bounds(month: str):
    start = pd.Timestamp(f"{month}-01", tz="UTC")
    return start, start + pd.offsets.MonthBegin(1)


def build(output: Path, customers: int = 400, seed: int = 42) -> dict:
    """Faits quotidiens par client, lots cumulatifs, snapshots et labels synthétiques.

    Chaque lot ``kkbox-synthetic-<mois>`` est une remise complète des faits observés
    jusqu'à la fin du mois, publiée le 2 du mois suivant : c'est ce que T06/T08/T09
    gardent pour un lot (mêmes lignes ré-importées sous un nouveau ``_batch_pk``).
    """
    rng = np.random.default_rng(seed)
    keys = [f"kkbox:synthetic-{i:04d}" for i in range(customers)]
    latent = rng.normal(size=customers)

    transactions, logs, publications, requests, labels = [], [], [], [], []
    for order, month in enumerate(COHORTS, start=1):
        start, end = _month_bounds(month)
        batch_id = f"kkbox-synthetic-{month}"
        prediction = end + pd.Timedelta(days=19)
        # Le lot de la cohorte est publié à l'instant de prédiction et contient les faits
        # observés jusqu'au début du jour de prédiction : la fenêtre de 30 jours UTC
        # précédant la prédiction est donc entièrement couverte par le lot.
        publications.append({
            "source": "kkbox", "batch_id": batch_id, "batch_pk": order,
            "published_at": prediction,
        })
        fact_day = start - pd.Timedelta(days=30)
        while fact_day < prediction:
            for index, key in enumerate(keys):
                noise = rng.normal(size=2)
                activity = latent[index] + noise[0] * 0.6
                if rng.random() < 1 / (1 + np.exp(-1.6 - activity)):
                    logs.append({
                        "batch_pk": order, "customer_key": key, "date": fact_day,
                        "total_secs": float(round(max(0.0, 600 + 120 * activity + 60 * noise[1]), 2)),
                    })
                if rng.random() < 1 / (1 + np.exp(-2.0 - activity)):
                    transactions.append({
                        "batch_pk": order, "customer_key": key,
                        "actual_amount_paid": float(round(max(0.0, 40 + 25 * activity), 2)),
                        "transaction_date": fact_day,
                    })
            fact_day += pd.Timedelta(days=1)
        for index, key in enumerate(keys):
            expires_at = prediction + pd.Timedelta(days=10)
            requests.append({"customer_key": key, "prediction_at": prediction})
            labels.append({
                "customer_key": key, "prediction_at": prediction,
                "expires_at": expires_at,
                "label_known_at": expires_at + pd.Timedelta(days=30),
                "is_churn": int(rng.random() < 1 / (1 + np.exp(0.9 * latent[index]))),
            })
    transactions = pd.DataFrame(transactions)
    logs = pd.DataFrame(logs)
    publications = pd.DataFrame(publications)
    requests = pd.DataFrame(requests)
    labels = pd.DataFrame(labels)
    snapshots = derive_snapshots(transactions, logs, publications)
    labels["is_churn"] = labels["is_churn"].astype("int8")
    requests["prediction_at"] = pd.to_datetime(requests["prediction_at"], utc=True)
    labels["prediction_at"] = pd.to_datetime(labels["prediction_at"], utc=True)
    for name in ("expires_at", "label_known_at"):
        labels[name] = pd.to_datetime(labels[name], utc=True)

    output.mkdir(parents=True, exist_ok=True)
    transactions.to_parquet(output / "facts_transactions.parquet", index=False)
    logs.to_parquet(output / "facts_user_logs.parquet", index=False)
    publications.to_parquet(output / "publications.parquet", index=False)
    snapshots.to_parquet(output / "snapshots.parquet", index=False)
    requests.to_parquet(output / "requests.parquet", index=False)
    labels.to_parquet(output / "labels.parquet", index=False)
    (output / "gold_seed.sql").write_text(_gold_seed(transactions, logs, publications), encoding="utf-8")
    return {"requests": len(requests), "snapshots": len(snapshots), "labels": len(labels),
            "transactions": len(transactions), "logs": len(logs)}


def derive_snapshots(transactions, logs, publications) -> pd.DataFrame:
    """Snapshots au contrat T10, calculés comme l'adaptateur Gold.

    Le calcul Gold prend les 30 jours UTC entiers précédant la date de prédiction
    (``[prediction_day - 30, prediction_day)``) sur les faits du lot publié à cette
    date. Un snapshot est produit par lot et par date de prédiction servie : ici,
    chaque cohorte a sa date de prédiction (le 20 du mois suivant), et le lot de la
    cohorte est celui publié avant cette date.
    """
    rows = []
    publications = publications.sort_values("published_at").reset_index(drop=True)
    for month in COHORTS:
        _, end = _month_bounds(month)
        prediction = end + pd.Timedelta(days=19)
        prediction_day = prediction.normalize()
        chosen = publications.loc[publications["published_at"].le(prediction)].iloc[-1]
        batch = transactions.loc[transactions["batch_pk"].eq(chosen["batch_pk"])]
        batch_logs = logs.loc[logs["batch_pk"].eq(chosen["batch_pk"])]
        start = prediction_day - pd.Timedelta(days=30)
        observed_through = prediction_day
        for key in sorted(set(batch["customer_key"]) | set(batch_logs["customer_key"])):
            paid = batch.loc[
                batch["customer_key"].eq(key)
                & batch["transaction_date"].ge(start)
                & batch["transaction_date"].lt(prediction_day)
            ]
            listened = batch_logs.loc[
                batch_logs["customer_key"].eq(key)
                & batch_logs["date"].ge(start)
                & batch_logs["date"].lt(prediction_day)
            ]
            rows.append({
                "customer_key": key, "observed_through": observed_through,
                "available_at": to_utc(chosen["published_at"]),
                "observation_end": observed_through,
                "published_at": to_utc(chosen["published_at"]),
                "batch_id": chosen["batch_id"], "feature_version": FEATURE_VERSION,
                "transaction_count_30d": float(len(paid)),
                "paid_amount_30d": float(round(paid["actual_amount_paid"].sum(), 2)),
                "listening_days_30d": float(listened["date"].nunique()),
                "listening_seconds_30d": float(round(listened["total_secs"].sum(), 2)),
            })
    frame = pd.DataFrame(rows, columns=[
        "customer_key", "observed_through", "available_at", "observation_end", "published_at",
        "batch_id", "feature_version", *FEATURES,
    ])
    for name in ("observed_through", "available_at", "observation_end", "published_at"):
        frame[name] = pd.to_datetime(frame[name], utc=True)
    return frame


def _literal(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, pd.Timestamp):
        return "'" + value.tz_convert("UTC").strftime("%Y-%m-%d %H:%M:%S.%f+00") + "'"
    if isinstance(value, (float, np.floating)):
        return repr(float(value))
    if isinstance(value, (int, np.integer)):
        return str(int(value))
    return "'" + str(value).replace("'", "''") + "'"


def _gold_seed(transactions, logs, publications) -> str:
    lines = [
        "CREATE SCHEMA IF NOT EXISTS publish;",
        "CREATE SCHEMA IF NOT EXISTS staging;",
        "CREATE TABLE IF NOT EXISTS publish.published_batch (source text, batch_id text, "
        "batch_pk bigint, published_at timestamptz);",
        "CREATE TABLE IF NOT EXISTS staging.kkbox_transactions (_batch_pk bigint, customer_key text, "
        "actual_amount_paid double precision, transaction_date date);",
        "CREATE TABLE IF NOT EXISTS staging.kkbox_user_logs (_batch_pk bigint, customer_key text, "
        "date date, total_secs double precision);",
    ]
    for _, row in publications.iterrows():
        lines.append(
            "INSERT INTO publish.published_batch VALUES ('kkbox', %s, %d, %s);"
            % (_literal(row["batch_id"]), row["batch_pk"], _literal(to_utc(row["published_at"])))
        )
    for _, row in transactions.iterrows():
        lines.append(
            "INSERT INTO staging.kkbox_transactions VALUES (%d, %s, %s, DATE %s);"
            % (row["batch_pk"], _literal(row["customer_key"]), _literal(row["actual_amount_paid"]),
               _literal(row["transaction_date"].strftime("%Y-%m-%d")))
        )
    for _, row in logs.iterrows():
        lines.append(
            "INSERT INTO staging.kkbox_user_logs VALUES (%d, %s, DATE %s, %s);"
            % (row["batch_pk"], _literal(row["customer_key"]), _literal(row["date"].strftime("%Y-%m-%d")),
               _literal(row["total_secs"]))
        )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("../data/churn"))
    parser.add_argument("--customers", type=int, default=400)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[2]
    output = args.output.resolve()
    if output.is_relative_to(repo):
        parser.error("Le jeu synthétique contient des clés : le placer hors du dépôt.")
    summary = build(output, customers=args.customers, seed=args.seed)
    print(f"Jeu synthétique écrit dans {output} : {summary}")


if __name__ == "__main__":
    main()
