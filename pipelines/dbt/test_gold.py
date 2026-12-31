"""Tests de T08 : la fiche est démontrée sur le schéma de dépôt de T06.

1. Les clés client du Gold sont uniques et viennent du dernier lot réussi.
2. Un même identifiant dans deux sources donne deux clients distincts (DAT-01).
3. Une valeur absente reste NULL : elle n'est jamais remplacée par zéro.

Les tests DuckDB tournent toujours. Le test PostgreSQL importe de vrais
Parquet synthétiques avec T06 (LocalStore), lance dbt build sur PostgreSQL,
puis vérifie les trois mêmes critères ; il est ignoré sans T08_POSTGRES_DSN.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import duckdb

DBT_PROJECT = Path(__file__).resolve().parent
CUSTOMERS = [
    ("telco", "telco_customers", "telco:C1", "telco:C2"),
    ("kkbox", "kkbox_members", "kkbox:C1", "kkbox:C2"),
    ("kkbox", "kkbox_train", "kkbox:C1", "kkbox:C2"),
    ("kkbox", "kkbox_transactions", "kkbox:C1", "kkbox:C2"),
    ("kkbox", "kkbox_user_logs", "kkbox:C1", "kkbox:C2"),
    ("amex", "amex_statements", "amex:C1", "amex:C2"),
    ("amex", "amex_labels", "amex:C1", "amex:C2"),
    ("bank", "bank_customers", "bank:ttrs:C1", "bank:ttrs:C2"),
    ("bank", "bank_transactions", "bank:ttrs:C1", "bank:ttrs:C2"),
]


def dbt(*args, environment):
    return subprocess.run(
        [sys.executable, "-m", "dbt.cli.main", *args,
         "--project-dir", str(DBT_PROJECT), "--profiles-dir", str(DBT_PROJECT),
         "--no-partial-parse"],
        env=environment, capture_output=True, text=True,
    )


class GoldBuildTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.database = Path(directory.name) / "t08.duckdb"
        cls.environment = {
            **os.environ,
            "DBT_TARGET": "duckdb",
            "DBT_DUCKDB_PATH": str(cls.database),
        }
        with duckdb.connect(str(cls.database)) as connection:
            connection.execute("CREATE SCHEMA staging")
            connection.execute("CREATE SCHEMA ingestion")
            for source, table, key1, key2 in CUSTOMERS:
                connection.execute(
                    f"CREATE TABLE staging.{table} (customer_key varchar, "
                    "_batch_pk bigint, _source varchar, _origin varchar, "
                    "_row_number bigint, metric_value double)"
                )
                connection.execute(
                    f"INSERT INTO staging.{table} VALUES "
                    f"('{key1}', 1, '{source}', 'observed', 1, NULL), "
                    f"('{key2}', 1, '{source}', 'observed', 2, NULL), "
                    f"('{source}:ANCIEN', 0, '{source}', 'observed', 3, NULL)"
                )
            connection.execute(
                "CREATE VIEW ingestion.v_current_batches AS "
                "SELECT * FROM (VALUES "
                "('telco', 1, 'telco-r1'), ('kkbox', 1, 'kkbox-r1'), "
                "('amex', 1, 'amex-r1'), ('bank', 1, 'bank-r1')) "
                "AS t(source, batch_pk, batch_id)"
            )
            # T09 : les vues gold lisent le dernier lot publié ; ici, le lot 1 de chaque source.
            connection.execute("CREATE SCHEMA publish")
            connection.execute(
                "CREATE VIEW publish.v_published_batches AS "
                "SELECT source, batch_id, batch_pk FROM ingestion.v_current_batches"
            )
        cls.build = dbt("build", environment=cls.environment)

    def test_build_and_all_quality_tests_pass(self):
        self.assertEqual(self.build.returncode, 0, self.build.stdout[-4000:] + self.build.stderr[-2000:])
        self.assertIn("ERROR=0", self.build.stdout)

    def test_keys_are_unique_and_come_from_current_batch(self):
        with duckdb.connect(str(self.database)) as connection:
            total, distinct = connection.execute(
                "SELECT count(*), count(DISTINCT customer_key) FROM gold.gold_telco_customers"
            ).fetchone()
            old = connection.execute(
                "SELECT count(*) FROM gold.gold_telco_customers "
                "WHERE customer_key = 'telco:ANCIEN'"
            ).fetchone()[0]
        self.assertEqual(total, distinct)
        self.assertEqual(total, 2)
        self.assertEqual(old, 0)

    def test_same_identifier_in_two_sources_stays_two_customers(self):
        with duckdb.connect(str(self.database)) as connection:
            rows = connection.execute(
                "SELECT customer_key FROM gold.gold_telco_customers "
                "UNION ALL SELECT customer_key FROM gold.gold_kkbox_members"
            ).fetchall()
        self.assertIn(("telco:C1",), rows)
        self.assertIn(("kkbox:C1",), rows)
        self.assertEqual(len(set(rows)), 4)

    def test_missing_value_is_not_replaced_by_zero(self):
        with duckdb.connect(str(self.database)) as connection:
            total = connection.execute(
                "SELECT count(*) FROM gold.gold_telco_customers"
            ).fetchone()[0]
            null = connection.execute(
                "SELECT count(*) FROM gold.gold_telco_customers WHERE metric_value IS NULL"
            ).fetchone()[0]
            zero = connection.execute(
                "SELECT count(*) FROM gold.gold_telco_customers WHERE metric_value = 0"
            ).fetchone()[0]
        self.assertGreater(total, 0)
        self.assertEqual(null, total)
        self.assertEqual(zero, 0)


@unittest.skipUnless(os.getenv("T08_POSTGRES_DSN"), "PostgreSQL requis : définir T08_POSTGRES_DSN")
class PostgresImportTest(unittest.TestCase):
    """Vérifie la chaîne réelle : Parquet synthétique -> T06 -> dbt build PostgreSQL."""

    def test_t06_import_then_dbt_build_on_postgres(self):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict
        import pyarrow as pa
        import pyarrow.parquet as pq

        dsn = os.environ["T08_POSTGRES_DSN"]
        params = conninfo_to_dict(dsn)
        environment = {
            **os.environ,
            "DBT_TARGET": "postgres",
            "POSTGRES_HOST": params.get("host", "localhost"),
            "POSTGRES_PORT": params.get("port", "5432"),
            "POSTGRES_USER": params.get("user", "postgres"),
            "POSTGRES_PASSWORD": params.get("password", ""),
            "POSTGRES_DB": params.get("dbname", "customer_intelligence"),
        }
        with tempfile.TemporaryDirectory() as root:
            sys.path.insert(0, str(DBT_PROJECT.parent / "ingestion"))
            from importer import run_import
            from objectstore import LocalStore

            from test_ingest import bank_transactions, deposit_bank

            # currency est nullable : laissée vide dans la deuxième ligne.
            transactions = bank_transactions()
            transactions = transactions.set_column(
                transactions.schema.get_field_index("currency"), "currency",
                pa.array(["EUR", None, "EUR"], pa.string()))
            deposit_bank(root, "bank-r1", transactions=transactions)

            result = run_import(LocalStore(root), dsn, "bank", "bank-r1", check_manifest=True)
            self.assertEqual(result.status, "loaded")

            # Un client d'une autre source, déposé sans fusion : même identifiant C1.
            with psycopg.connect(dsn, autocommit=True) as connection:
                connection.execute("DROP SCHEMA IF EXISTS gold, staging_current, reference CASCADE")
                # telco, kkbox et amex ne sont pas importées ici : tables vides, avec
                # les seules colonnes lues par les modèles, pour que dbt build compile.
                for table in ("telco_customers", "kkbox_members", "kkbox_train", "kkbox_transactions",
                              "kkbox_user_logs", "amex_statements", "amex_labels"):
                    connection.execute(
                        f"CREATE TABLE IF NOT EXISTS staging.{table} (customer_key text, _batch_pk bigint)")
                connection.execute(
                    "INSERT INTO ingestion.batches "
                    "(source, batch_id, origin, input_fingerprint, contract_version, "
                    " processing_version, status, finished_at) "
                    "VALUES ('telco', 'telco-r1', 'observed', 'telco-synthetic', "
                    "        'staging-0.1', 'ingest-0.1.0', 'succeeded', now())"
                )
                connection.execute(
                    "INSERT INTO staging.telco_customers VALUES "
                    "('telco:C1', (SELECT batch_pk FROM ingestion.v_current_batches "
                    "              WHERE source = 'telco'))"
                )

            # T09 : les vues gold lisent le dernier lot publié ; les deux lots sont publiés.
            from pipelines.airflow.publication import apply_schema, publish_batch

            apply_schema(dsn)
            with psycopg.connect(dsn, autocommit=True) as connection:
                telco_pk = connection.execute(
                    "SELECT batch_pk FROM ingestion.batches WHERE source = 'telco' AND batch_id = 'telco-r1'"
                ).fetchone()[0]
            self.assertTrue(publish_batch(result.batch_pk, dsn))
            self.assertTrue(publish_batch(telco_pk, dsn))

            build = dbt("build", environment=environment)
            self.assertEqual(build.returncode, 0, build.stdout[-4000:] + build.stderr[-2000:])

            with psycopg.connect(dsn, autocommit=True) as connection:
                bank = connection.execute(
                    "SELECT count(*), count(DISTINCT customer_key) FROM gold.gold_bank_customers"
                ).fetchone()
                self.assertEqual(bank[0], bank[1])
                keys = {r[0] for r in connection.execute(
                    "SELECT customer_key FROM gold.gold_bank_customers "
                    "UNION ALL SELECT customer_key FROM gold.gold_telco_customers"
                ).fetchall()}
                self.assertIn("bank:ttrs:1", keys)
                self.assertIn("telco:C1", keys)
                currencies = connection.execute(
                    "SELECT source_row_number, currency FROM gold.gold_bank_transactions "
                    "ORDER BY source_row_number"
                ).fetchall()
                self.assertEqual(currencies, [(1, "EUR"), (2, None), (3, "EUR")])
                # Fiche client : un index par client, limité au lot, dès le contrôle du lot candidat.
                indexes = ("SELECT tablename, indexdef FROM pg_indexes WHERE schemaname = 'staging' "
                           "AND indexname LIKE '%\\_customer\\_%' ORDER BY tablename")
                bank_index = connection.execute(indexes).fetchall()
                self.assertEqual([table for table, _ in bank_index], ["bank_transactions"])
                self.assertIn(f"(customer_key) WHERE (_batch_pk = {result.batch_pk})", bank_index[0][1])
                kkbox_pk = connection.execute(
                    "INSERT INTO ingestion.batches (source, batch_id, origin, input_fingerprint, contract_version, "
                    " processing_version, status, finished_at) VALUES ('kkbox', 'kkbox-r1', 'observed', 'kkbox', "
                    " 'staging-0.1', 'ingest-0.1.0', 'succeeded', now()) RETURNING batch_pk").fetchone()[0]
                candidate = dbt("run", "--select", "stg_kkbox_*", "--vars", f"candidate_batch_pk: {kkbox_pk}",
                                environment=environment)
                self.assertEqual(candidate.returncode, 0, candidate.stdout[-4000:])
                created = [row for row in connection.execute(indexes).fetchall() if row not in bank_index]
                self.assertEqual([table for table, _ in created], ["kkbox_transactions", "kkbox_user_logs"])
                for _, definition in created:
                    self.assertIn(f"(customer_key) WHERE (_batch_pk = {kkbox_pk})", definition)
                self.assertTrue(publish_batch(kkbox_pk, dsn))
                published = dbt("run", "--select", "stg_kkbox_*", environment=environment)
                self.assertEqual(published.returncode, 0, published.stdout[-4000:])
                self.assertEqual(connection.execute(indexes).fetchall(), bank_index + created)


if __name__ == "__main__":
    unittest.main()
