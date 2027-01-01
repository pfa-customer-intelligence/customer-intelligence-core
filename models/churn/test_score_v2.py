"""Scoring v2 : XGBoost et LightGBM, mêmes règles d'éligibilité que v1."""

import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from pipelines.feast.feature_definitions import FEATURE_VERSION_V2, FEATURES_V2

from .dataset import FEATURES, HORIZON_DAYS, validate_features
from .kkbox_v2 import fit
from .score import load_model, score
from .train import file_digest

AT = pd.Timestamp("2017-04-01", tz="UTC")


def requests(rows=300, seed=0):
    rng = np.random.default_rng(seed)
    frame = pd.DataFrame(rng.gamma(2, 20, size=(rows, len(FEATURES_V2))), columns=FEATURES_V2)
    frame["plan_discount"] -= 40  # un montant payé au-dessus du prix affiché est possible
    frame.loc[rng.random(rows) < 0.3, "days_since_last_cancel"] = np.nan
    frame.insert(0, "customer_key", [f"kkbox:{n}" for n in range(rows)])
    return frame.assign(prediction_at=AT, batch_id="essai", feature_version=FEATURE_VERSION_V2, availability_basis="snapshot")


class ScoreV2Test(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.frame = requests()
        self.context = self.frame[["customer_key", "prediction_at"]].assign(expires_at=AT + pd.Timedelta(days=12))
        self.names = [name for name in FEATURES_V2 if name != "registered_via"]

    def trained(self, algorithm, params):
        x, y = self.frame[self.names].to_numpy("float32"), (self.frame["plan_days"] > 40).astype("int8").to_numpy()
        predict, _, model = fit(algorithm, params, 15, (x, y), threads=1)
        path = self.root / ("model.ubj" if algorithm == "xgboost" else "model.txt")
        model.save_model(str(path))
        metadata = {"feature_version": FEATURE_VERSION_V2, "features": self.names, "algorithm": algorithm, "threshold": 0.5,
                    "horizon_days_after_expiration": HORIZON_DAYS, "model_version": "essai", "data_origin": "observed",
                    "model_sha256": file_digest(path), "decision_config": {"decision_version": "v2", "fingerprint": "x"}}
        return load_model(self.root, metadata), metadata, predict(x)

    def test_scores_and_contributions(self):
        context = self.context.copy()
        context.loc[0, "expires_at"] = AT + pd.Timedelta(days=45)
        for algorithm, params in (("xgboost", {"max_depth": 3}), ("lightgbm", {"num_leaves": 7})):
            with self.subTest(algorithm=algorithm):
                model, metadata, expected = self.trained(algorithm, params)
                scored = score(self.frame, model, metadata, context)
                np.testing.assert_allclose(scored["probability"][1:], expected[1:], rtol=1e-5)
                self.assertEqual(scored.loc[0, "eligibility_reason"], "expiration_outside_horizon")
                columns = [*(f"shap_{name}" for name in self.names), "shap_base_log_odds"]
                self.assertTrue(scored.loc[0, ["probability", *columns]].isna().all())
                margin = scored.loc[1:, columns].sum(axis=1)
                np.testing.assert_allclose(1 / (1 + np.exp(-margin)), expected[1:], atol=1e-4)
                self.assertNotIn("shap_registered_via", scored)

    def test_changed_model_or_contract_is_refused(self):
        model, metadata, _ = self.trained("lightgbm", {"num_leaves": 7})
        with self.assertRaisesRegex(ValueError, "contrat"):
            score(self.frame, model, {**metadata, "features": ["age"]}, self.context)
        with self.assertRaisesRegex(ValueError, "contrat"):
            score(self.frame, model, {**metadata, "feature_version": "kkbox_behavior_v1"}, self.context)
        with self.assertRaisesRegex(ValueError, "empreinte"):
            load_model(self.root, {**metadata, "model_sha256": "0" * 64})

    def test_validation_follows_the_version(self):
        self.assertEqual(len(validate_features(self.frame, FEATURE_VERSION_V2)), len(self.frame))
        with self.assertRaises(ValueError):
            validate_features(self.frame)
        with self.assertRaisesRegex(ValueError, "domaine"):
            validate_features(self.frame.assign(plan_days=-1.0), FEATURE_VERSION_V2)
        v1 = self.frame[["customer_key", "prediction_at", "batch_id", *FEATURES]].assign(feature_version="kkbox_behavior_v1")
        self.assertEqual(len(validate_features(v1)), len(v1))


if __name__ == "__main__":
    unittest.main()
