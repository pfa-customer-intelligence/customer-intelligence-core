"""Protocole v2 : mêmes lignes que ``dataset.partition``, mesures exactes, critère d'adoption."""

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, roc_auc_score

from pipelines.feast.feature_definitions import FEATURE_VERSION_V2, FEATURES_V2

from . import kkbox_v2 as v2
from .dataset import FEATURE_VERSION, FEATURES, LABEL_VERSION, partition

KEYS = ["customer_key", "prediction_at"]


def months(folder: Path, names, members=250, seed=0) -> pd.DataFrame:
    """Un fichier par mois ; le risque dépend de deux variables, avec des valeurs absentes."""
    rng, frames = np.random.default_rng(seed), []
    for month in names:
        days = pd.Period(month, freq="M").days_in_month
        expires = pd.Timestamp(f"{month}-01", tz="UTC") + pd.to_timedelta(rng.integers(0, days, members), unit="D")
        frame = pd.DataFrame(rng.gamma(2, 20, size=(members, len(FEATURES_V2))), columns=FEATURES_V2)
        frame.loc[rng.random(members) < 0.2, "days_since_last_cancel"] = np.nan
        frame.loc[rng.random(members) < 0.1, "paid_amount_30d"] = 0.0
        risk = (frame["paid_amount_30d"] < 25).astype(float) + (frame["plan_days"] > 50)
        frame.insert(0, "customer_key", [f"kkbox:{n}" for n in range(members)])
        frame.insert(1, "prediction_at", expires - pd.Timedelta(days=1))
        frame["expires_at"], frame["label_known_at"] = expires, expires + pd.Timedelta(days=30)
        frame["is_churn"] = (rng.random(members) < 0.05 + 0.4 * risk).astype("int8")
        frame.to_parquet(folder / f"{month}.parquet", index=False)
        frames.append(frame)
    return pd.concat(frames, ignore_index=True)


def config(**changes):
    return {"feature_version": FEATURE_VERSION_V2, "label_version": LABEL_VERSION, "features": list(FEATURES_V2),
            "algorithm": "xgboost", "params": {"max_depth": 3, "learning_rate": 0.2}, "rounds": 20,
            "train_months": v2.TRAIN_MONTHS, "stages": v2.STAGES, "source_gap": v2.SOURCE_GAP, **changes}


