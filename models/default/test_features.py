from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import duckdb

from .features import collect_features, coverage, feature_columns


class AmexFeaturesTest(unittest.TestCase):
    def test_cutoff_keeps_latest_null_and_excludes_future_only_clients(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            path = Path(directory) / "statements.parquet"
            db.sql("""
                SELECT * FROM (VALUES
                    ('amex', 'a', DATE '2018-02-01', 2.5, 1, 4),
                    ('amex', 'a', DATE '2018-03-01', NULL, 3, 5),
                    ('amex', 'a', DATE '2018-04-01', 99, 99, 99),
                    ('amex', 'b', DATE '2018-04-01', 1, 1, 1)
                ) AS t(source, customer_ID, S_2, P_2, B_1, D_39)
            """).write_parquet(str(path))
            rows = collect_features(db, path, date(2018, 3, 1)).to_pylist()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["customer_key"], "amex:a")
            self.assertEqual(rows[0]["statement_count"], 2)
            self.assertEqual(str(rows[0]["statement_date"]), "2018-03-01")
            self.assertIsNone(rows[0]["p_2_last"])
            self.assertEqual(rows[0]["b_1_last"], 3)

    def test_duplicate_client_date_before_cutoff_is_rejected(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            path = Path(directory) / "statements.parquet"
            db.sql("""
                SELECT * FROM (VALUES
                    ('amex', 'a', DATE '2018-02-01', 1, 1, 1),
                    ('amex', 'a', DATE '2018-02-01', 2, 2, 2),
                    ('amex', 'a', DATE '2018-04-01', 3, 3, 3)
                ) AS t(source, customer_ID, S_2, P_2, B_1, D_39)
            """).write_parquet(str(path))
            with self.assertRaisesRegex(ValueError, "même clé client et la même date"):
                collect_features(db, path, date(2018, 3, 1))

    def test_duplicate_after_cutoff_does_not_block(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            path = Path(directory) / "statements.parquet"
            db.sql("""
                SELECT * FROM (VALUES
                    ('amex', 'a', DATE '2018-02-01', 1, 1, 1),
                    ('amex', 'a', DATE '2018-04-01', 2, 2, 2),
                    ('amex', 'a', DATE '2018-04-01', 3, 3, 3)
                ) AS t(source, customer_ID, S_2, P_2, B_1, D_39)
            """).write_parquet(str(path))
            rows = collect_features(db, path, date(2018, 3, 31)).to_pylist()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["p_2_last"], 1)

    def test_invalid_source_or_missing_key_is_rejected(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            path = Path(directory) / "statements.parquet"
            db.sql("""
                SELECT * FROM (VALUES
                    ('telco', 'a', DATE '2018-02-01', 1, 1, 1)
                ) AS t(source, customer_ID, S_2, P_2, B_1, D_39)
            """).write_parquet(str(path))
            with self.assertRaisesRegex(ValueError, "source"):
                collect_features(db, path, date(2018, 3, 31))

    def test_text_columns_are_not_model_features(self):
        columns = [("source", "VARCHAR"), ("is_synthetic", "BOOLEAN"), ("customer_ID", "VARCHAR"),
                   ("S_2", "DATE"), ("B_1", "FLOAT"), ("D_39", "DOUBLE"), ("P_2", "FLOAT"),
                   ("D_63", "VARCHAR")]
        self.assertEqual(feature_columns(columns), ["P_2", "B_1", "D_39"])
        self.assertEqual(feature_columns(["source", "customer_ID", "S_2", "P_2", "B_1", "D_39"]),
                         ["P_2", "B_1", "D_39"])

    def test_coverage_counts_future_only_and_future_statements(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            path = Path(directory) / "statements.parquet"
            db.sql("""
                SELECT * FROM (VALUES
                    ('amex', 'a', DATE '2018-02-01', 1, 1, 1),
                    ('amex', 'a', DATE '2018-04-01', 2, 2, 2),
                    ('amex', 'b', DATE '2018-04-01', 3, 3, 3)
                ) AS t(source, customer_ID, S_2, P_2, B_1, D_39)
            """).write_parquet(str(path))
            report = coverage(db, path, date(2018, 3, 31))
            self.assertEqual(report["customers_total"], 2)
            self.assertEqual(report["customers_known"], 1)
            self.assertEqual(report["customers_future_only"], 1)
            self.assertEqual(report["statements_future"], 2)
            self.assertEqual(report["first_statement_date"], "2018-02-01")
            self.assertEqual(report["last_statement_date"], "2018-04-01")


if __name__ == "__main__":
    unittest.main()
