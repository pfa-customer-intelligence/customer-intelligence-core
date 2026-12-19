"""Tests de la segmentation comportementale TTRS : fenêtre, bornes, motifs, traçabilité."""

from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import duckdb

from .bank import aggregate_report, segment_bank
from .registry import BEHAVIOR_RULE, DEFAULT_THRESHOLD


def write_tables(directory, customers, transactions, with_ids=True, with_first_seen=False):
    """Écrit les deux Parquet TTRS minimaux pour les tests."""
    customers_path = Path(directory) / "customers.parquet"
    transactions_path = Path(directory) / "transactions.parquet"
    with duckdb.connect() as db:
        rows = []
        for row in customers:
            if with_first_seen:
                rows.append(f"('bank', 'bank:ttrs:{row[0]}', DATE '{row[1]}')")
            else:
                rows.append(f"('bank', 'bank:ttrs:{row[0]}')")
        if with_first_seen:
            db.sql(f"SELECT * FROM (VALUES {', '.join(rows)}) AS t(source, customer_id, first_seen_date)"
                   ).write_parquet(str(customers_path))
        else:
            db.sql(f"SELECT * FROM (VALUES {', '.join(rows)}) AS t(source, customer_id)"
                   ).write_parquet(str(customers_path))
        tx = []
        for index, row in enumerate(transactions):
            customer, day = row[0], row[1]
            category = row[2] if len(row) > 2 else 1
            columns = ["source", "customer_id", "transaction_date", "merchant_category_code"]
            values = [f"'bank'", f"'bank:ttrs:{customer}'", f"DATE '{day}'", str(category)]
            if with_ids:
                columns += ["transaction_id", "source_row_number"]
                values += [f"'tx-{index}'", str(index + 1)]
            tx.append("(" + ", ".join(values) + ")")
        select = ", ".join(["source", "customer_id", "transaction_date", "merchant_category_code"]
                           + (["transaction_id", "source_row_number"] if with_ids else []))
        db.sql(f"SELECT * FROM (VALUES {', '.join(tx)}) AS t({select})").write_parquet(
            str(transactions_path))
    return customers_path, transactions_path


def windows_only(assignments):
    return [{key: row[key] for key in ("customer_key", "segment", "segment_reason", "eligible",
                                       "operations_30d", "active_days_30d", "categories_30d",
                                       "recency_days")}
            for row in assignments.to_pylist()]


