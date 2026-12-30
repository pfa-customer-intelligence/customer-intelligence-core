"""Churn Telco (T32) : exclusions, partitions T12, test indépendant, manifeste et scores.

Les données viennent du générateur des tests de survie : aucun résultat n'est à publier.
"""

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from models.survival.dataset import split, survival_frame
from models.survival.test_survival import synthetic_telco

from .telco import EXCLUDED_COLUMNS, LEAKAGE_COLUMNS
from .telco_score import CONTRIBUTION_COLUMNS, load_model, score
from .telco_train import FEATURE_VERSION, FEATURES, churn_frame, run_training, source_variable, train
from .train import CANDIDATE_NAME, REFERENCE_NAME

FAKE_REVISION = "0123456789abcdef0123456789abcdef01234567"


class TelcoChurnFeaturesTest(unittest.TestCase):
    def test_leaks_identifiers_cumulatives_and_offer_are_excluded(self):
        forbidden = {*LEAKAGE_COLUMNS, *EXCLUDED_COLUMNS, "Offer", "Customer ID", "City", "Zip Code", "Latitude",
                     "Longitude", "Total Charges", "Total Revenue", "Number of Referrals", "Referred a Friend"}
        self.assertFalse(forbidden & set(FEATURES))
        self.assertIn("Tenure in Months", FEATURES)
        self.assertEqual(len(FEATURES), 28)

    def test_same_partitions_as_survival(self):
        telco = synthetic_telco(400)
        churn, survival = split(churn_frame(telco)), split(survival_frame(telco))
        for name in ("train", "validation", "test"):
            self.assertEqual(churn[name]["customer_key"].tolist(), survival[name]["customer_key"].tolist())
            np.testing.assert_array_equal(churn[name]["Tenure in Months"], survival[name]["duration"])

    def test_transformed_columns_map_to_source_variables(self):
        self.assertEqual(source_variable("num__Monthly Charge"), "Monthly Charge")
        self.assertEqual(source_variable("cat__Internet Type_Fiber Optic"), "Internet Type")


class TelcoChurnTrainingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.telco = synthetic_telco(600)
        cls.parts = split(churn_frame(cls.telco))
        cls.preprocessor, cls.model, cls.report = train(cls.parts)

    def test_report_is_complete(self):
        for name in (REFERENCE_NAME, CANDIDATE_NAME):
            for part in ("validation", "test"):
                values = self.report[name][part]
                self.assertTrue({"roc_auc", "average_precision", "precision", "recall", "f1", "brier", "confusion_matrix",
                                 "calibration"} <= set(values))
                self.assertEqual(np.sum(values["confusion_matrix"]), len(self.parts[part]))
            self.assertEqual(len(self.report["cross_validation"][name]["roc_auc"]["values"]), 5)
        self.assertEqual(self.report["cross_validation"]["rows"], len(self.parts["train"]) + len(self.parts["validation"]))
        self.assertLess(self.report["shap_reconstructs_margin"]["max_abs_gap"], 1e-4)
        self.assertEqual(set(self.report["shap_mean_abs_log_odds"]), set(FEATURES))

    def test_test_partition_changes_neither_model_nor_threshold(self):
        altered = {name: part.copy() for name, part in self.parts.items()}
        altered["test"]["event"] = 1 - altered["test"]["event"]
        altered["test"]["Monthly Charge"] = 10_000.0
        _, model, report = train(altered)
        self.assertEqual(model.get_booster().get_dump(), self.model.get_booster().get_dump())
        for name in (REFERENCE_NAME, CANDIDATE_NAME):
            self.assertEqual(report[name]["threshold"], self.report[name]["threshold"])
            self.assertEqual(report[name]["validation"], self.report[name]["validation"])
        self.assertEqual(report["cross_validation"], self.report["cross_validation"])

    def test_generated_file_is_refused_then_full_chain(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.telco.to_parquet(root / "telco_clean.parquet", index=False)
            with self.assertRaisesRegex(ValueError, "SYNTH"):
                run_training(root / "telco_clean.parquet", root / "refused", FAKE_REVISION)
            self.assertFalse((root / "refused").exists())
            metadata = run_training(root / "telco_clean.parquet", root / "experience", FAKE_REVISION, test_data=True)
            self.assertEqual((metadata["data_origin"], metadata["feature_version"], metadata["test_data"]),
                             ("synthetic", FEATURE_VERSION, True))
            report = (root / "experience" / "report.md").read_text(encoding="utf-8")
            self.assertNotIn("SYNTH", report)
            self.assertIn("sans validation temporelle", report)

            rows = self.telco.head(50).copy().astype({"Age": "float64"})
            rows.loc[0, "Churn"], rows.loc[1, "Churn"], rows.loc[2, "Churn"] = 1, 0, 0
            rows[FEATURES] = rows[FEATURES].astype(object)
            rows.loc[1, FEATURES] = None
            scored = score(rows, *load_model(root / "experience"), pd.Timestamp("2026-12-30"))
            self.assertEqual(scored.loc[:1, "eligibility_reason"].tolist(), ["already_churned", "no_features"])
            self.assertTrue(scored.loc[:1, ["probability", "risk_class", *CONTRIBUTION_COLUMNS]].isna().all().all())
            self.assertTrue(0 <= scored.loc[2, "probability"] <= 1)
            self.assertEqual(str(scored.loc[2, "prediction_at"]), "2026-12-30 00:00:00+00:00")
            usable = scored["probability"].notna()
            log_odds = np.log(scored.loc[usable, "probability"] / (1 - scored.loc[usable, "probability"]))
            np.testing.assert_allclose(scored.loc[usable, CONTRIBUTION_COLUMNS].sum(axis=1), log_odds, atol=1e-3)

            path = root / "experience" / "model_metadata.json"
            path.write_text(json.dumps({**metadata, "preprocessor_sha256": "0" * 64}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "preprocessor.joblib"):
                load_model(root / "experience")


if __name__ == "__main__":
    unittest.main()
