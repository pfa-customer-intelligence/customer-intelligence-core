import unittest

import numpy as np
import pandas as pd

from .amount_reference import assign_bands, evaluate, fit_bands


class AmountReferenceTest(unittest.TestCase):
    def test_bands_and_rates_by_hand(self):
        # 4 montants nuls (3 départs), puis 1 à 10 : le seul départ est au montant 10.
        amounts = [0] * 4 + list(range(1, 11))
        labels = [1, 1, 1, 0] + [0] * 9 + [1]
        edges, rates = fit_bands(amounts, labels)
        self.assertEqual(len(edges), 9)
        self.assertEqual(rates.tolist(), [0.75] + [0.0] * 9 + [1.0])
        self.assertEqual(assign_bands([0, 0.5, 1, 10, 500], edges).tolist(), [0, 1, 1, 10, 10])

    def test_repeated_amounts_share_one_band(self):
        edges, rates = fit_bands([0, 99, 99, 99, 99, 149], [1, 0, 0, 1, 0, 1])
        self.assertEqual(edges.tolist(), sorted(set(edges.tolist())))
        self.assertEqual(len(set(assign_bands([99, 99], edges).tolist())), 1)
        self.assertEqual(rates[0], 1.0)

    def test_invalid_amounts_are_refused(self):
        for amounts in ([0, np.nan], [0, -1], [1, 2], [0, 0]):
            with self.assertRaises(ValueError):
                fit_bands(amounts, [0, 1])

    def test_rates_only_come_from_training(self):
        def part(amounts, labels):
            return pd.DataFrame({"paid_amount_30d": amounts, "is_churn": labels})
        training = part([0, 0, 99, 99, 149, 149], [1, 1, 0, 0, 0, 1])
        validation, test = part([0, 99, 149, 99], [1, 0, 1, 0]), part([0, 99, 149, 0], [0, 1, 0, 1])
        report = evaluate({"train": training, "validation": validation, "test": test})
        flipped = evaluate({"train": training, "validation": validation, "test": test.assign(is_churn=1 - test["is_churn"])})
        self.assertEqual([band["rate_train"] for band in report["bands"]], [band["rate_train"] for band in flipped["bands"]])
        self.assertEqual(report["threshold"], flipped["threshold"])
        self.assertEqual(sum(band["rows_test"] for band in report["bands"]), 4)
        self.assertEqual(report["validation"]["roc_auc"], 1.0)


if __name__ == "__main__":
    unittest.main()
