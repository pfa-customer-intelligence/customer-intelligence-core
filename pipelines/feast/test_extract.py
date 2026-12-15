"""A real Feast lookup must reject snapshots unavailable at prediction time."""

import unittest

import pandas as pd

from .extract import extract
from .feature_definitions import FEATURES, FEATURE_VERSION


def sample_snapshots():
    snapshots = pd.DataFrame({
        "customer_key": ["kkbox:member"] * 3,
        "observed_through": pd.to_datetime(["2017-03-01", "2017-03-01", "2017-03-03"], utc=True),
        "available_at": pd.to_datetime(["2017-03-01", "2017-03-02", "2017-03-03"], utc=True),
        "batch_id": ["before", "late", "future"],
    })
    for feature in FEATURES:
        snapshots[feature] = [3.0, 40.0, 900.0]
    return snapshots


def sample_requests():
    return pd.DataFrame({
        "customer_key": ["kkbox:member", "kkbox:unknown", "kkbox:member"],
        "prediction_at": pd.to_datetime(["2017-03-01T12:00Z", "2017-03-01T12:00Z", "2017-03-06T12:00Z"], utc=True),
    })


class FeastExtractionTest(unittest.TestCase):
    def test_history_excludes_future_backfills_and_expired_features(self):
        result = extract(sample_requests(), sample_snapshots())
        self.assertEqual(result["transaction_count_30d"].iloc[0], 3.0)
        self.assertEqual(result["batch_id"].iloc[0], "before")
        self.assertTrue(result["transaction_count_30d"].iloc[1:].isna().all())
        self.assertTrue(result["feature_version"].eq(FEATURE_VERSION).all())
        self.assertEqual(result["customer_key"].tolist(), sample_requests()["customer_key"].tolist())

    def test_rejects_cross_source_keys_and_invalid_time_relationship(self):
        requests = sample_requests()
        requests.loc[0, "customer_key"] = "telco:member"
        with self.assertRaisesRegex(ValueError, "KKBox"):
            extract(requests, sample_snapshots())
        snapshots = sample_snapshots()
        snapshots.loc[0, "observed_through"] = snapshots.loc[2, "observed_through"]
        with self.assertRaisesRegex(ValueError, "fin de son observation"):
            extract(sample_requests(), snapshots)

    def test_empty_gold_keeps_requests_without_features(self):
        result = extract(sample_requests(), sample_snapshots().iloc[:0])
        self.assertEqual(len(result), len(sample_requests()))
        self.assertTrue(result[list(FEATURES)].isna().all().all())
        self.assertTrue(result["batch_id"].isna().all())
