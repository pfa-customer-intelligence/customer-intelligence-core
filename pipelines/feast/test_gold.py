"""Validation de l'adaptateur Gold KKBox (T10) contre un PostgreSQL réel.

Ce test construit une base PostgreSQL jetable qui reproduit les seuls objets lus par
l'adaptateur :

- ``publish.published_batch`` : le journal de publication de T09, avec deux lots
  publiés à des dates différentes (un lot ancien publié le 1er mars, un lot plus
  récent publié le 1er avril) ;
- ``staging.kkbox_transactions`` et ``staging.kkbox_user_logs`` : les tables de dépôt
  de T06, avec les colonnes techniques ``_batch_pk`` et ``customer_key`` et les
  colonnes de faits du contrat KKBox.

Il démontre que :

1. une demande historique (date de prédiction le 1er mars) reste servie par le lot qui
   était publié à cette date, même après la publication d'un lot plus récent ;
2. une demande postérieure à la seconde publication utilise le lot plus récent ;
3. une demande antérieure à toute publication ne renvoie aucun snapshot (variables
   nulles à l'extraction) ;
4. les variables sont calculées sur la fenêtre de 30 jours UTC précédant la date de
   prédiction, sur les faits du lot retenu uniquement.

Prérequis, jamais ignoré : ``T10_POSTGRES_DSN`` (rôle autorisé à créer une base). Chaque
exécution crée puis supprime sa propre base.

    T10_POSTGRES_DSN="host=127.0.0.1 port=55432 user=postgres password=... dbname=postgres" \\
        python -m unittest pipelines.feast.test_gold -v
"""

import datetime as dt
import os
import unittest
import uuid

import pandas as pd

from .extract import extract
from .feature_definitions import FEATURES
from .gold import read_gold

ADMIN_DSN = os.getenv("T10_POSTGRES_DSN")

PACKAGE_SCHEMA = """
CREATE SCHEMA IF NOT EXISTS publish;
CREATE SCHEMA IF NOT EXISTS staging;
CREATE TABLE publish.published_batch (
    source       text        NOT NULL,
    batch_id     text        NOT NULL,
    batch_pk     bigint      NOT NULL,
    published_at timestamptz NOT NULL,
    PRIMARY KEY (source, batch_id)
);
CREATE TABLE staging.kkbox_transactions (
    _batch_pk bigint, _source text, _origin text, _row_number bigint,
    customer_key text NOT NULL, msno text, payment_method_id double precision,
    payment_plan_days double precision, plan_list_price double precision,
    actual_amount_paid double precision, is_auto_renew double precision,
    transaction_date date, membership_expire_date date, is_cancel double precision
);
CREATE TABLE staging.kkbox_user_logs (
    _batch_pk bigint, _source text, _origin text, _row_number bigint,
    customer_key text NOT NULL, msno text, date date, num_25 double precision,
    num_50 double precision, num_75 double precision, num_985 double precision,
    num_100 double precision, num_unq double precision, total_secs double precision
);
"""


def _insert_transactions(connection, batch_pk, rows):
    with connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO staging.kkbox_transactions "
            "(_batch_pk, _source, _origin, _row_number, customer_key, msno, actual_amount_paid, "
            " transaction_date, membership_expire_date) VALUES (%s, 'kkbox', 'observed', %s, %s, %s, %s, %s, %s)",
            [(batch_pk, n, key, key.removeprefix("kkbox:"), amount, day, day)
             for n, (key, amount, day) in enumerate(rows, start=1)],
        )


def _insert_logs(connection, batch_pk, rows):
    with connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO staging.kkbox_user_logs "
            "(_batch_pk, _source, _origin, _row_number, customer_key, msno, date, total_secs) "
            "VALUES (%s, 'kkbox', 'observed', %s, %s, %s, %s, %s)",
            [(batch_pk, n, key, key.removeprefix("kkbox:"), day, secs)
             for n, (key, day, secs) in enumerate(rows, start=1)],
        )