class BankSegmentationTest(unittest.TestCase):
    def test_window_excludes_cutoff_day_and_preserves_missing_history(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            # a : 2 opérations dans la fenêtre [2020-01-31, 2020-02-29] ; b : historique ancien ;
            # c : jamais vue avant as_of (seulement le jour même) ; d : registre avec première
            # observation antérieure, aucune opération ; e : première observation postérieure.
            customers, transactions = write_tables(directory, [
                ("a", "2019-01-01"), ("b", "2019-01-01"), ("c", "2020-03-01"),
                ("d", "2019-06-01"), ("e", "2020-03-15"),
            ], [
                ("a", "2020-01-31", 1), ("a", "2020-02-29", 2),
                ("b", "2020-01-01", 1), ("c", "2020-03-01", 1),
            ], with_first_seen=True)
            rows = segment_bank(db, transactions, customers, date(2020, 3, 1)).to_pylist()
            by_key = {row["customer_key"]: row for row in rows}
            self.assertEqual(by_key["bank:ttrs:a"]["segment"], "occasional")
            self.assertEqual(by_key["bank:ttrs:a"]["operations_30d"], 2)
            self.assertEqual(by_key["bank:ttrs:a"]["active_days_30d"], 2)
            self.assertEqual(by_key["bank:ttrs:a"]["categories_30d"], 2)
            self.assertEqual(by_key["bank:ttrs:a"]["recency_days"], 1)  # 2020-03-01 - 2020-02-29
            self.assertEqual(by_key["bank:ttrs:b"]["segment"], "no_recent_activity")
            self.assertEqual(by_key["bank:ttrs:b"]["operations_30d"], 0)
            self.assertEqual(by_key["bank:ttrs:b"]["segment_reason"], "no_operation_in_window")
            self.assertFalse(by_key["bank:ttrs:c"]["eligible"])
            self.assertEqual(by_key["bank:ttrs:c"]["segment_reason"], "observed_after_as_of")
            self.assertIsNone(by_key["bank:ttrs:c"]["segment"])
            self.assertTrue(by_key["bank:ttrs:d"]["eligible"])
            self.assertEqual(by_key["bank:ttrs:d"]["segment"], "no_history")
            self.assertEqual(by_key["bank:ttrs:d"]["segment_reason"], "no_history_before_as_of")
            self.assertIsNone(by_key["bank:ttrs:d"]["operations_30d"])
            self.assertIsNone(by_key["bank:ttrs:d"]["active_days_30d"])
            self.assertIsNone(by_key["bank:ttrs:d"]["categories_30d"])
            self.assertIsNone(by_key["bank:ttrs:d"]["recency_days"])
            self.assertFalse(by_key["bank:ttrs:e"]["eligible"])
            self.assertEqual(by_key["bank:ttrs:e"]["segment_reason"], "observed_after_as_of")

    def test_exact_bound_of_frequent_threshold(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            # 4 opérations dans la fenêtre -> occasional ; 5 -> frequent (borne incluse).
            customers, transactions = write_tables(directory, [
                ("four", "2020-01-01"), ("five", "2020-01-01"),
            ], [
                ("four", "2020-02-01", 1), ("four", "2020-02-05", 2),
                ("four", "2020-02-10", 3), ("four", "2020-02-20", 4),
                ("five", "2020-02-01", 1), ("five", "2020-02-05", 2),
                ("five", "2020-02-10", 3), ("five", "2020-02-20", 4), ("five", "2020-02-29", 5),
            ])
            rows = segment_bank(db, transactions, customers, date(2020, 3, 1),
                                require_window_coverage=False).to_pylist()
            by_key = {row["customer_key"]: row for row in rows}
            self.assertEqual(by_key["bank:ttrs:four"]["operations_30d"], 4)
            self.assertEqual(by_key["bank:ttrs:four"]["segment"], "occasional")
            self.assertEqual(by_key["bank:ttrs:four"]["segment_reason"], "operations_below_threshold")
            self.assertEqual(by_key["bank:ttrs:five"]["operations_30d"], 5)
            self.assertEqual(by_key["bank:ttrs:five"]["segment"], "frequent")
            self.assertEqual(by_key["bank:ttrs:five"]["segment_reason"], "operations_at_least_threshold")

    def test_operation_before_window_is_not_counted(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            customers, transactions = write_tables(directory, [("a", "2020-01-01")], [
                ("a", "2020-01-29", 1), ("a", "2020-02-01", 1), ("a", "2020-02-02", 2),
                ("a", "2020-02-03", 3), ("a", "2020-02-04", 4),
            ])
            row = segment_bank(db, transactions, customers, date(2020, 3, 1),
                               require_window_coverage=False).to_pylist()[0]
            # 2020-03-01 - 30 jours = 2020-01-31 (inclus) : 2020-01-29 est exclu.
            self.assertEqual(row["operations_30d"], 4)
            self.assertEqual(row["segment"], "occasional")

    def test_cutoff_day_and_future_operations_are_ignored(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            customers, transactions = write_tables(directory, [("a", "2020-01-01")], [
                ("a", "2020-02-01", 1), ("a", "2020-03-01", 2), ("a", "2020-03-05", 3),
            ])
            row = segment_bank(db, transactions, customers, date(2020, 3, 1),
                               require_window_coverage=False).to_pylist()[0]
            self.assertEqual(row["operations_30d"], 1)
            self.assertEqual(row["recency_days"], 29)  # 2020-03-01 - 2020-02-01
            self.assertEqual(row["segment"], "occasional")

    def test_unknown_source_keys_and_duplicates_are_rejected(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            customers, transactions = write_tables(directory, [("a", "2020-01-01")],
                                                   [("a", "2020-02-01", 1)])
            with duckdb.connect() as other:
                other.sql(f"""
                    SELECT 'kkbox' AS source, 'kkbox:1' AS customer_id,
                           DATE '2020-02-01' AS transaction_date, 1 AS merchant_category_code,
                           'x' AS transaction_id, 1 AS source_row_number
                """).write_parquet(str(Path(directory) / "bad.parquet"))
                with self.assertRaisesRegex(ValueError, "clé TTRS"):
                    segment_bank(other, Path(directory) / "bad.parquet", customers, date(2020, 3, 1),
                                 require_window_coverage=False)
            with duckdb.connect() as other:
                other.sql("""
                    SELECT 'bank' AS source, 'bank:ttrs:a' AS customer_id,
                           DATE '2020-02-01' AS transaction_date, 1 AS merchant_category_code,
                           'same' AS transaction_id, 1 AS source_row_number
                    UNION ALL
                    SELECT 'bank', 'bank:ttrs:a', DATE '2020-02-02', 1, 'same', 2
                """).write_parquet(str(Path(directory) / "dup.parquet"))
                with self.assertRaisesRegex(ValueError, "transaction_id"):
                    segment_bank(other, Path(directory) / "dup.parquet", customers, date(2020, 3, 1),
                                 require_window_coverage=False)

    def test_uncovered_window_is_rejected(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            customers, transactions = write_tables(directory, [("a", "2020-01-01")],
                                                   [("a", "2020-01-31", 1)])
            with self.assertRaisesRegex(ValueError, "fenêtre"):
                segment_bank(db, transactions, customers, date(2020, 3, 1))
            # Sans contrôle de couverture, l'extraction reste possible pour les tests ciblés.
            rows = segment_bank(db, transactions, customers, date(2020, 3, 1),
                                require_window_coverage=False).to_pylist()
            self.assertEqual(len(rows), 1)

    def test_assignments_are_traceable_and_reproducible(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            customers, transactions = write_tables(directory, [("a", "2019-01-01"), ("b", "2019-01-01")], [
                ("a", "2020-02-01", 1), ("b", "2020-01-01", 2),
            ])
            first = segment_bank(db, transactions, customers, date(2020, 3, 1),
                                 batch_id="lot-1", origin="silver/ttrs-test",
                                 require_window_coverage=False)
            second = segment_bank(db, transactions, customers, date(2020, 3, 1),
                                  batch_id="lot-1", origin="silver/ttrs-test",
                                  require_window_coverage=False)
            self.assertEqual(first.to_pylist(), second.to_pylist())
            rows = first.to_pylist()
            expected_keys = {"source", "customer_key", "data_origin", "batch_id", "origin", "as_of",
                             "rule_version", "frequent_count", "rule_fingerprint", "first_seen_date",
                             "last_transaction_date", "recency_days", "operations_30d",
                             "active_days_30d", "categories_30d", "history_days", "eligible",
                             "segment", "segment_reason", "segment_reason_rule"}
            self.assertEqual(set(rows[0]), expected_keys)
            for row in rows:
                self.assertEqual(row["source"], "bank")
                self.assertEqual(row["data_origin"], "observed")
                self.assertEqual(row["batch_id"], "lot-1")
                self.assertEqual(row["origin"], "silver/ttrs-test")
                self.assertEqual(row["as_of"], date(2020, 3, 1))
                self.assertEqual(row["rule_version"], BEHAVIOR_RULE.rule_version)
                self.assertEqual(row["frequent_count"], DEFAULT_THRESHOLD)
                self.assertEqual(row["segment_reason_rule"], "operations_30d >= frequent_count")
                self.assertTrue(row["segment_reason"])
                self.assertNotIn(row["customer_key"], {"", None})
                self.assertTrue(row["customer_key"].startswith("bank:ttrs:"))
                self.assertEqual(len(row["rule_fingerprint"]), 64)

    def test_threshold_change_updates_segment_and_fingerprint(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            customers, transactions = write_tables(directory, [("a", "2020-01-01")], [
                ("a", "2020-02-01", 1), ("a", "2020-02-02", 2), ("a", "2020-02-03", 3),
            ])
            at_five = segment_bank(db, transactions, customers, date(2020, 3, 1),
                                   require_window_coverage=False).to_pylist()[0]
            at_three = segment_bank(db, transactions, customers, date(2020, 3, 1),
                                    rule=BEHAVIOR_RULE.with_threshold(3),
                                    require_window_coverage=False).to_pylist()[0]
            self.assertEqual(at_five["segment"], "occasional")
            self.assertEqual(at_three["segment"], "frequent")
            self.assertEqual(at_three["frequent_count"], 3)
            self.assertNotEqual(at_five["rule_fingerprint"], at_three["rule_fingerprint"])

    def test_aggregate_report_has_counts_shares_profiles_coverage(self):
        with TemporaryDirectory() as directory, duckdb.connect() as db:
            customers, transactions = write_tables(directory, [
                ("a", "2019-01-01"), ("b", "2019-01-01"), ("c", "2019-01-01"),
            ], [
                ("a", "2020-02-01", 1), ("a", "2020-02-02", 2), ("a", "2020-02-03", 3),
                ("a", "2020-02-04", 4), ("a", "2020-02-05", 5),
                ("b", "2020-02-01", 1), ("c", "2020-01-01", 1),
            ], with_first_seen=True)
            result = segment_bank(db, transactions, customers, date(2020, 3, 1),
                                  require_window_coverage=False)
            report = aggregate_report(result)
            self.assertEqual(report["population_total"], 3)
            self.assertEqual(report["population_eligible"], 3)
            self.assertEqual(report["coverage"], 1.0)
            self.assertEqual(report["segments"]["frequent"]["clients"], 1)
            self.assertEqual(report["segments"]["occasional"]["clients"], 1)
            self.assertEqual(report["segments"]["no_recent_activity"]["clients"], 1)
            self.assertEqual(report["segments"]["no_history"]["clients"], 0)
            self.assertAlmostEqual(report["segments"]["frequent"]["share_of_eligible"], 1 / 3)
            self.assertEqual(report["segments"]["frequent"]["median_operations_30d"], 5.0)
            self.assertEqual(report["segments"]["no_recent_activity"]["median_recency_days"], 60.0)
            self.assertEqual(report["reasons"]["operations_at_least_threshold"], 1)
            self.assertEqual(report["rule"]["rule_version"], BEHAVIOR_RULE.rule_version)


if __name__ == "__main__":
    unittest.main()
