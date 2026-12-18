"""Tests T14 sur des données synthétiques en mémoire (aucune donnée client réelle)."""

import json
import tempfile
import unittest
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from .contract import (
    CATEGORICAL_FEATURES, DATASET_COLUMNS, DECISION_VERSION, FEATURES, LABEL_COLUMNS,
    MODEL_FEATURES, NUMERIC_FEATURES, NUMERIC_MODEL_FEATURES, PARTITIONS, STATEMENT_COLUMNS,
)
from .dataset import (
    assign_partition, build_client_dataset, extract_last_statements, file_digest,
    output_outside_repo, partition_summary, split_dataset, validate_dataset,
)
from .score import load_model, score_frame, scoring_report, validate_scoring_frame
from .train import (
    CANDIDATE_NAME, REFERENCE_NAME, build_metadata, choose_threshold, decision_config,
    metrics, render_report, train_models, transform,
)


def synthetic_data(n_clients=180, seed=7):
    """Clients synthétiques avec signal modéré, catégories manquantes et dates étalées."""
    rng = np.random.default_rng(seed)
    categories = np.array(["A", "B", "C", None], dtype=object)
    statement_rows = []
    label_rows = []
    for index in range(n_clients):
        customer_id = f"synth-{index:04d}"
        n_statements = 1 + (index % 3)
        risk = rng.normal()
        target = int(risk + rng.normal(scale=0.25) > 0.0)
        for month in range(n_statements):
            noise = 0.15 if month == n_statements - 1 else 0.5
            row = {
                "source": "amex",
                "is_synthetic": False,
                "customer_ID": customer_id,
                "S_2": pd.Timestamp("2017-12-01") + pd.DateOffset(months=month),
            }
            for name in NUMERIC_FEATURES:
                row[name] = float(rng.normal(scale=0.5))
            row["B_1"] = float(risk + rng.normal(scale=noise))
            row["D_39"] = float(0.6 * risk + rng.normal(scale=noise))
            row["R_1"] = float(0.3 * risk + rng.normal(scale=noise))
            row["B_31"] = float(index % 7)
            if index % 5 == 0:
                row["B_2"] = np.nan
            for offset, name in enumerate(CATEGORICAL_FEATURES):
                row[name] = categories[(index + month + offset) % len(categories)]
            statement_rows.append(row)
        label_rows.append({"source": "amex", "customer_ID": customer_id, "target": target})
    statements = pd.DataFrame(statement_rows, columns=list(STATEMENT_COLUMNS))
    labels = pd.DataFrame(label_rows, columns=list(LABEL_COLUMNS))
    return statements, labels


SMALL_XGB = {
    "n_estimators": 12, "max_depth": 3, "learning_rate": 0.15, "n_jobs": 1,
    "subsample": 1.0, "colsample_bytree": 1.0, "min_child_weight": 1,
}


