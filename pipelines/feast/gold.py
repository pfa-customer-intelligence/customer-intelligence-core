"""Adaptateur KKBox depuis les tables ``staging`` de T06 et le journal de publication T09.

Historique : pour chaque demande ``(customer_key, prediction_at)``, on retient le lot
dont la publication (``publish.published_batch.published_at``) est la plus récente
parmi celles déjà inscrites **à** ``prediction_at``. Publier un lot plus récent ne
change donc pas une demande historique : elle reste servie par le lot qui était
publié à sa date. C'est l'usage prévu du journal T09 : les vues Gold de T08 ne
montrent que le dernier lot publié et ne peuvent pas répondre d'un état passé.

Les faits viennent des tables ``staging.kkbox_transactions`` et
``staging.kkbox_user_logs`` (T06), filtrées sur ``_batch_pk`` = lot retenu. Les vues
``gold.gold_kkbox_*`` restent le dernier lot publié : le contrat T08 est inchangé.

Sans lot publié à la date de la demande, aucun snapshot n'est produit : l'extraction
rend des variables nulles pour cette demande et la signale (``unavailable_reason``).

Rejeu historique (``availability="replay"``) : tous les lots sont publiés en 2026 alors
que les faits KKBox datent de 2015 à 2017. Pour l'apprentissage et le test sur
l'historique, chaque demande est servie par le dernier lot inscrit au journal, sans
comparaison avec ``prediction_at`` ; le snapshot est réputé connu à la fin de sa
fenêtre (``available_at = observed_through``) et ne porte ni ``published_at`` ni
``observation_end``. Le scoring courant reste en mode ``publication``.

Un client est présent dans le lot retenu s'il y a au moins une ligne, à n'importe quelle
date. Présent sans activité dans la fenêtre : les quatre variables valent 0. Absent :
aucun snapshot, la demande est rendue dans ``GoldRead.absent``.
"""

import os
from typing import NamedTuple

import pandas as pd
import psycopg
from psycopg.rows import dict_row

from .feature_definitions import FEATURE_TIMESTAMP, FEATURE_VERSION, FEATURES

#: Fenêtre d'observation des variables : jours UTC entiers précédant la date de prédiction.
OBSERVATION_WINDOW_DAYS = 30

PUBLICATION_LOG = "publish.published_batch"
TRANSACTIONS_TABLE = "staging.kkbox_transactions"
LOGS_TABLE = "staging.kkbox_user_logs"

#: Modes de lecture du Gold (voir la docstring du module).
AVAILABILITY_MODES = ("publication", "replay")

#: Lot retenu par demande. ``publication`` : le plus récemment publié à ``prediction_at``.
#: ``replay`` : le dernier lot inscrit au journal, pour toutes les demandes.
BATCH_SELECTION = {
    "publication": f"""
    SELECT DISTINCT ON (r.customer_key, r.prediction_at)
           r.customer_key, r.prediction_at, r.end_day,
           p.batch_id, p.batch_pk, p.published_at
    FROM requests AS r
    JOIN {PUBLICATION_LOG} AS p
      ON p.source = 'kkbox' AND p.published_at <= r.prediction_at
    ORDER BY r.customer_key, r.prediction_at, p.published_at DESC, p.batch_pk DESC
""",
    "replay": f"""
    SELECT r.customer_key, r.prediction_at, r.end_day,
           p.batch_id, p.batch_pk, NULL::timestamptz AS published_at
    FROM requests AS r
    CROSS JOIN (
        SELECT batch_id, batch_pk FROM {PUBLICATION_LOG}
        WHERE source = 'kkbox'
        ORDER BY published_at DESC, batch_pk DESC
        LIMIT 1
    ) AS p
""",
}

#: ``GREATEST`` fixe ``available_at`` au plus tardif du début du jour qui suit la fenêtre
#: d'observation et de la publication ; il ignore ``published_at`` nul (rejeu), et
#: ``available_at`` vaut alors ``observed_through``. ``present`` : le client a au moins une
#: ligne dans le lot retenu ; ses variables sans activité dans la fenêtre valent 0.
GOLD_SQL = f"""
WITH requests AS (
    SELECT customer_key, prediction_at,
           (prediction_at AT TIME ZONE 'UTC')::date AS end_day
    FROM unnest(%s::text[], %s::timestamptz[]) AS r(customer_key, prediction_at)
), published AS ({{selection}}), transactions AS (
    SELECT c.customer_key, c.prediction_at,
           count(*)::double precision AS transaction_count_30d,
           sum(t.actual_amount_paid)::double precision AS paid_amount_30d
    FROM published AS c
    JOIN {TRANSACTIONS_TABLE} AS t
      ON t.customer_key = c.customer_key AND t._batch_pk = c.batch_pk
     AND t.transaction_date >= c.end_day - {OBSERVATION_WINDOW_DAYS}
     AND t.transaction_date < c.end_day
    GROUP BY c.customer_key, c.prediction_at
), listening AS (
    SELECT c.customer_key, c.prediction_at,
           count(DISTINCT l.date::date)::double precision AS listening_days_30d,
           sum(l.total_secs)::double precision AS listening_seconds_30d
    FROM published AS c
    JOIN {LOGS_TABLE} AS l
      ON l.customer_key = c.customer_key AND l._batch_pk = c.batch_pk
     AND l.date >= c.end_day - {OBSERVATION_WINDOW_DAYS}
     AND l.date < c.end_day
    GROUP BY c.customer_key, c.prediction_at
)
SELECT c.customer_key, c.prediction_at,
       (EXISTS (SELECT 1 FROM {TRANSACTIONS_TABLE} AS t
                WHERE t.customer_key = c.customer_key AND t._batch_pk = c.batch_pk)
        OR EXISTS (SELECT 1 FROM {LOGS_TABLE} AS l
                   WHERE l.customer_key = c.customer_key AND l._batch_pk = c.batch_pk)) AS present,
       GREATEST(c.end_day::timestamp AT TIME ZONE 'UTC', c.published_at) AS {FEATURE_TIMESTAMP},
       c.end_day::timestamp AT TIME ZONE 'UTC' AS observed_through,
       c.end_day::timestamp AT TIME ZONE 'UTC' AS observation_end,
       c.published_at, c.batch_id,
       COALESCE(t.transaction_count_30d, 0) AS transaction_count_30d,
       COALESCE(t.paid_amount_30d, 0) AS paid_amount_30d,
       COALESCE(l.listening_days_30d, 0) AS listening_days_30d,
       COALESCE(l.listening_seconds_30d, 0) AS listening_seconds_30d
FROM published AS c
LEFT JOIN transactions AS t USING (customer_key, prediction_at)
LEFT JOIN listening AS l USING (customer_key, prediction_at)
"""

