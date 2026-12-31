"""Cohortes KKBox : la lecture restreinte donne les mêmes labels que tout l'historique, mois par mois."""

import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from .cohorts import build
from .labels import prepare_labels

COVERAGE = pd.Timestamp("2017-03-31")


def random_transactions(seed=0, members=300):
    """Historiques irréguliers : renouvellements anticipés, tardifs, annulations, forfaits longs."""
    rng = np.random.default_rng(seed)
    rows = []
    for number in range(members):
        date = pd.Timestamp("2016-01-01") + pd.Timedelta(days=int(rng.integers(0, 200)))
        for _ in range(int(rng.integers(1, 14))):
            expire = date + pd.Timedelta(days=int(rng.choice([7, 30, 30, 90, 400])))
            rows.append((f"m{number}", date, expire, int(rng.random() < 0.1)))
            date = expire + pd.Timedelta(days=int(rng.integers(-15, 45)))
            if date > COVERAGE:
                break
    return pd.DataFrame(rows, columns=["msno", "transaction_date", "membership_expire_date", "is_cancel"])


class CohortsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.transactions = random_transactions()
        self.transactions.to_parquet(self.root / "tx.parquet", index=False)

    def test_same_labels_as_full_history(self):
        months = ("2016-07", "2016-12", "2017-02")
        report = build(self.root / "tx.parquet", months, COVERAGE, self.root / "out")
        expected = []
        for month in months:
            labels, _ = prepare_labels(self.transactions, target_months=(month,), coverage_through=COVERAGE)
            expected.append(labels[labels["label_known_at"].notna()])
        got = pd.read_parquet(self.root / "out" / "labels.parquet")
        order = ["customer_key", "prediction_at"]
        times = {name: "datetime64[ns, UTC]" for name in ("prediction_at", "expires_at", "label_known_at")}
        tidy = lambda frame: frame.astype(times).sort_values(order).reset_index(drop=True)
        pd.testing.assert_frame_equal(tidy(got), tidy(pd.concat(expected)))
        self.assertGreater(len(got), 50)
        self.assertEqual(sum(row["label_known"] for row in report["months"].values()), len(got))

    def test_one_call_per_month_keeps_renewing_members(self):
        """Sur plusieurs mois en un seul appel, les premiers mois ne gardent que la dernière expiration."""
        months = ("2016-07", "2016-08", "2016-09")
        build(self.root / "tx.parquet", months, COVERAGE, self.root / "out")
        separate = pd.read_parquet(self.root / "out" / "labels.parquet")
        together, _ = prepare_labels(self.transactions, target_months=months, coverage_through=COVERAGE)
        july = lambda frame: frame.loc[frame["expires_at"].dt.strftime("%Y-%m").eq("2016-07"), "is_churn"].astype("float64")
        self.assertGreater(len(july(separate)), len(july(together)))
        self.assertLess(july(separate).mean(), july(together).mean())

    def test_control_counts_agreement(self):
        labels, _ = prepare_labels(self.transactions, target_months=("2017-02",), coverage_through=COVERAGE)
        known = labels[labels["label_known_at"].notna()]
        target = pd.DataFrame({"msno": known["customer_key"].str.removeprefix("kkbox:"), "is_churn": known["is_churn"].astype(int)})
        target.loc[target.index[0], "is_churn"] = 1 - target.loc[target.index[0], "is_churn"]
        target.to_parquet(self.root / "train.parquet", index=False)
        report = build(self.root / "tx.parquet", ("2016-07",), COVERAGE, self.root / "out",
                       [("2017-02", self.root / "train.parquet")])["controls"]["2017-02"]
        self.assertEqual(report["compared_with_train"], len(known))
        self.assertAlmostEqual(report["agreement_with_train"], 1 - 1 / len(known))


if __name__ == "__main__":
    unittest.main()
