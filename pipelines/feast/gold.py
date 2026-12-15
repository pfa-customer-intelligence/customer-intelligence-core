"""Adapter for KKBox features from the Gold views of T08 and the T09 publication log."""

import os

import pandas as pd
import psycopg
from psycopg.rows import dict_row

from .feature_definitions import FEATURE_TIMESTAMP, FEATURES

GOLD_SQL = """
WITH requests AS (
    SELECT customer_key, prediction_at, (prediction_at AT TIME ZONE 'UTC')::date AS end_day
    FROM unnest(%s::text[], %s::timestamptz[]) AS r(customer_key, prediction_at)
), published_requests AS (
    SELECT r.*, p.batch_id, p.batch_pk
    FROM requests AS r
    JOIN publish.v_published_batches AS published ON published.source = 'kkbox'
    JOIN publish.published_batch AS p
      ON p.source = published.source AND p.batch_pk = published.batch_pk
     AND p.batch_id = published.batch_id AND p.published_at <= r.prediction_at
), transactions AS (
    SELECT r.customer_key, r.prediction_at,
           count(*)::double precision AS transaction_count_30d,
           sum(t.actual_amount_paid)::double precision AS paid_amount_30d
    FROM published_requests AS r
    JOIN gold.gold_kkbox_transactions AS t
      ON t.customer_key = r.customer_key AND t._batch_pk = r.batch_pk
     AND t.transaction_date >= r.end_day - 30 AND t.transaction_date < r.end_day
    GROUP BY r.customer_key, r.prediction_at
), listening AS (
    SELECT r.customer_key, r.prediction_at,
           count(distinct l.date::date)::double precision AS listening_days_30d,
           sum(l.total_secs)::double precision AS listening_seconds_30d
    FROM published_requests AS r
    JOIN gold.gold_kkbox_user_logs AS l
      ON l.customer_key = r.customer_key AND l._batch_pk = r.batch_pk
     AND l.date >= r.end_day - 30 AND l.date < r.end_day
    GROUP BY r.customer_key, r.prediction_at
)
SELECT r.customer_key, r.prediction_at AS available_at,
       r.end_day::timestamp AT TIME ZONE 'UTC' AS observed_through, r.batch_id,
       t.transaction_count_30d, t.paid_amount_30d, l.listening_days_30d, l.listening_seconds_30d
FROM published_requests AS r
LEFT JOIN transactions AS t USING (customer_key, prediction_at)
LEFT JOIN listening AS l USING (customer_key, prediction_at)
"""


def read_gold(requests: pd.DataFrame) -> pd.DataFrame:
    with psycopg.connect(
        host=os.environ.get("POSTGRES_HOST", "localhost"),
        port=os.environ.get("POSTGRES_PORT", "5432"),
        dbname=os.environ.get("POSTGRES_DB", "customer_intelligence"),
        user=os.environ.get("POSTGRES_USER", "postgres"),
        password=os.environ.get("POSTGRES_PASSWORD", ""),
        connect_timeout=5,
        row_factory=dict_row,
    ) as connection:
        connection.execute("SET TRANSACTION READ ONLY")
        connection.execute("SET LOCAL TIME ZONE 'UTC'")
        arguments = (
            requests["customer_key"].tolist(),
            [value.to_pydatetime() for value in requests["prediction_at"]],
        )
        records = connection.execute(GOLD_SQL, arguments).fetchall()

    columns = ["customer_key", FEATURE_TIMESTAMP, "observed_through", "batch_id", *FEATURES]
    snapshots = pd.DataFrame.from_records(records, columns=columns)
    for name in (FEATURE_TIMESTAMP, "observed_through"):
        snapshots[name] = pd.to_datetime(snapshots[name], utc=True)
    for name in FEATURES:
        snapshots[name] = snapshots[name].astype("float64")
    return snapshots
