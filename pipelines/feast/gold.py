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
"""

import os

import pandas as pd
import psycopg
from psycopg.rows import dict_row

from .feature_definitions import FEATURE_TIMESTAMP, FEATURE_VERSION, FEATURES

#: Fenêtre d'observation des variables : jours UTC entiers précédant la date de prédiction.
OBSERVATION_WINDOW_DAYS = 30

PUBLICATION_LOG = "publish.published_batch"
TRANSACTIONS_TABLE = "staging.kkbox_transactions"
LOGS_TABLE = "staging.kkbox_user_logs"

#: Un lot publié à ``prediction_at`` est utilisable ; ``GREATEST`` fixe ``available_at`` au
#: plus tardif du début du jour qui suit la fenêtre d'observation et de la publication.
GOLD_SQL = f"""
WITH requests AS (
    SELECT customer_key, prediction_at,
           (prediction_at AT TIME ZONE 'UTC')::date AS end_day
    FROM unnest(%s::text[], %s::timestamptz[]) AS r(customer_key, prediction_at)
), published AS (
    SELECT DISTINCT ON (r.customer_key, r.prediction_at)
           r.customer_key, r.prediction_at, r.end_day,
           p.batch_id, p.batch_pk, p.published_at
    FROM requests AS r
    JOIN {PUBLICATION_LOG} AS p
      ON p.source = 'kkbox' AND p.published_at <= r.prediction_at
    ORDER BY r.customer_key, r.prediction_at, p.published_at DESC, p.batch_pk DESC
), transactions AS (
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
SELECT c.customer_key,
       GREATEST(c.end_day::timestamp AT TIME ZONE 'UTC', c.published_at) AS {FEATURE_TIMESTAMP},
       c.end_day::timestamp AT TIME ZONE 'UTC' AS observed_through,
       c.end_day::timestamp AT TIME ZONE 'UTC' AS observation_end,
       c.published_at, c.batch_id,
       t.transaction_count_30d, t.paid_amount_30d,
       l.listening_days_30d, l.listening_seconds_30d
FROM published AS c
LEFT JOIN transactions AS t USING (customer_key, prediction_at)
LEFT JOIN listening AS l USING (customer_key, prediction_at)
"""

GOLD_COLUMNS = [
    "customer_key", FEATURE_TIMESTAMP, "observed_through", "observation_end",
    "published_at", "batch_id", *FEATURES,
]

TIME_COLUMNS = (FEATURE_TIMESTAMP, "observed_through", "observation_end", "published_at")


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


def read_gold(requests: pd.DataFrame, connection=None) -> pd.DataFrame:
    """Un snapshot par demande servie par un lot publié à sa date, au plus.

    Les demandes sans lot publié à leur date sont absentes du résultat : après
    extraction, leurs variables restent nulles. La fraîcheur n'est pas filtrée ici,
    elle est appliquée par ``extract.retain_fresh``. ``connection`` permet d'injecter
    une connexion ouverte (tests PostgreSQL).
    """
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
        records = connection.execute(GOLD_SQL, (keys, times)).fetchall()
    finally:
        if owned:
            connection.close()

    snapshots = pd.DataFrame.from_records(records, columns=GOLD_COLUMNS)
    if snapshots.empty:
        snapshots = pd.DataFrame({
            name: pd.Series(dtype="object" if name in ("customer_key", "batch_id", "feature_version") else
                             "datetime64[ns, UTC]" if name in TIME_COLUMNS else "float64")
            for name in [*GOLD_COLUMNS, "feature_version"]
        })
        return snapshots
    for name in TIME_COLUMNS:
        snapshots[name] = pd.to_datetime(snapshots[name], utc=True)
    for name in FEATURES:
        snapshots[name] = snapshots[name].astype("float64")
    snapshots["feature_version"] = FEATURE_VERSION
    return snapshots
