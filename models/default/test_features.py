from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import duckdb

from .features import collect_features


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
            self.assertIsNone(rows[0]["p_2_last"])
            self.assertEqual(rows[0]["b_1_last"], 3)