class KkboxV2ModelTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def test_stages_follow_the_protocol(self):
        plan = v2.stage_plan("test_b")
        self.assertEqual(plan["train_months"], ["2016-07", "2016-08", "2016-09", "2016-10"])
        self.assertEqual(str(plan["validation_start"].date()), "2016-11-30")
        self.assertEqual(str(plan["test_start"].date()), "2017-01-31")
        self.assertEqual(str(plan["evaluation_at"].date()), "2017-03-30")
        for name in v2.STAGES:
            plan = v2.stage_plan(name)
            self.assertLess(max(plan["train_months"]), plan["validation_month"])
            self.assertLess(plan["validation_month"], plan["test_month"])

    def test_same_rows_as_partition(self):
        """La lecture par mois retient exactement les lignes de ``dataset.partition``."""
        for stage in v2.STAGES:
            with self.subTest(stage=stage):
                folder = self.root / stage
                folder.mkdir()
                plan = v2.stage_plan(stage)
                frame = months(folder, [*plan["train_months"], plan["validation_month"], plan["test_month"]])
                features = frame[[*KEYS, *FEATURES]].assign(batch_id="essai", feature_version=FEATURE_VERSION)
                labels = frame[[*KEYS, "expires_at", "label_known_at", "is_churn"]]
                parts, exclusions, _ = partition(features, labels, plan["validation_start"], plan["test_start"],
                                                 plan["evaluation_at"] + pd.Timedelta(seconds=0))
                got = v2.load_stage(folder, stage)
                for name, part in parts.items():
                    self.assertEqual(len(got[name]["y"]), len(part))
                    self.assertEqual(int(got[name]["y"].sum()), int(part["is_churn"].sum()))
                    self.assertEqual(got[name]["late_labels"], exclusions[name]["unavailable_label_with_features"])
                    np.testing.assert_allclose(np.sort(got[name]["x"][:, 1]), np.sort(part["paid_amount_30d"].astype("float32")))

    def test_unobservable_renewals_are_only_removed_from_training(self):
        plan = v2.stage_plan("development")
        frame = months(self.root, [*plan["train_months"], plan["validation_month"], plan["test_month"]])
        for month, part in frame.groupby(frame["expires_at"].dt.strftime("%Y-%m")):
            part = part.assign(payment_method_id=np.where(np.arange(len(part)) < 30, 39.0, 41.0))
            part.to_parquet(self.root / f"{month}.parquet", index=False)
        got = v2.load_stage(self.root, "development")
        self.assertEqual({name: part["unobservable_labels"] for name, part in got.items()}, {"train": 120, "validation": 0, "test": 0})
        self.assertEqual(len(got["train"]["y"]), 4 * 220)
        self.assertFalse((got["train"]["x"][:, FEATURES_V2.index("payment_method_id")] == 39).any())

    def test_sample_keeps_whole_members(self):
        months(self.root, ["2016-03", "2016-04"])
        part = v2.load(self.root, ["2016-03", "2016-04"], through=pd.Timestamp("2017-01-01", tz="UTC"), sample=0.3)
        self.assertEqual(set(np.unique(part["member"], return_counts=True)[1]), {2})

    def test_weighted_ranking_matches_sklearn_with_ties(self):
        rng = np.random.default_rng(1)
        y, p = (rng.random(3000) < 0.2).astype(float), np.round(rng.random(3000), 2)
        p += y * 0.1
        weights = rng.integers(0, 4, 3000).astype(float)
        average, area = v2.WeightedRanking(y, p).scores(weights)
        self.assertAlmostEqual(average, average_precision_score(y, p, sample_weight=weights), places=10)
        self.assertAlmostEqual(area, roc_auc_score(y, p, sample_weight=weights), places=10)

    def test_bootstrap_draws_members_and_is_reproducible(self):
        rng = np.random.default_rng(2)
        members = np.repeat(np.arange(800), 2)
        y = (rng.random(1600) < 0.2).astype(int)
        good, poor = np.clip(y * 0.5 + rng.random(1600) * 0.5, 0, 1), rng.random(1600)
        first = v2.bootstrap_difference(y, members, good, poor, 0.5, 0.5, draws=100)
        self.assertEqual(first, v2.bootstrap_difference(y, members, good, poor, 0.5, 0.5, draws=100))
        self.assertEqual(first["members"], 800)
        gap = average_precision_score(y, good) - average_precision_score(y, poor)
        self.assertAlmostEqual(first["average_precision"]["difference"], gap, places=10)
        self.assertGreater(first["average_precision"]["low"], 0)
        same = v2.bootstrap_difference(y, members, poor, poor, 0.5, 0.5, draws=50)
        self.assertEqual((same["average_precision"]["low"], same["brier"]["high"]), (0.0, 0.0))

    def test_top_capture(self):
        y, p = np.array([1, 0, 1, 0, 0, 0, 0, 0, 0, 1]), np.array([.9, .8, .7, .1, .1, .1, .1, .1, .1, .1])
        self.assertAlmostEqual(v2.top_capture(y, p, 0.1), 1 / 3)
        # Deux des cinq places vont à des égalités, dont un septième de départs.
        self.assertAlmostEqual(v2.top_capture(y, p, 0.5), (2 + 2 / 7) / 3)

    def test_adoption_needs_both_tests_and_brier(self):
        stage = lambda low, new, old: {"difference_v2_v1": {"average_precision": {"low": low}},
                                       "models": {"v2": {"test": {"brier": new}}, "v1": {"test": {"brier": old}}}}
        good = stage(0.01, 0.03, 0.03)
        self.assertTrue(v2.adoption({"test_a": good, "test_b": good})["adopted"])
        for bad in (stage(0.0, 0.03, 0.03), stage(0.01, 0.031, 0.03)):
            self.assertFalse(v2.adoption({"test_a": good, "test_b": bad})["adopted"])
        self.assertFalse(v2.adoption({"test_b": good})["adopted"])

    def test_frozen_config_is_checked(self):
        path = self.root / "config.json"
        for changes in ({"feature_version": "autre"}, {"features": ["age"]}, {"train_months": 3}, {"algorithm": "autre"}):
            path.write_text(json.dumps(config(**changes)), encoding="utf-8")
            with self.assertRaises(ValueError):
                v2.load_config(path)

    def test_evaluation_ignores_test_labels_for_models_and_thresholds(self):
        plan = v2.stage_plan("test_b")
        names = [*plan["train_months"], plan["validation_month"], plan["test_month"]]
        for algorithm, params in (("xgboost", {"max_depth": 3}), ("lightgbm", {"num_leaves": 7})):
            with self.subTest(algorithm=algorithm):
                folder = self.root / algorithm
                folder.mkdir()
                months(folder, names)
                for month in names:  # un abonné sans aucune ligne avant la demande : toutes ses variables sont absentes
                    frame = pd.read_parquet(folder / f"{month}.parquet")
                    frame.loc[0, FEATURES_V2] = np.nan
                    frame.to_parquet(folder / f"{month}.parquet", index=False)
                settings = config(algorithm=algorithm, params=params)
                first = v2.evaluate(folder, "test_b", settings, folder / "a", "0" * 40, draws=20)
                path = folder / f"{plan['test_month']}.parquet"
                changed = pd.read_parquet(path)
                changed["is_churn"] = (1 - changed["is_churn"]).astype("int8")
                changed.to_parquet(path, index=False)
                second = v2.evaluate(folder, "test_b", settings, folder / "b", "0" * 40, draws=20)
                self.assertEqual(first["model_sha256"], second["model_sha256"])
                for model in ("v1", "v2", "amount_bands"):
                    self.assertEqual(first["models"][model]["test"]["threshold"], second["models"][model]["test"]["threshold"])
                    self.assertEqual(first["models"][model]["test"]["rows"], second["models"][model]["test"]["rows"])
                self.assertGreater(first["difference_v2_v1"]["average_precision"]["difference"], 0)

    def test_package_writes_a_manifest_that_scoring_accepts_and_refuses_a_rejected_model(self):
        from .score import load_model, score

        frame, folders = None, {}
        for stage in ("test_a", "test_b"):
            plan, folder = v2.stage_plan(stage), self.root / stage
            folder.mkdir()
            frame = months(folder, [*plan["train_months"], plan["validation_month"], plan["test_month"]])
            report = v2.evaluate(folder, stage, config(), folder / "sortie", "0" * 40, draws=20)
            # Le critère est testé plus haut : ici les deux étapes sont déclarées favorables.
            report["difference_v2_v1"]["average_precision"]["low"] = 0.1
            report["models"]["v1"]["test"]["brier"] = 1.0
            folders[stage] = folder / "sortie"
            (folders[stage] / "evaluation.json").write_text(json.dumps(report), encoding="utf-8")
        metadata = v2.package(folders, config())
        written = json.loads((folders["test_b"] / "model_metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(written, metadata)
        self.assertEqual(metadata["threshold"], report["models"]["v2"]["test"]["threshold"])
        rows = frame.tail(20).reset_index(drop=True)
        features = rows[[*KEYS, *FEATURES_V2]].assign(batch_id="kkbox-essai", feature_version=FEATURE_VERSION_V2)
        scored = score(features, load_model(folders["test_b"], written), written, rows[[*KEYS, "expires_at"]])
        self.assertTrue(scored["probability"].between(0, 1).all())

        report["models"]["v1"]["test"]["brier"] = 0.0
        (folders["test_b"] / "evaluation.json").write_text(json.dumps(report), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "v1 reste publié"):
            v2.package(folders, config())


if __name__ == "__main__":
    unittest.main()
