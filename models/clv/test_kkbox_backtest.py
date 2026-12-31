"""Tests de la comparaison CLV KKBox / paiements réels ; petits jeux calculés à la main."""

import unittest

import pandas as pd

from .kkbox_backtest import calibration, metrics, realized_revenue, top_overlap

COLUMNS = ["msno", "transaction_date", "membership_expire_date", "payment_plan_days", "actual_amount_paid", "is_cancel"]


def payments(*rows):
    return pd.DataFrame(rows, columns=COLUMNS)


class RealizedRevenueTest(unittest.TestCase):
    AS_OF, END = "2016-03-01", "2017-02-28"

    def value(self, frame, rule="identical_once", rate=0.10):
        return realized_revenue(frame, self.AS_OF, self.END, rule, rate)[0].to_dict()

    def test_bounds_cancellations_and_discount(self):
        frame = payments(("A", "2016-02-29", "2016-03-30", 30, 1000, 0),   # avant la date : jamais compté
                         ("A", "2016-03-01", "2016-03-31", 30, 100, 0),    # jour 0 : non actualisé
                         ("A", "2017-02-24", "2017-03-26", 30, 110, 0),    # jour 360 : 110 / 1,10
                         ("A", "2016-05-01", "2016-06-01", 30, 500, 1),    # annulation
                         ("A", "2017-03-01", "2017-04-01", 30, 700, 0),    # après la fin
                         ("B", "2017-02-28", "2017-03-30", 30, 50, 0))     # dernier jour inclus
        value = self.value(frame)
        self.assertAlmostEqual(value["kkbox:A"], 200.0)
        self.assertAlmostEqual(value["kkbox:B"], 50 * 1.1 ** (-364 / 360))
        self.assertEqual(self.value(frame, rate=0)["kkbox:A"], 210.0)

    def test_repeated_payments(self):
        same = ("A", "2016-03-01", "2016-03-31", 30, 100, 0)
        frame = payments(same, same, ("A", "2016-03-01", "2016-04-30", 30, 149, 0))
        self.assertEqual(self.value(frame)["kkbox:A"], 249.0)
        self.assertEqual(self.value(frame, "all_rows")["kkbox:A"], 349.0)
        self.assertEqual(self.value(frame, "last_of_day")["kkbox:A"], 149.0)
        counts = realized_revenue(frame, self.AS_OF, self.END)[1]
        self.assertEqual((counts["payments"], counts["identical_rows"], counts["same_day_rows"]), (3, 1, 3))
        self.assertEqual(counts["identical_rows_amount"], 100.0)

    def test_long_plan_counts_in_full_and_bad_amount_fails(self):
        self.assertEqual(self.value(payments(("A", "2016-03-01", "2017-03-01", 365, 1200, 0)))["kkbox:A"], 1200.0)
        with self.assertRaises(ValueError):
            self.value(payments(("A", "2016-03-01", "2016-03-31", 30, None, 0)))


class MetricsTest(unittest.TestCase):
    actual = pd.Series([0.0, 10, 20, 30, 40], index=list("abcde"))

    def test_errors_and_ranking(self):
        result = metrics(self.actual + pd.Series([10, 0, 0, 0, -20], index=list("abcde")), self.actual)
        self.assertEqual((result["bias_mean"], result["mae"], result["rmse"]), (-2.0, 6.0, 10.0))
        self.assertAlmostEqual(result["bias_total_ratio"], -0.1)
        self.assertAlmostEqual(metrics(self.actual, self.actual)["spearman"], 1.0)
        constant = metrics(pd.Series(20.0, index=self.actual.index), self.actual)
        self.assertIsNone(constant["spearman"])
        self.assertIsNone(constant["top_20_overlap"])
        self.assertEqual(top_overlap(-self.actual, self.actual, 0.2), 0.0)

    def test_calibration_groups(self):
        rows = calibration(self.actual * 2, self.actual, 5)
        self.assertEqual([row["predicted_mean"] for row in rows], [0, 20, 40, 60, 80])
        self.assertEqual([row["without_payment"] for row in rows], [1, 0, 0, 0, 0])


if __name__ == "__main__":
    unittest.main()
