"""Regression tests for the TTRS archive boundary and the published Parquet."""
import csv
import gzip
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import duckdb

import prepare_ttrs as ttrs


class PrepareTtrsTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.input = self.root / "ttrs.csv.gz"
        self.rows = [
            (1, 1, 2, 4, 6, 3, "2019-01-05", 12),
            (2, 2, 1, 5, 0, 4, "2019-01-01", 0),
            (1, 1, 2, 4, 6, 3, "2019-01-05", 12),
        ]
        self.write_archive()

    def write_archive(self, header=ttrs.HEADER):
        with gzip.open(self.input, "wt", encoding="utf-8", newline="") as handle:
            csv.writer(handle).writerows([header, *self.rows])

    def run_fixture(self, destination):
        with patch.object(ttrs, "INPUT_SHA256", ttrs.file_sha256(self.input)), patch.object(
            ttrs, "EXPECTED_COVERAGE", (3, 2, "2019-01-01", "2019-01-05")
        ):
            ttrs.run(self.input, destination, threads=1, memory="256MB")

    def test_publishes_reproducible_tables_with_stable_record_numbers(self):
        first, second = self.root / "first", self.root / "second"
        self.run_fixture(first)
        self.run_fixture(second)
        for name in (ttrs.TRANSACTIONS, ttrs.CUSTOMERS, "quality.json"):
            self.assertEqual(ttrs.file_sha256(first / name), ttrs.file_sha256(second / name))

        report = json.loads((first / "quality.json").read_text(encoding="utf-8"))
        self.assertEqual(report["profile"]["identical_value_rows_after_first"], 1)
        self.assertEqual(report["profile"]["zero_amounts"], 1)
        self.assertEqual(report["validation"]["transactions_with_value_mismatch"], 0)
        self.assertEqual(report["license_url"], ttrs.LICENSE_URL)
        with duckdb.connect() as db:
            rows = db.execute(
                """
                SELECT source_row_number, customer_id, currency
                FROM read_parquet(?, file_row_number = true)
                ORDER BY file_row_number
                """,
                [str(first / ttrs.TRANSACTIONS)],
            ).fetchall()
        self.assertEqual(
            rows, [(2, "bank:ttrs:2", None), (1, "bank:ttrs:1", None), (3, "bank:ttrs:1", None)]
        )

    def test_rejects_unknown_archive_without_publishing(self):
        destination = self.root / "rejected"
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            ttrs.run(self.input, destination, threads=1, memory="256MB")
        self.assertFalse(destination.exists())

    def test_rejects_wrong_header_and_fractional_identifier(self):
        destination = self.root / "rejected"
        self.write_archive(("another_key", *ttrs.HEADER[1:]))
        with self.assertRaisesRegex(ValueError, "inattendu"):
            self.run_fixture(destination)
        self.assertFalse(destination.exists())

        self.rows[0] = ("1.2", *self.rows[0][1:])
        self.write_archive()
        with self.assertRaisesRegex(ValueError, "'invalid_rows': 1"):
            self.run_fixture(destination)
        self.assertFalse(destination.exists())

    def test_rejects_exported_values_that_differ_from_source(self):
        with duckdb.connect() as db, patch.object(
            ttrs, "EXPECTED_COVERAGE", (3, 2, "2019-01-01", "2019-01-05")
        ):
            ttrs.load_source(db, self.input)
            profile = ttrs.profile_source(db)
            ttrs.export_tables(db, self.root)
            transactions = self.root / ttrs.TRANSACTIONS
            changed = self.root / "changed.parquet"
            target = changed.as_posix().replace("'", "''")
            db.execute(
                f"""
                COPY (SELECT * REPLACE (amount_raw + 1 AS amount_raw) FROM read_parquet(?))
                TO '{target}' (FORMAT PARQUET)
                """,
                [str(transactions)],
            )
            changed.replace(transactions)
            with self.assertRaisesRegex(ValueError, "3 opérations exportées"):
                ttrs.verify_tables(db, self.root, profile)


if __name__ == "__main__":
    unittest.main()
