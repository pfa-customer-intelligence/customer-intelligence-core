"""Verify the model protocol using dated examples generated in memory."""

import unittest

import numpy as np
import pandas as pd

from .dataset import FEATURES, FEATURE_VERSION, partition
from .score import score
from .train import train


def examples():
    features, labels = [], []
    for day in ("2017-01-01", "2017-02-15", "2017-04-01"):
        prediction = pd.Timestamp(day, tz="UTC")
        expiration = prediction + pd.Timedelta(days=1)
        for index in range(16):
            key = {"customer_key": f"kkbox:synthetic-{index}", "prediction_at": prediction}
            features.append({
                **key, "batch_id": "synthetic-v1", "feature_version": FEATURE_VERSION,
                **dict(zip(FEATURES, [float(index), float(index * 2), 3.0, float(index * 15)])),
            })
            labels.append({
                **key, "expires_at": expiration, "label_known_at": expiration + pd.Timedelta(days=30),
                "is_churn": int(index > 7),
            })
    return pd.DataFrame(features), pd.DataFrame(labels)


def dates():
    return tuple(pd.Timestamp(day, tz="UTC") for day in ("2017-02-15", "2017-04-01", "2017-05-10"))


class ChurnTest(unittest.TestCase):
    def test_temporal_separation_and_late_labels(self):
        features, labels = examples()
        labels.loc[0, "label_known_at"] = dates()[0]
        parts, exclusions = partition(features, labels, *dates())
        self.assertEqual([len(parts[name]) for name in parts], [15, 16, 16])
        self.assertEqual(exclusions["train"]["unavailable_label_with_features"], 1)
        self.assertLess(parts["train"]["label_known_at"].max(), dates()[0])
        self.assertLess(parts["validation"]["label_known_at"].max(), dates()[1])
        self.assertGreaterEqual(parts["test"]["prediction_at"].min(), dates()[1])

    def test_rejects_labels_without_full_renewal_window(self):
        features, labels = examples()
        labels.loc[0, "label_known_at"] = labels.loc[0, "expires_at"]
        with self.assertRaisesRegex(ValueError, "30 jours"):
            partition(features, labels, *dates())

    def test_final_test_labels_do_not_change_model_or_threshold(self):
        features, labels = examples()
        parts, _ = partition(features, labels, *dates())
        original, original_report = train(parts)
        labels.loc[labels["prediction_at"].ge(dates()[1]), "is_churn"] ^= 1
        new_parts, _ = partition(features, labels, *dates())
        changed, changed_report = train(new_parts)
        self.assertEqual(original.get_booster().save_raw(), changed.get_booster().save_raw())
        self.assertEqual(original_report["xgboost"]["threshold"], changed_report["xgboost"]["threshold"])
        self.assertNotEqual(original_report["xgboost"]["test"]["pr_auc"], changed_report["xgboost"]["test"]["pr_auc"])

    def test_scoring_and_shap_are_consistent_and_ineligible_scores_are_null(self):
        features, labels = examples()
        parts, _ = partition(features, labels, *dates())
        model, report = train(parts)
        requested = features.iloc[-16:].copy()
        requested.loc[requested.index[0], FEATURES] = np.nan
        metadata = {
            "feature_version": FEATURE_VERSION, "features": FEATURES, "threshold": report["xgboost"]["threshold"],
            "horizon_days_after_expiration": 30, "model_version": "test-fixture",
        }
        scores = score(requested, model.get_booster(), metadata)
        self.assertTrue(scores[["probability", "risk_class"]].iloc[0].isna().all())
        self.assertEqual(report["xgboost"]["test"]["rows"], 16)
        self.assertIn("brier", report["reference_logistique"]["test"])
        explained = scores.iloc[1:]
        margin = explained.filter(like="shap_").sum(axis=1)
        np.testing.assert_allclose(1 / (1 + np.exp(-margin)), explained["probability"], atol=1e-6)