GOLD_COLUMNS = [
    "customer_key", FEATURE_TIMESTAMP, "observed_through", "observation_end",
    "published_at", "batch_id", *FEATURES,
]
QUERY_COLUMNS = ["customer_key", "prediction_at", "present", *GOLD_COLUMNS[1:]]

TIME_COLUMNS = (FEATURE_TIMESTAMP, "observed_through", "observation_end", "published_at")
#: Colonnes optionnelles des snapshots que le rejeu ne fournit pas.
REPLAY_OMITTED = ("observation_end", "published_at")


class GoldRead(NamedTuple):
    """Lecture du Gold : snapshots des clients présents, demandes des clients absents du lot."""

    snapshots: pd.DataFrame
    absent: pd.DataFrame


def connect():
    """Connexion PostgreSQL lue depuis les variables ``POSTGRES_*`` (voir .env.example)."""
    return psycopg.connect(
        host=os.environ.get("POSTGRES_HOST", "localhost"),
        port=os.environ.get("POSTGRES_PORT", "5432"),
        dbname=os.environ.get("POSTGRES_DB", "customer_intelligence"),
        user=os.environ.get("POSTGRES_USER", "postgres"),
        password=os.environ.get("POSTGRES_PASSWORD", ""),
        connect_timeout=5,
        row_factory=dict_row,
    )


def read_gold(requests: pd.DataFrame, connection=None, availability: str = "publication") -> GoldRead:
    """Un snapshot par demande servie par le lot retenu selon ``availability``.

    ``publication`` : lot publié à la date de la demande, au plus ; une demande sans lot
    publié à sa date n'a ni snapshot ni entrée dans ``absent``. ``replay`` : dernier lot
    inscrit, pour toutes les demandes. Une demande dont le client n'a aucune ligne dans le
    lot retenu est rendue dans ``absent`` (``customer_key``, ``prediction_at``). La
    fraîcheur n'est pas filtrée ici, elle est appliquée par l'extraction. Deux demandes
    du même client le même jour servies par le même lot donnent le même snapshot : il est
    rendu une seule fois (dédoublonnage sur ``customer_key``, ``available_at``,
    ``batch_id``). ``connection`` permet d'injecter une connexion ouverte (tests PostgreSQL).

    Raises:
        ValueError: aucune demande, ou ``availability`` hors de ``AVAILABILITY_MODES``.
    """
    if availability not in AVAILABILITY_MODES:
        raise ValueError(f"availability doit valoir l'une de {AVAILABILITY_MODES}, pas {availability!r}.")
    if requests.empty:
        raise ValueError("Aucune demande : rien à lire dans Gold.")
    keys = requests["customer_key"].tolist()
    times = [value.to_pydatetime() for value in requests["prediction_at"]]
    owned = connection is None
    if owned:
        connection = connect()
    try:
        if owned:
            connection.execute("SET TRANSACTION READ ONLY")
        connection.execute("SET LOCAL TIME ZONE 'UTC'")
        query = GOLD_SQL.format(selection=BATCH_SELECTION[availability])
        records = connection.execute(query, (keys, times)).fetchall()
    finally:
        if owned:
            connection.close()

    rows = pd.DataFrame.from_records(records, columns=QUERY_COLUMNS)
    present = rows["present"].astype(bool)
    absent = rows.loc[~present, ["customer_key", "prediction_at"]].reset_index(drop=True)
    absent["prediction_at"] = pd.to_datetime(absent["prediction_at"], utc=True).astype("datetime64[ns, UTC]")
    snapshots = _typed_snapshots(rows.loc[present, GOLD_COLUMNS].reset_index(drop=True))
    snapshots = snapshots.drop_duplicates(
        subset=["customer_key", FEATURE_TIMESTAMP, "batch_id"], keep="first"
    ).reset_index(drop=True)
    if availability == "replay":
        snapshots = snapshots.drop(columns=list(REPLAY_OMITTED))
    return GoldRead(snapshots, absent)


def _typed_snapshots(snapshots: pd.DataFrame) -> pd.DataFrame:
    """Types du contrat sur les snapshots lus, y compris quand il n'y en a aucun."""
    if snapshots.empty:
        return pd.DataFrame({
            name: pd.Series(dtype="object" if name in ("customer_key", "batch_id", "feature_version") else
                             "datetime64[ns, UTC]" if name in TIME_COLUMNS else "float64")
            for name in [*GOLD_COLUMNS, "feature_version"]
        })
    for name in TIME_COLUMNS:
        snapshots[name] = pd.to_datetime(snapshots[name], utc=True)
    for name in FEATURES:
        snapshots[name] = snapshots[name].astype("float64")
    snapshots["feature_version"] = FEATURE_VERSION
    return snapshots
