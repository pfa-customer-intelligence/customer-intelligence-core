"""Tests de T08 : les critères de la fiche sont démontrés sur un schéma Silver synthétique.

1. Les clés et les règles de qualité sont respectées.
2. Les sources restent séparées : deux sources ne sont jamais fusionnées.
3. Une valeur absente reste absente : elle n'est jamais remplacée par zéro.
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import duckdb

DBT_PROJECT = Path(__file__).resolve().parent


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
        cls.database = Path(directory.name) / "gold.duckdb"
        cls.environment = {
            **os.environ,
            "DBT_TARGET": "duckdb",
            "DBT_DUCKDB_PATH": str(cls.database),
        }
        with duckdb.connect(str(cls.database)) as connection:
            connection.execute("CREATE SCHEMA silver")
            connection.execute("CREATE SCHEMA publish")
            connection.execute(
                "CREATE TABLE silver.telco_clean AS "
                "SELECT * FROM (VALUES ('telco:telco:C1'), ('telco:telco:C2')) AS t(customer_key)"
            )
            connection.execute(
                "CREATE TABLE silver.kkbox_members_clean AS "
                "SELECT * FROM (VALUES ('kkbox:kkbox:C1')) AS t(members_key)"
            )
            connection.execute(
                "CREATE TABLE silver.amex_labels AS "
                "SELECT * FROM (VALUES ('amex:C1')) AS t(customer_id)"
            )
            connection.execute(
                "CREATE TABLE silver.bank_customers AS "
                "SELECT * FROM (VALUES ('bank:ttrs:C1')) AS t(customer_id)"
            )
            # Telco et KKBox portent tous deux un client « C1 » : ce sont deux
            # clients distincts, provenant de deux sources distinctes.
            connection.execute(
                """
                CREATE TABLE publish.customer_assignment (gold_customer_id varchar,
                    group_id varchar, cohort_start_date date, locked_at timestamp)
                """
            )
            connection.execute(
                """
                INSERT INTO publish.customer_assignment VALUES
                    ('telco:telco-r1:telco:telco:C1', 'g1', DATE '2026-01-01', TIMESTAMP '2026-01-02 00:00:00'),
                    ('telco:telco-r1:telco:telco:C2', 'g1', DATE '2026-01-01', TIMESTAMP '2026-01-02 00:00:00'),
                    ('kkbox:kkbox-r1:kkbox:kkbox:C1', 'g2', DATE '2026-01-01', TIMESTAMP '2026-01-02 00:00:00')
                """
            )
        cls.build = dbt("build", environment=cls.environment)

    def test_build_and_all_quality_tests_pass(self):
        self.assertEqual(self.build.returncode, 0, self.build.stdout[-4000:] + self.build.stderr[-2000:])
        self.assertIn("ERROR=0", self.build.stdout)

    def test_same_identifier_in_two_sources_stays_two_customers(self):
        with duckdb.connect(str(self.database)) as connection:
            rows = connection.execute(
                """
                SELECT source, customer_id, gold_customer_id
                FROM silver.gold_customer_key
                WHERE gold_customer_id IN
                    ('telco-r1:telco:telco:C1', 'kkbox-r1:kkbox:kkbox:C1')
                ORDER BY source
                """
            ).fetchall()
        self.assertEqual(
            rows,
            [
                ("kkbox", "kkbox:kkbox:C1", "kkbox-r1:kkbox:kkbox:C1"),
                ("telco", "telco:telco:C1", "telco-r1:telco:telco:C1"),
            ],
        )

    def test_customer_without_assignment_is_not_published(self):
        with duckdb.connect(str(self.database)) as connection:
            sources = {
                row[0]
                for row in connection.execute(
                    "SELECT DISTINCT source FROM silver.gold_customer_key"
                ).fetchall()
            }
        # AmEx et banque n'ont pas d'affectation dans la fixture : absents du Gold.
        self.assertEqual(sources, {"telco", "kkbox"})

    def test_missing_value_is_not_replaced_by_zero(self):
        with duckdb.connect(str(self.database)) as connection:
            non_null = connection.execute(
                "SELECT count(*) FROM silver.gold_indicator_value WHERE value IS NOT NULL"
            ).fetchone()[0]
            total = connection.execute(
                "SELECT count(*) FROM silver.gold_indicator_value"
            ).fetchone()[0]
        self.assertGreater(total, 0)
        self.assertEqual(non_null, 0)

    def test_a_breaking_quality_rule_stops_the_build(self):
        # Une affectation qui pointe vers un client inexistant fait échouer le
        # contrôle de relation clé vers Silver : le Gold ne peut pas publier une
        # clé qui ne correspond à aucun client d'une source.
        with duckdb.connect(str(self.database)) as connection:
            connection.execute(
                "INSERT INTO publish.customer_assignment VALUES "
                "('telco:telco-r1:telco:telco:INCONNU', 'g9', DATE '2026-01-01', NULL)"
            )
        try:
            result = dbt("build", "--select", "check_assignment_orphans",
                         environment=self.environment)
            self.assertNotEqual(result.returncode, 0)
        finally:
            with duckdb.connect(str(self.database)) as connection:
                connection.execute(
                    "DELETE FROM publish.customer_assignment "
                    "WHERE gold_customer_id = 'telco:telco-r1:telco:telco:INCONNU'"
                )


if __name__ == "__main__":
    unittest.main()
