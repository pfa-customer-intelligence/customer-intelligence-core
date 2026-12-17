from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import duckdb

from .bank import segment_bank


class BankSegmentationTest(unittest.TestCase):
    def test_window_excludes_cutoff_day_and_preserves_missing_history(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            customers = Path(directory) / "customers.parquet"
            transactions = Path(directory) / "transactions.parquet"
            db.sql("""
                SELECT 'bank' AS source, 'bank:ttrs:' || id AS customer_id
                FROM (VALUES ('a'), ('b'), ('c')) AS members(id)
            """).write_parquet(str(customers))
            db.sql("""
                SELECT 'bank' AS source, 'bank:ttrs:' || id AS customer_id,
                       transaction_date, 1 AS merchant_category_code
                FROM (VALUES ('a', DATE '2020-01-31'), ('a', DATE '2020-02-29'),
                             ('b', DATE '2020-01-01'), ('c', DATE '2020-03-01'))
                AS tx(id, transaction_date)
            """).write_parquet(str(transactions))
            rows = segment_bank(db, transactions, customers, date(2020, 3, 1)).to_pylist()
            self.assertEqual([r["segment"] for r in rows],
                             ["occasional", "no_recent_activity", "no_history"])
            self.assertEqual(rows[0]["operations_30d"], 2)
            self.assertEqual(rows[1]["operations_30d"], 0)
            self.assertIsNone(rows[2]["operations_30d"])