@unittest.skipUnless(ADMIN_DSN, "PostgreSQL réel requis : définir T10_POSTGRES_DSN")
class PostgresGoldTest(unittest.TestCase):
    def setUp(self):
        import psycopg
        from psycopg.conninfo import make_conninfo

        self.psycopg = psycopg
        self.name = f"t10_{uuid.uuid4().hex[:12]}"
        with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            admin.execute(f'CREATE DATABASE "{self.name}"')
        self.addCleanup(self._drop, self.name)
        self.dsn = make_conninfo(ADMIN_DSN, dbname=self.name)
        with psycopg.connect(self.dsn, autocommit=True) as connection:
            connection.execute(PACKAGE_SCHEMA)
        # Lot 1 (batch_pk = 1) publié le 1er mars ; lot 2 (batch_pk = 2) publié le 1er avril.
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                "INSERT INTO publish.published_batch (source, batch_id, batch_pk, published_at) "
                "VALUES ('kkbox', 'kkbox-2017-02', 1, %s), ('kkbox', 'kkbox-2017-03', 2, %s)",
                (dt.datetime(2017, 3, 1, tzinfo=dt.timezone.utc),
                 dt.datetime(2017, 4, 1, tzinfo=dt.timezone.utc)),
            )
            connection.commit()
        with psycopg.connect(self.dsn) as connection:
            _insert_transactions(connection, 1, [
                ("kkbox:membre", 10.0, dt.date(2017, 2, 10)),
                ("kkbox:membre", 20.0, dt.date(2017, 2, 20)),
                ("kkbox:membre", 30.0, dt.date(2017, 1, 1)),  # hors fenêtre de février
            ])
            _insert_logs(connection, 1, [
                ("kkbox:membre", dt.date(2017, 2, 10), 600.0),
                ("kkbox:membre", dt.date(2017, 2, 20), 900.0),
            ])
            # Le lot 2 a des valeurs différentes pour le même client : on doit distinguer les lots.
            _insert_transactions(connection, 2, [
                ("kkbox:membre", 99.0, dt.date(2017, 3, 10)),
            ])
            _insert_logs(connection, 2, [
                ("kkbox:membre", dt.date(2017, 3, 10), 3000.0),
            ])
            connection.commit()

    def _drop(self, name):
        with self.psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

    def _read(self, rows):
        requests = pd.DataFrame({
            "customer_key": [row[0] for row in rows],
            "prediction_at": pd.to_datetime([row[1] for row in rows], utc=True),
        })
        with self.psycopg.connect(self.dsn, row_factory=self.psycopg.rows.dict_row) as connection:
            return read_gold(requests, connection=connection)

    def test_historical_request_is_served_by_the_batch_published_at_its_date(self):
        snapshots = self._read([("kkbox:membre", "2017-03-05T00:00Z"),
                                ("kkbox:membre", "2017-04-05T00:00Z")])
        self.assertEqual(snapshots["batch_id"].tolist(), ["kkbox-2017-02", "kkbox-2017-03"])
        # La fenêtre du 5 mars (30 jours avant le 5 mars) porte sur février : deux transactions.
        first = snapshots.iloc[0]
        self.assertEqual(first["transaction_count_30d"], 2.0)
        self.assertEqual(first["paid_amount_30d"], 30.0)
        self.assertEqual(first["listening_days_30d"], 2.0)
        self.assertEqual(first["listening_seconds_30d"], 1500.0)
        # Le 5 avril, la fenêtre du lot 2 porte sur mars : une transaction à 99.
        second = snapshots.iloc[1]
        self.assertEqual(second["transaction_count_30d"], 1.0)
        self.assertEqual(second["paid_amount_30d"], 99.0)

    def test_request_before_any_publication_has_no_snapshot(self):
        snapshots = self._read([("kkbox:membre", "2017-02-20T00:00Z")])
        self.assertTrue(snapshots.empty)

    def test_extract_uses_gold_snapshots_and_preserves_contract(self):
        requests = pd.DataFrame({
            "customer_key": ["kkbox:membre", "kkbox:inconnue"],
            "prediction_at": pd.to_datetime(["2017-03-05T00:00Z", "2017-03-05T00:00Z"], utc=True),
        })
        with self.psycopg.connect(self.dsn, row_factory=self.psycopg.rows.dict_row) as connection:
            snapshots = read_gold(requests.iloc[:1].copy(), connection=connection)
        connection.close()
        result = extract(requests, snapshots)
        self.assertEqual(result.loc[0, "batch_id"], "kkbox-2017-02")
        self.assertEqual(result.loc[0, "transaction_count_30d"], 2.0)
        self.assertTrue(result.loc[1, list(FEATURES)].isna().all())


if __name__ == "__main__":
    unittest.main()