class DefaultContractTest(unittest.TestCase):
    def test_contract_counts_and_no_target_leakage(self):
        self.assertEqual(len(FEATURES), 188)
        self.assertEqual(len(NUMERIC_FEATURES), 177)
        self.assertEqual(len(CATEGORICAL_FEATURES), 11)
        self.assertEqual(len(MODEL_FEATURES), 189)
        self.assertEqual(set(FEATURES), set(NUMERIC_FEATURES) | set(CATEGORICAL_FEATURES))
        self.assertFalse(set(MODEL_FEATURES) & {"target", "source", "is_synthetic", "customer_ID", "S_2"})
        self.assertEqual(DATASET_COLUMNS[:5], ("customer_key", "prediction_at", "n_statements", "partition", "target"))

    def test_data_preparation_extracts_last_statement_and_counts(self):
        statements, labels = synthetic_data(60)
        dataset = validate_dataset(build_client_dataset(statements, labels))
        self.assertEqual(len(dataset), 60)
        self.assertEqual(dataset["customer_key"].nunique(), 60)
        self.assertTrue(dataset["customer_key"].str.startswith("amex:").all())
        self.assertNotIn("customer_ID", dataset.columns)
        expected = statements.sort_values(["customer_ID", "S_2"]).groupby("customer_ID").tail(1)
        expected = expected.set_index("customer_ID")
        indexed = dataset.set_index(dataset["customer_key"].str.removeprefix("amex:"))
        self.assertEqual(len(indexed), len(expected))
        for customer_id in list(expected.index)[:10]:
            self.assertAlmostEqual(
                float(indexed.loc[customer_id, "B_1"]), float(expected.loc[customer_id, "B_1"]), places=5
            )
            self.assertEqual(
                int(indexed.loc[customer_id, "n_statements"]),
                int((statements["customer_ID"] == customer_id).sum()),
            )
            self.assertEqual(
                pd.Timestamp(indexed.loc[customer_id, "prediction_at"]),
                pd.Timestamp(expected.loc[customer_id, "S_2"]),
            )
        # L'ordre des lignes en entrée ne change ni les clients ni le split.
        shuffled = statements.sample(frac=1, random_state=99).reset_index(drop=True)
        other = build_client_dataset(shuffled, labels.sample(frac=1, random_state=99).reset_index(drop=True))
        pd.testing.assert_frame_equal(dataset, other)

    def test_preparation_rejects_bad_labels_and_non_bijection(self):
        statements, labels = synthetic_data(20)
        missing = labels.iloc[1:].copy()
        with self.assertRaisesRegex(ValueError, "non bijective"):
            build_client_dataset(statements, missing)
        duplicate = pd.concat([labels, labels.iloc[[0]]], ignore_index=True)
        with self.assertRaisesRegex(ValueError, "dupliqué"):
            build_client_dataset(statements, duplicate)
        wrong = labels.copy()
        wrong.loc[0, "target"] = 2
        with self.assertRaisesRegex(ValueError, "binaire"):
            build_client_dataset(statements, wrong)
        bad_source = labels.copy()
        bad_source["source"] = "other"
        with self.assertRaisesRegex(ValueError, "source = 'amex'"):
            build_client_dataset(statements, bad_source)

    def test_split_is_stratified_by_client_and_deterministic(self):
        statements, labels = synthetic_data(180, seed=11)
        dataset = build_client_dataset(statements, labels)
        self.assertEqual(set(dataset["partition"]), set(PARTITIONS))
        counts = dataset["partition"].value_counts()
        self.assertAlmostEqual(counts["train"] / len(dataset), 0.6, delta=0.02)
        self.assertAlmostEqual(counts["validation"] / len(dataset), 0.2, delta=0.02)
        self.assertAlmostEqual(counts["test"] / len(dataset), 0.2, delta=0.02)
        overall = dataset["target"].mean()
        for name in PARTITIONS:
            part = dataset.loc[dataset["partition"].eq(name)]
            self.assertEqual(part["target"].nunique(), 2)
            self.assertAlmostEqual(part["target"].mean(), overall, delta=0.08)
        shuffled = dataset.sample(frac=1, random_state=3).reset_index(drop=True)
        rebuilt = assign_partition(shuffled)
        mapping = dict(zip(dataset["customer_key"], dataset["partition"]))
        other = dict(zip(rebuilt["customer_key"], rebuilt["partition"]))
        self.assertEqual(mapping, other)
        parts = split_dataset(dataset)
        self.assertEqual(sum(len(part) for part in parts.values()), len(dataset))
        for part in parts.values():
            self.assertTrue(part["customer_key"].is_monotonic_increasing)
        summary = partition_summary(dataset)
        self.assertEqual(set(summary), set(PARTITIONS))

    def test_streaming_extraction_matches_in_memory_and_handles_shuffling(self):
        statements, _labels = synthetic_data(70, seed=23)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "statements.parquet"
            shuffled = statements.sample(frac=1, random_state=13).reset_index(drop=True)
            shuffled = shuffled.astype({name: "string" for name in CATEGORICAL_FEATURES})
            shuffled.to_parquet(path, index=False)
            latest, counts, meta = extract_last_statements(path, batch_size=37)
            expected = statements.sort_values(["customer_ID", "S_2"]).groupby("customer_ID").tail(1)
            self.assertEqual(meta["rows_read"], len(statements))
            self.assertEqual(meta["batches"], int(np.ceil(len(statements) / 37)))
            self.assertEqual(len(latest), 70)
            self.assertEqual(len(counts), 70)
            merged = latest.merge(expected[["customer_ID", "S_2", "B_1"]], on="customer_ID",
                                  suffixes=("", "_expected"))
            self.assertTrue((merged["S_2"] == merged["S_2_expected"]).all())
            np.testing.assert_allclose(merged["B_1"], merged["B_1_expected"], rtol=1e-6, atol=1e-6)
            expected_counts = statements["customer_ID"].value_counts()
            self.assertEqual(int(counts.sum()), len(statements))
            for customer_id, value in counts.items():
                self.assertEqual(int(value), int(expected_counts[customer_id]))

    def test_streaming_extraction_rejects_missing_or_extra_columns(self):
        statements, _labels = synthetic_data(8, seed=31)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "statements.parquet"
            statements.assign(colonne_en_trop=1).to_parquet(path, index=False)
            with self.assertRaisesRegex(ValueError, "en trop"):
                extract_last_statements(path)
            statements.drop(columns=["B_1"]).to_parquet(path, index=False)
            with self.assertRaisesRegex(ValueError, "manquantes"):
                extract_last_statements(path)

    def test_output_inside_repo_is_refused(self):
        with self.assertRaisesRegex(ValueError, "hors du dépôt"):
            output_outside_repo(Path(__file__).resolve().parents[2] / "models" / "default" / "tmp")


class DefaultModelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.statements, cls.labels = synthetic_data(210, seed=5)
        cls.dataset = validate_dataset(build_client_dataset(cls.statements, cls.labels))
        cls.parts = split_dataset(cls.dataset)
        cls.result = train_models(
            cls.parts, xgb_params=SMALL_XGB, early_stopping_rounds=4, calibration_bins=4
        )

    def test_metrics_and_threshold_account_for_imbalance(self):
        labels = np.array([0] * 90 + [1] * 10)
        probabilities = np.full(100, 0.2)
        report = metrics(labels, probabilities, 0.5, calibration_bins=4)
        self.assertAlmostEqual(report["prevalence"], 0.1)
        self.assertAlmostEqual(report["average_precision"], 0.1, places=6)
        self.assertEqual(report["confusion_matrix"], [[90, 0], [10, 0]])
        self.assertEqual(report["predicted_positive_rate"], 0.0)
        self.assertGreater(report["brier"], 0.0)
        self.assertIn("roc_auc", report)
        self.assertIn("calibration", report)
        # Un seuil plus bas accepte des positifs ; le seuil reste une décision distincte.
        low = metrics(labels, probabilities, 0.1, calibration_bins=4)
        self.assertEqual(low["recall"], 1.0)
        self.assertEqual(low["confusion_matrix"], [[0, 90], [0, 10]])
        config = decision_config(CANDIDATE_NAME, 0.2)
        self.assertEqual(config["decision_version"], DECISION_VERSION)
        self.assertEqual(config["fingerprint"], decision_config(CANDIDATE_NAME, 0.2)["fingerprint"])
        self.assertNotEqual(config["fingerprint"], decision_config(CANDIDATE_NAME, 0.3)["fingerprint"])
        self.assertEqual(config["fingerprint"], decision_config(CANDIDATE_NAME, 0.2)["fingerprint"])
        threshold = choose_threshold(np.array([0, 0, 1, 1]), np.array([0.1, 0.2, 0.8, 0.9]))
        self.assertTrue(0 < threshold <= 1)

    def test_final_test_does_not_change_model_threshold_or_validation(self):
        original = self.result
        changed_parts = {name: part.copy() for name, part in self.parts.items()}
        changed_parts["test"]["target"] = 1 - changed_parts["test"]["target"]
        changed_parts["test"][list(NUMERIC_MODEL_FEATURES)] = (
            changed_parts["test"][list(NUMERIC_MODEL_FEATURES)] * 1000.0 + 7.0
        )
        changed = train_models(
            changed_parts, xgb_params=SMALL_XGB, early_stopping_rounds=4, calibration_bins=4
        )
        self.assertEqual(
            original["candidate_booster"].save_raw(), changed["candidate_booster"].save_raw()
        )
        self.assertEqual(
            original["report"][CANDIDATE_NAME]["threshold"],
            changed["report"][CANDIDATE_NAME]["threshold"],
        )
        self.assertEqual(
            original["report"][REFERENCE_NAME]["threshold"],
            changed["report"][REFERENCE_NAME]["threshold"],
        )
        self.assertEqual(
            original["report"][CANDIDATE_NAME]["validation"],
            changed["report"][CANDIDATE_NAME]["validation"],
        )
        # Le test reste bien un test : ses métriques changent si ses labels changent.
        self.assertNotEqual(
            original["report"][CANDIDATE_NAME]["test"]["average_precision"],
            changed["report"][CANDIDATE_NAME]["test"]["average_precision"],
        )
        # L'imputation et la standardisation restent ajustées sur le train.
        reference = original["preprocessors"]["reference"].named_transformers_["num"]
        imputer = reference.named_steps["imputer"]
        self.assertTrue(np.isfinite(imputer.statistics_).all())

    def test_report_has_imbalance_metrics_and_shap_control(self):
        report = self.result["report"]
        self.assertLess(self.result["best_iteration"], SMALL_XGB["n_estimators"] - 1)
        self.assertEqual(
            self.result["candidate_booster"].num_boosted_rounds(),
            self.result["best_iteration"] + 1,
        )
        self.assertEqual(report["shap_reconstructs_margin"]["consistent"], True)
        self.assertLess(report["shap_reconstructs_margin"]["max_abs_gap"], 1e-4)
        self.assertEqual(report["shap_reconstructs_margin"]["rows"], len(self.parts["test"]))
        self.assertGreater(len(report["shap_top_features"]), 0)
        for name in (REFERENCE_NAME, CANDIDATE_NAME):
            for split in ("validation", "test"):
                item = report[name][split]
                for key in ("average_precision", "pr_auc", "roc_auc", "precision", "recall",
                            "f1", "balanced_accuracy", "brier", "confusion_matrix", "calibration"):
                    self.assertIn(key, item)
                self.assertAlmostEqual(item["prevalence"], self.parts[split]["target"].mean(), places=6)
        self.assertEqual(len(report["shap_global"]), len(self.result["feature_names"][CANDIDATE_NAME]))

    def test_scoring_shap_and_ineligible_rows_are_null(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            result = self.result
            model_dir = directory / "model"
            model_dir.mkdir()
            dataset_path = directory / "dataset.parquet"
            self.dataset.to_parquet(dataset_path, index=False)
            model_path = model_dir / "model.ubj"
            preprocessor_path = model_dir / "xgboost_preprocessor.joblib"
            result["candidate_booster"].save_model(str(model_path))
            joblib.dump(result["preprocessors"][CANDIDATE_NAME], preprocessor_path)
            metadata = build_metadata(
                result, self.dataset, dataset_path, data_origin="synthetic",
                code_revision="0" * 40, model_version="test-run",
            )
            metadata["model_sha256"] = file_digest(model_path)
            metadata["preprocessor_sha256"] = file_digest(preprocessor_path)
            (model_dir / "model_metadata.json").write_text(
                json.dumps(metadata), encoding="utf-8"
            )
            booster, preprocessor, names, loaded = load_model(model_dir)
            self.assertEqual(len(names), metadata["transformed_feature_count"])
            self.assertEqual(loaded["model_version"], "test-run")

            scoring_input = self.parts["test"].head(12).copy().reset_index(drop=True)
            ineligible_index = scoring_input.index[0]
            for name in NUMERIC_MODEL_FEATURES:
                scoring_input.loc[ineligible_index, name] = np.nan
            for name in CATEGORICAL_FEATURES:
                scoring_input.loc[ineligible_index, name] = pd.NA
            scored = score_frame(scoring_input, booster, preprocessor, metadata)
            self.assertNotIn("target", scored.columns)
            self.assertNotIn("partition", scored.columns)
            # Le Booster tronqué à best_iteration doit coïncider avec le classifieur ajusté,
            # qui applique nativement l'arrêt anticipé (sinon dérive évaluation/scoring).
            expected = self.result["candidate_estimator"].predict_proba(
                transform(preprocessor, scoring_input)
            )[:, 1]
            eligible_rows = scored["probability"].notna().to_numpy()
            np.testing.assert_allclose(
                scored.loc[eligible_rows, "probability"].to_numpy(),
                expected[eligible_rows], atol=1e-5,
            )
            self.assertEqual(scored.loc[ineligible_index, "eligibility_reason"], "no_features")
            self.assertTrue(pd.isna(scored.loc[ineligible_index, "probability"]))
            self.assertTrue(pd.isna(scored.loc[ineligible_index, "risk_class"]))
            shap_columns = [column for column in scored.columns if column.startswith("shap_")]
            self.assertTrue(scored.loc[ineligible_index, shap_columns].isna().all())

            explained = scored.drop(index=ineligible_index)
            self.assertTrue(explained["probability"].between(0, 1).all())
            self.assertTrue(explained["eligibility_reason"].isna().all())
            np.testing.assert_array_equal(
                explained["risk_class"].astype("int64").to_numpy(),
                (explained["probability"] >= metadata["threshold"]).astype("int64").to_numpy(),
            )
            contribution_columns = [column for column in scored.columns
                                    if column.startswith("shap_")]
            margin = explained[contribution_columns].sum(axis=1).to_numpy(dtype="float64")
            np.testing.assert_allclose(
                1.0 / (1.0 + np.exp(-margin)), explained["probability"].to_numpy(), atol=1e-5
            )
            report = scoring_report(scored, metadata["threshold"])
            self.assertEqual(report["rows"], 12)
            self.assertEqual(report["ineligible"], 1)
            self.assertEqual(report["eligible"], 11)
            self.assertNotIn("customer_key", report)
            self.assertGreater(len(report["top_shap"]), 0)

            # Un modèle altéré est refusé par le contrôle d'empreinte.
            model_path.write_bytes(model_path.read_bytes() + b"x")
            with self.assertRaisesRegex(ValueError, "empreinte"):
                load_model(model_dir)

    def test_report_is_aggregated_without_client_ids(self):
        metadata = {
            "data_origin": "synthetic",
            "model_version": "test-run",
            "code_revision": "0" * 40,
            "dataset_sha256": "a" * 64,
            "partitions": partition_summary(self.dataset),
            "xgboost_best_iteration": self.result["best_iteration"],
            "xgboost_params": self.result["xgb_params"],
        }
        text = render_report(self.result["report"], metadata)
        self.assertIn("T14", text)
        self.assertIn("PR-AUC", text)
        self.assertIn("SHAP", text)
        self.assertIn("188 variables du dernier relevé", text)
        self.assertIn("soit 189 variables du modèle", text)
        self.assertIn("pas un churn", text)
        self.assertNotIn("synth-", text)
        self.assertNotIn("amex:", text)

    def test_scoring_input_validation(self):
        frame = self.parts["test"].head(3).copy().reset_index(drop=True)
        validated = validate_scoring_frame(frame)
        self.assertEqual(len(validated), 3)
        duplicate = pd.concat([frame, frame.iloc[[0]]], ignore_index=True)
        with self.assertRaisesRegex(ValueError, "unique"):
            validate_scoring_frame(duplicate)
        bad_key = frame.copy()
        bad_key.loc[0, "customer_key"] = "kkbox:client"
        with self.assertRaisesRegex(ValueError, "amex:"):
            validate_scoring_frame(bad_key)
        missing = frame.drop(columns=["D_39"])
        with self.assertRaisesRegex(ValueError, "manquantes"):
            validate_scoring_frame(missing)


if __name__ == "__main__":
    unittest.main()
