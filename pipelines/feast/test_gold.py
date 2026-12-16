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
   prédiction, sur les faits du lot retenu uniquement ;
5. en rejeu historique, une demande de 2017 est servie par un lot publié en 2026,
   avec ``available_at = observed_through`` ;
6. un client présent dans le lot sans activité dans la fenêtre a des variables à 0, un
   client absent du lot n'a pas de snapshot et reçoit ``customer_not_in_batch``.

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
from .gold import GoldRead, read_gold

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
                # Client présent dans le lot 1, sans activité dans les fenêtres testées.
                ("kkbox:calme", dt.date(2016, 1, 1), 120.0),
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

    @staticmethod
    def _requests(rows):
        return pd.DataFrame({
            "customer_key": [row[0] for row in rows],
            "prediction_at": pd.to_datetime([row[1] for row in rows], utc=True),
        })

    def _read(self, rows, availability="publication") -> GoldRead:
        with self.psycopg.connect(self.dsn, row_factory=self.psycopg.rows.dict_row) as connection:
            return read_gold(self._requests(rows), connection=connection, availability=availability)

    def _publish_only_late_batch(self):
        """Journal réduit à un lot publié le 15 décembre 2026 portant une transaction de 2017."""
        with self.psycopg.connect(self.dsn) as connection:
            connection.execute("DELETE FROM publish.published_batch")
            connection.execute(
                "INSERT INTO publish.published_batch (source, batch_id, batch_pk, published_at) "
                "VALUES ('kkbox', 'kkbox-2026-12', 3, %s)",
                (dt.datetime(2026, 12, 15, tzinfo=dt.timezone.utc),),
            )
            _insert_transactions(connection, 3, [("kkbox:membre", 15.0, dt.date(2017, 2, 10))])
            connection.commit()

    def _extract(self, rows, availability="publication"):
        snapshots, absent = self._read(rows, availability)
        return extract(self._requests(rows), snapshots, availability_basis=availability, absent=absent)

    def test_historical_request_is_served_by_the_batch_published_at_its_date(self):
        snapshots, _ = self._read([("kkbox:membre", "2017-03-05T00:00Z"),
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
        snapshots, absent = self._read([("kkbox:membre", "2017-02-20T00:00Z")])
        self.assertTrue(snapshots.empty)
        # Sans lot retenu, la demande n'est pas « absente du lot » : son motif reste inchangé.
        self.assertTrue(absent.empty)

    def test_replay_serves_2017_requests_from_a_batch_published_in_2026(self):
        self._publish_only_late_batch()
        rows = [("kkbox:membre", "2017-03-01T00:00Z")]
        published = self._extract(rows, "publication")
        self.assertEqual(published.loc[0, "unavailable_reason"], "no_snapshot_before_prediction")
        self.assertTrue(published.loc[0, list(FEATURES)].isna().all())
        self.assertIsNone(published.loc[0, "availability_basis"])

        replayed = self._extract(rows, "replay").iloc[0]
        self.assertTrue(pd.isna(replayed["unavailable_reason"]))
        self.assertEqual(replayed["transaction_count_30d"], 1.0)
        self.assertEqual(replayed["paid_amount_30d"], 15.0)
        self.assertEqual(replayed["batch_id"], "kkbox-2026-12")
        midnight = pd.Timestamp("2017-03-01T00:00Z")
        self.assertEqual(replayed["available_at"], midnight)
        self.assertEqual(replayed["observed_through"], midnight)
        self.assertTrue(pd.isna(replayed["published_at"]))
        self.assertTrue(pd.isna(replayed["observation_end"]))
        self.assertEqual(replayed["availability_basis"], "replay")

    def test_replay_snapshots_omit_publication_columns(self):
        self._publish_only_late_batch()
        snapshots, absent = self._read([("kkbox:membre", "2017-03-01T00:00Z")], "replay")
        self.assertNotIn("published_at", snapshots.columns)
        self.assertNotIn("observation_end", snapshots.columns)
        self.assertEqual(snapshots.loc[0, "available_at"], snapshots.loc[0, "observed_through"])
        self.assertTrue(absent.empty)

    def test_present_customer_without_activity_in_window_has_zero_features(self):
        result = self._extract([("kkbox:calme", "2017-03-05T00:00Z")])
        self.assertEqual(result.loc[0, list(FEATURES)].tolist(), [0.0, 0.0, 0.0, 0.0])
        self.assertTrue(pd.isna(result.loc[0, "unavailable_reason"]))
        self.assertEqual(result.loc[0, "batch_id"], "kkbox-2017-02")
        self.assertEqual(result.loc[0, "availability_basis"], "publication")

    def test_present_customer_with_only_transactions_has_zero_listening(self):
        # Le lot de 2026 n'a qu'une transaction de membre, aucun journal d'écoute.
        self._publish_only_late_batch()
        result = self._extract([("kkbox:membre", "2017-03-01T00:00Z")], "replay")
        self.assertEqual(result.loc[0, "listening_days_30d"], 0.0)
        self.assertEqual(result.loc[0, "listening_seconds_30d"], 0.0)

    def test_customer_absent_from_batch_is_reported(self):
        rows = [("kkbox:inconnue", "2017-03-05T00:00Z"), ("kkbox:membre", "2017-03-05T00:00Z")]
        snapshots, absent = self._read(rows)
        self.assertEqual(snapshots["customer_key"].tolist(), ["kkbox:membre"])
        self.assertEqual(absent["customer_key"].tolist(), ["kkbox:inconnue"])
        self.assertEqual(absent.loc[0, "prediction_at"], pd.Timestamp("2017-03-05T00:00Z"))
        result = self._extract(rows)
        self.assertTrue(result.loc[0, list(FEATURES)].isna().all())
        self.assertEqual(result.loc[0, "unavailable_reason"], "customer_not_in_batch")
        self.assertIsNone(result.loc[0, "availability_basis"])
        self.assertTrue(pd.isna(result.loc[1, "unavailable_reason"]))
        # Même règle en rejeu.
        replayed = self._extract(rows, "replay")
        self.assertEqual(replayed.loc[0, "unavailable_reason"], "customer_not_in_batch")

    def test_same_day_requests_share_one_snapshot_and_are_both_served(self):
        rows = [("kkbox:membre", "2017-03-05T08:00Z"), ("kkbox:membre", "2017-03-05T15:00Z")]
        for availability in ("publication", "replay"):
            with self.subTest(availability=availability):
                snapshots, _ = self._read(rows, availability)
                self.assertEqual(len(snapshots), 1)
                result = self._extract(rows, availability)
                self.assertTrue(result["unavailable_reason"].isna().all())
                self.assertEqual(result["availability_basis"].tolist(), [availability] * 2)
                self.assertEqual(result.loc[0, "batch_id"], result.loc[1, "batch_id"])
                self.assertEqual(result.loc[0, list(FEATURES)].tolist(),
                                 result.loc[1, list(FEATURES)].tolist())
        # Publication : lot 1 (février, 2 transactions) ; rejeu : lot 2 (rien avant le 5 mars).
        published = self._extract(rows, "publication")
        self.assertEqual(published["transaction_count_30d"].tolist(), [2.0, 2.0])
        replayed = self._extract(rows, "replay")
        self.assertEqual(replayed["batch_id"].tolist(), ["kkbox-2017-03", "kkbox-2017-03"])

    def test_invalid_availability_is_refused(self):
        with self.assertRaisesRegex(ValueError, "availability"):
            self._read([("kkbox:membre", "2017-03-05T00:00Z")], "latest")

    def test_extract_uses_gold_snapshots_and_preserves_contract(self):
        requests = pd.DataFrame({
            "customer_key": ["kkbox:membre", "kkbox:inconnue"],
            "prediction_at": pd.to_datetime(["2017-03-05T00:00Z", "2017-03-05T00:00Z"], utc=True),
        })
        with self.psycopg.connect(self.dsn, row_factory=self.psycopg.rows.dict_row) as connection:
            snapshots, _ = read_gold(requests.iloc[:1].copy(), connection=connection)
        connection.close()
        result = extract(requests, snapshots)
        self.assertEqual(result.loc[0, "batch_id"], "kkbox-2017-02")
        self.assertEqual(result.loc[0, "transaction_count_30d"], 2.0)
        self.assertTrue(result.loc[1, list(FEATURES)].isna().all())


if __name__ == "__main__":
    unittest.main()
