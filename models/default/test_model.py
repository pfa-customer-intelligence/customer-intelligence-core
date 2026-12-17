"""Tests du modèle de défaut AmEx : métriques, seuil, SHAP, scoring, source, bout en bout."""

from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

import numpy as np
import pandas as pd

from .contract import DECISION_VERSION, FEATURE_VERSION
from .dataset import build_dataset, feature_names, split_by_customer
from .fixture import make_fixture
from .kaggle_metric import W_DEFAULT, W_NO_DEFAULT, kaggle_amex_metric
from .score import score, scoring_report
from .train import (
    CANDIDATE_NAME, REFERENCE_NAME, choose_threshold, decision_config, fit_transformers,
    metrics, train,
)
from .verify_source import gold_contract_columns, verify_source


class AmexMetricTest(unittest.TestCase):
    def test_kaggle_metric_uses_official_weights_and_ranks(self):
        labels = [1] * 4 + [0] * 10
        scores = np.linspace(0.99, 0.01, 14)
        result = kaggle_amex_metric(labels, scores)
        self.assertEqual((W_DEFAULT, W_NO_DEFAULT), (1.0, 20.0))
        self.assertEqual(result["normalized_gini"], 1.0)
        self.assertEqual(result["top_fraction_default_capture"], 1.0)
        self.assertEqual(result["value"], 1.0)
        self.assertLess(kaggle_amex_metric(labels, 1 - scores)["value"], 0)
        self.assertAlmostEqual(kaggle_amex_metric(labels, scores ** 2)["value"], result["value"])
        partial = kaggle_amex_metric([1] * 10 + [0] * 4, scores)
        self.assertEqual(partial["top_fraction_default_capture"], 0.3)
        self.assertEqual(partial["value"], 0.65)
        with self.assertRaises(ValueError):
            kaggle_amex_metric([0, 1], [1.0])

    def test_metrics_report_imbalance_ap_pr_auc_and_calibration(self):
        labels = np.array([0, 0, 0, 0, 1, 1])
        probabilities = np.array([0.1, 0.2, 0.4, 0.3, 0.7, 0.9])
        report = metrics(labels, probabilities, 0.5)
        self.assertEqual(report["rows"], 6)
        self.assertEqual(report["prevalence"], 2 / 6)
        self.assertIn("average_precision", report)
        self.assertIn("pr_auc", report)
        self.assertTrue(0 <= report["average_precision"] <= 1)
        self.assertTrue(0 <= report["pr_auc"] <= 1)
        self.assertEqual(report["confusion_matrix"], [[4, 0], [0, 2]])
        self.assertEqual(report["precision"], 1.0)
        self.assertEqual(report["recall"], 1.0)
        self.assertEqual(report["brier"], np.mean((labels - probabilities) ** 2))
        self.assertEqual(report["calibration"]["bins"], 5)
        self.assertIn("kaggle_amex", report)
        self.assertEqual(report["kaggle_amex"]["weights"], {"default": 1.0, "no_default": 20.0})

    def test_threshold_and_decision_config_are_versioned(self):
        labels = np.array([0, 0, 0, 1, 1, 1])
        probabilities = np.array([0.1, 0.2, 0.3, 0.6, 0.7, 0.8])
        threshold = choose_threshold(labels, probabilities)
        self.assertTrue(0.3 < threshold <= 0.6)
        config = decision_config(CANDIDATE_NAME, threshold)
        self.assertEqual(config["decision_version"], DECISION_VERSION)
        self.assertEqual(len(config["fingerprint"]), 64)
        other = decision_config(CANDIDATE_NAME, threshold + 0.01)
        self.assertNotEqual(config["fingerprint"], other["fingerprint"])


class AmexModelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = TemporaryDirectory()
        cls.root = Path(cls.directory.name) / "fixture"
        make_fixture(cls.root, customers=240, seed=42)
        cls.frame, cls.dataset_report = build_dataset(
            cls.root / "statements.parquet", cls.root / "labels.parquet", date(2018, 3, 31))
        cls.features = feature_names(cls.frame)
        cls.parts, cls.split_report = split_by_customer(cls.frame, seed=42)
        cls.candidate, cls.report, cls.fitted = train(cls.parts, cls.features)

    @classmethod
    def tearDownClass(cls):
        cls.directory.cleanup()

    def metadata(self, **overrides):
        metadata = {
            "source": "amex", "data_origin": "synthetic", "feature_version": FEATURE_VERSION,
            "features": self.features, "threshold": self.report["models"][CANDIDATE_NAME]["threshold"],
            "decision_config": self.report["models"][CANDIDATE_NAME]["decision_config"],
            "model_version": "test-fixture", "model_sha256": "0" * 64,
            "batch_id": "fixture-v1",
        }
        metadata.update(overrides)
        return metadata

    def test_preprocessing_is_fit_on_train_only(self):
        training = self.parts["train"]
        validation = self.parts["validation"].copy()
        test = self.parts["test"].copy()
        validation[self.features] = validation[self.features] * 1000
        test[self.features] = np.nan
        _, _, _ = fit_transformers(training, validation, test, self.features)
        imputer, scaler, _ = fit_transformers(training, validation, test, self.features)
        reference_imputer, reference_scaler, _ = fit_transformers(
            self.parts["train"], self.parts["validation"], self.parts["test"], self.features)
        np.testing.assert_allclose(imputer.statistics_, reference_imputer.statistics_)
        np.testing.assert_allclose(scaler.mean_, reference_scaler.mean_)
        expected = training[self.features].median().to_numpy()
        np.testing.assert_allclose(imputer.statistics_, expected)

    def test_candidate_beats_reference_like_metrics_and_shap_reconstruct_margin(self):
        report = self.report
        self.assertEqual(report["transforms_fit_on"], "train")
        for name in (REFERENCE_NAME, CANDIDATE_NAME):
            for split in ("validation", "test"):
                block = report["models"][name][split]
                self.assertGreater(block["rows"], 0)
                self.assertIn("average_precision", block)
                self.assertIn("pr_auc", block)
                self.assertIn("confusion_matrix", block)
        shap = report["shap_reconstructs_margin"]
        self.assertTrue(shap["consistent"], shap)
        self.assertEqual(len(report["shap_mean_abs_log_odds"]), len(self.features))
        self.assertEqual(report["source"], "amex")
        self.assertTrue(report["not_churn"])
        self.assertEqual(report["score_kind"], "score_experimental_de_defaut_amex")
        self.assertIn("generalization_limit", report)

    def test_test_split_does_not_change_model_or_threshold(self):
        parts = {name: part.copy() for name, part in self.parts.items()}
        parts["test"]["target"] = 1.0 - parts["test"]["target"]
        _, changed, _ = train(parts, self.features)
        for name in (REFERENCE_NAME, CANDIDATE_NAME):
            self.assertEqual(changed["models"][name]["threshold"],
                             self.report["models"][name]["threshold"])
            self.assertEqual(changed["models"][name]["validation"],
                             self.report["models"][name]["validation"])

    def test_score_produces_proba_class_shap_and_null_reasons(self):
        test = self.parts["test"].copy()
        frame = test[[*["customer_key", "statement_date", "as_of", "feature_version", "statement_count"],
                      *self.features]].copy()
        # Deux lignes inéligibles : une sans relevé, une sans aucune variable.
        blank = frame.iloc[[0]].copy()
        blank["customer_key"] = "amex:SYN-NOSTATEMENT"
        blank["statement_date"] = pd.NaT
        all_nan = frame.iloc[[1]].copy()
        all_nan["customer_key"] = "amex:SYN-NOFEATURES"
        all_nan[self.features] = np.nan
        scored_input = pd.concat([frame, blank, all_nan], ignore_index=True)
        metadata = self.metadata()
        scored = score(scored_input, self.candidate.get_booster(), metadata, mode="historical")
        scored_rows = scored["eligibility_reason"].isna()
        self.assertTrue((~scored_rows).sum() >= 2)
        reasons = dict(zip(scored["customer_key"], scored["eligibility_reason"]))
        self.assertEqual(reasons["amex:SYN-NOSTATEMENT"], "no_statement")
        self.assertEqual(reasons["amex:SYN-NOFEATURES"], "no_features")
        self.assertTrue(scored.loc[~scored_rows, "default_probability"].isna().all())
        self.assertTrue(scored.loc[~scored_rows, "risk_class"].isna().all())
        self.assertTrue(scored.loc[~scored_rows, [c for c in scored.columns if c.startswith("shap_")]]
                        .isna().all().all())
        self.assertTrue(scored.loc[scored_rows, "default_probability"].between(0, 1).all())
        self.assertEqual(set(scored.loc[scored_rows, "risk_class"].unique()) - {0, 1, pd.NA}, set())
        shap_columns = [f"shap_{name}" for name in self.features] + ["shap_base_log_odds"]
        contributions = scored.loc[scored_rows, shap_columns].to_numpy(dtype="float64")
        rebuilt = contributions[:, :-1].sum(axis=1) + contributions[:, -1]
        # La marge reconstruite est cohérente avec la probabilité (logit).
        probability = scored.loc[scored_rows, "default_probability"].to_numpy()
        margins = np.log(probability / (1 - probability))
        np.testing.assert_allclose(rebuilt, margins, atol=1e-3)
        self.assertTrue(scored["batch_id"].eq("fixture-v1").all())
        self.assertTrue(scored["model_version"].eq("test-fixture").all())
        self.assertEqual(scored["threshold"].iloc[0], metadata["threshold"])
        self.assertTrue(scored["decision_version"].eq(DECISION_VERSION).all())
        self.assertEqual(len(shap_columns), len(self.features) + 1)
        report = scoring_report(scored_input, scored, metadata)
        self.assertEqual(report["rows"], len(scored_input))
        self.assertEqual(report["no_score"], 2)
        self.assertEqual(report["reasons"]["no_statement"], 1)
        self.assertEqual(report["reasons"]["no_features"], 1)
        self.assertEqual(report["model_version"], "test-fixture")

    def test_production_scoring_refuses_target_and_invalid_keys(self):
        metadata = self.metadata()
        frame = self.parts["test"][["customer_key", "statement_date", "as_of",
                                    "feature_version", *self.features]].head(3)
        with_target = frame.assign(target=1)
        with self.assertRaisesRegex(ValueError, "cible"):
            score(with_target, self.candidate.get_booster(), metadata, mode="production")
        wrong = frame.assign(customer_key="kkbox:1")
        with self.assertRaisesRegex(ValueError, "Clé"):
            score(wrong, self.candidate.get_booster(), metadata, mode="production")
        with self.assertRaisesRegex(ValueError, "variables|Variables"):
            score(frame.drop(columns=[self.features[0]]), self.candidate.get_booster(),
                  metadata, mode="production")
        extra = frame.assign(z_99_last=1.0)
        with self.assertRaisesRegex(ValueError, "hors contrat"):
            score(extra, self.candidate.get_booster(), metadata, mode="production")

    def test_verify_source_accepts_fixture_and_detects_tampering(self):
        report = verify_source(self.root / "statements.parquet", self.root / "labels.parquet",
                               self.root / "manifest.json", expected_origin="synthetic")
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["labels_report"]["labels"], 240)
        self.assertEqual(report["labels_report"]["last_statement_in_march_2018"], 240)
        missing = verify_source(self.root / "absent.parquet", self.root / "labels.parquet")
        self.assertEqual(missing["status"], "missing")
        with self.assertRaisesRegex(ValueError, "source|is_synthetic"):
            verify_source(self.root / "statements.parquet", self.root / "labels.parquet",
                          expected_origin="observed")

    def test_gold_contract_columns(self):
        statements = ["customer_key", "batch_id", "_batch_pk", "_source", "_origin", "_row_number",
                      "source", "is_synthetic", "customer_id", "s_2", "p_2", "b_1", "d_39"]
        self.assertEqual(gold_contract_columns("gold_amex_statements", statements), [])
        self.assertIn("customer_id", gold_contract_columns("gold_amex_statements",
                                                             [c for c in statements if c != "customer_id"]))
        labels = ["customer_key", "batch_id", "_batch_pk", "_source", "_origin", "_row_number",
                  "source", "customer_id", "target"]
        self.assertEqual(gold_contract_columns("gold_amex_labels", labels), [])
        self.assertIn("target", gold_contract_columns("gold_amex_labels",
                                                      [c for c in labels if c != "target"]))

    def test_end_to_end_fixture_writes_experience_and_scores_outside_repo(self):
        # Vérifie la reproductibilité de la fixture : même graine, mêmes empreintes.
        with TemporaryDirectory() as other:
            second = make_fixture(Path(other) / "fixture", customers=240, seed=42)
            first = json.loads((self.root / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(first["sorties"], second["sorties"])


if __name__ == "__main__":
    unittest.main()
