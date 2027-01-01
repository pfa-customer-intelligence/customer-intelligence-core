"""Cohortes KKBox : la lecture restreinte donne les mêmes labels que tout l'historique, mois par mois."""

import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from .cohorts import build, scoring_requests, usage_labels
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

    def test_usage_labels_follow_the_rule_from_the_scoring_date(self):
        as_of, day = pd.Timestamp("2016-10-01"), pd.Timedelta(days=1)
        report = usage_labels(self.root / "tx.parquet", as_of, self.root / "usage")
        got = pd.read_parquet(self.root / "usage" / "labels.parquet").set_index("customer_key")
        paid = self.transactions[self.transactions["is_cancel"] == 0]
        expected = {}
        for msno, rows in paid.groupby("msno"):
            expires = rows.loc[rows["transaction_date"] < as_of, "membership_expire_date"].max()
            if as_of <= expires <= as_of + 30 * day:
                later = rows[(rows["transaction_date"] >= as_of) & (rows["transaction_date"] <= expires + 30 * day)]
                expected[f"kkbox:{msno}"] = int(not (later["membership_expire_date"] > expires).any())
        self.assertEqual(got["is_churn"].to_dict(), expected)
        self.assertEqual(set(expected.values()), {0, 1})
        self.assertEqual(report["churn_count"], sum(expected.values()))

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

    def test_scoring_requests_keep_current_subscribers_only(self):
        rows = [("actif", "2017-03-10", "2017-04-09", 0), ("long", "2017-03-10", "2017-12-31", 0),
                ("fini", "2017-02-01", "2017-03-31", 0), ("annule", "2017-03-10", "2017-04-09", 1),
                ("futur", "2017-04-01", "2017-05-01", 0), ("jour", "2017-03-02", "2017-04-01", 0)]
        frame = pd.DataFrame(rows, columns=["msno", "transaction_date", "membership_expire_date", "is_cancel"])
        for name in ("transaction_date", "membership_expire_date"):
            frame[name] = pd.to_datetime(frame[name])
        frame.to_parquet(self.root / "current.parquet", index=False)
        report = scoring_requests(self.root / "current.parquet", pd.Timestamp("2017-04-01"), self.root / "score")
        context = pd.read_parquet(self.root / "score" / "context.parquet")
        self.assertEqual(context["customer_key"].tolist(), ["kkbox:actif", "kkbox:jour", "kkbox:long"])
        self.assertEqual((report["subscribers"], report["expiring_within_30_days"]), (3, 2))
        self.assertTrue(context["prediction_at"].eq(pd.Timestamp("2017-04-01", tz="UTC")).all())
        self.assertEqual(context["expires_at"].iloc[0], pd.Timestamp("2017-04-09", tz="UTC"))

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
