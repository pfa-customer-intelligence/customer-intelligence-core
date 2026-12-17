"""Tests du jeu de défaut AmEx : jointure AmEx stricte, label du dernier relevé, partitions."""

from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import duckdb
import pandas as pd

from .dataset import build_dataset, feature_names, split_by_customer, verify_labels
from .fixture import make_fixture

COLUMNS = ("source", "customer_ID", "S_2", "P_2", "B_1", "D_39")


def write_statements(path, rows):
    duckdb.sql("""
        SELECT * FROM (VALUES %s) AS t(source, customer_ID, S_2, P_2, B_1, D_39)
    """ % ", ".join(f"('{row[0]}', '{row[1]}', DATE '{row[2]}', {row[3]}, {row[4]}, {row[5]})"
                    for row in rows)).write_parquet(str(path))


def write_labels(path, rows):
    pd.DataFrame(rows, columns=["source", "customer_ID", "target"]).to_parquet(path, index=False)


class DatasetTest(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.statements = self.root / "statements.parquet"
        self.labels = self.root / "labels.parquet"

    def test_label_is_attached_to_the_true_last_statement_of_the_cohort(self):
        write_statements(self.statements, [
            ("amex", "a", "2018-01-01", 1, 1, 1),
            ("amex", "a", "2018-02-01", 2, 2, 2),
            ("amex", "a", "2018-03-15", 3, 3, 3),
            ("amex", "b", "2018-01-01", 1, 1, 1),
            ("amex", "b", "2018-02-15", 2, 2, 2),
        ])
        write_labels(self.labels, [("amex", "a", 1), ("amex", "b", 0)])
        # À la date de référence, le label ne se glisse pas sur un relevé intermédiaire.
        frame, report = build_dataset(self.statements, self.labels, date(2018, 2, 28))
        self.assertEqual(len(frame), 2)
        self.assertTrue(frame.loc[frame["customer_key"] == "amex:a", "target"].isna().all())
        self.assertEqual(frame.loc[frame["customer_key"] == "amex:b", "target"].iloc[0], 0.0)
        self.assertEqual(report["labels_not_at_as_of"], 1)
        self.assertEqual(report["labels_attached"], 1)
        # À la date du dernier relevé de la cohorte, chaque label retrouve son relevé.
        frame, report = build_dataset(self.statements, self.labels, date(2018, 3, 31))
        labels = dict(zip(frame["customer_key"], frame["target"]))
        self.assertEqual(labels, {"amex:a": 1.0, "amex:b": 0.0})
        self.assertEqual(report["labels_not_at_as_of"], 0)
        self.assertAlmostEqual(report["prevalence"], 0.5)

    def test_future_only_client_has_no_row_at_as_of(self):
        write_statements(self.statements, [
            ("amex", "a", "2018-01-01", 1, 1, 1),
            ("amex", "b", "2018-04-01", 1, 1, 1),
        ])
        write_labels(self.labels, [("amex", "a", 0), ("amex", "b", 1)])
        frame, report = build_dataset(self.statements, self.labels, date(2018, 3, 31))
        self.assertEqual(list(frame["customer_key"]), ["amex:a"])
        self.assertEqual(report["customers_future_statement_only"], 1)
        self.assertEqual(report["labels_not_at_as_of"], 0)
        self.assertEqual(report["labels_outside_cohort_at_as_of"], 1)
        self.assertEqual(report["labels_attached"], 1)
        # À une date antérieure au relevé de 'b', 'a' garde son label (son dernier relevé
        # est déjà connu) et 'b' reste hors cohorte.
        early_frame, early = build_dataset(self.statements, self.labels, date(2018, 2, 28))
        self.assertEqual(list(early_frame["customer_key"]), ["amex:a"])
        self.assertEqual(early_frame["target"].iloc[0], 0.0)
        self.assertEqual(early["labels_attached"], 1)
        self.assertEqual(early["labels_outside_cohort_at_as_of"], 1)
        self.assertAlmostEqual(early["prevalence"], 0.0)

    def test_non_amex_rows_are_rejected_on_both_tables(self):
        write_statements(self.statements, [("telco", "a", "2018-03-01", 1, 1, 1)])
        write_labels(self.labels, [("amex", "a", 1)])
        with self.assertRaisesRegex(ValueError, "source"):
            build_dataset(self.statements, self.labels, date(2018, 3, 31))
        write_statements(self.statements, [("amex", "a", "2018-03-01", 1, 1, 1)])
        write_labels(self.labels, [("kkbox", "a", 1)])
        with self.assertRaisesRegex(ValueError, "source"):
            build_dataset(self.statements, self.labels, date(2018, 3, 31))

    def test_duplicate_label_and_missing_label_are_rejected_or_noted(self):
        write_statements(self.statements, [("amex", "a", "2018-03-01", 1, 1, 1),
                                           ("amex", "b", "2018-03-01", 1, 1, 1)])
        write_labels(self.labels, [("amex", "a", 1), ("amex", "a", 0)])
        with self.assertRaisesRegex(ValueError, "dupliqué"):
            build_dataset(self.statements, self.labels, date(2018, 3, 31))
        write_labels(self.labels, [("amex", "a", 1)])
        frame, report = build_dataset(self.statements, self.labels, date(2018, 3, 31))
        self.assertEqual(report["no_label"], 1)
        self.assertEqual(report["labels_attached"], 1)
        self.assertTrue(frame.loc[frame["customer_key"] == "amex:b", "target"].isna().all())

    def test_label_without_statement_and_bad_target_are_rejected(self):
        write_statements(self.statements, [("amex", "a", "2018-03-01", 1, 1, 1)])
        write_labels(self.labels, [("amex", "zz", 1)])
        with self.assertRaisesRegex(ValueError, "sans relevé"):
            verify_labels(pd.read_parquet(self.statements), pd.read_parquet(self.labels))
        write_labels(self.labels, [("amex", "a", 2)])
        with self.assertRaisesRegex(ValueError, "target"):
            verify_labels(pd.read_parquet(self.statements), pd.read_parquet(self.labels))

    def test_duplicate_statement_key_is_rejected(self):
        write_statements(self.statements, [("amex", "a", "2018-03-01", 1, 1, 1),
                                           ("amex", "a", "2018-03-01", 2, 2, 2)])
        write_labels(self.labels, [("amex", "a", 1)])
        with self.assertRaisesRegex(ValueError, "même clé client et la même date"):
            build_dataset(self.statements, self.labels, date(2018, 3, 31))

    def test_missing_values_stay_nan_in_last_statement(self):
        write_statements(self.statements, [("amex", "a", "2018-02-01", 1, 1, 1),
                                           ("amex", "a", "2018-03-01", "NULL", 2, "NULL")])
        write_labels(self.labels, [("amex", "a", 0)])
        frame, _ = build_dataset(self.statements, self.labels, date(2018, 3, 31))
        self.assertIsNone(frame.loc[0, "p_2_last"] if not pd.isna(frame.loc[0, "p_2_last"]) else None)
        self.assertTrue(pd.isna(frame.loc[0, "p_2_last"]))
        self.assertTrue(pd.isna(frame.loc[0, "d_39_last"]))
        self.assertEqual(frame.loc[0, "b_1_last"], 2.0)

    def test_split_is_reproducible_stratified_by_client_and_reserves_test(self):
        root = self.root / "fixture"
        make_fixture(root, customers=120, seed=7)
        frame, _ = build_dataset(root / "statements.parquet", root / "labels.parquet", date(2018, 3, 31))
        self.assertEqual(len(frame), 120)
        parts, report = split_by_customer(frame, seed=42)
        again, _ = split_by_customer(frame, seed=42)
        self.assertEqual({name: list(part["customer_key"]) for name, part in parts.items()},
                         {name: list(part["customer_key"]) for name, part in again.items()})
        keys = [set(part["customer_key"]) for part in parts.values()]
        self.assertEqual(len(keys[0] | keys[1] | keys[2]), 120)
        self.assertFalse(keys[0] & keys[1] or keys[0] & keys[2] or keys[1] & keys[2])
        self.assertEqual(sum(len(part) for part in parts.values()), 120)
        for name in ("train", "validation", "test"):
            self.assertIn("prevalence", report["partitions"][name])
            self.assertGreater(len(parts[name]), 10)
        self.assertAlmostEqual(report["partitions"]["train"]["prevalence"],
                               report["partitions"]["test"]["prevalence"], delta=0.05)
        self.assertEqual(report["excluded_without_label"], 0)


if __name__ == "__main__":
    unittest.main()
