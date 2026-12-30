"""Vérifie le protocole de survie T12 sur des données fabriquées en mémoire.

1. durée, événement et censure Telco, y compris les clients arrivés dans le trimestre ;
2. exclusions des identifiants, des fuites et des cumuls ;
3. transformations ajustées sur l'apprentissage seul ;
4. test final indépendant du choix du modèle ;
5. Kaplan-Meier et Brier IPCW sur un exemple calculé à la main ;
6. survie conditionnelle dans [0, 1], décroissante avec l'horizon, sans colonne de date ;
7. règles KKBox (renouvelé, départ, censuré, sans inscription) ;
8. chaîne train → predict de bout en bout, sorties hors du dépôt.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd
from lifelines import KaplanMeierFitter

from models.churn.telco import EXCLUDED_COLUMNS, LEAKAGE_COLUMNS

from .dataset import (
    CATEGORICAL_FEATURES, CUMULATIVE_COLUMNS, EXCLUDED_FROM_FEATURES, FEATURE_VERSION, FEATURES, IDENTIFIER_COLUMNS,
    NUMERIC_FEATURES, TENURE_ENCODING_COLUMNS, fit_preprocessor, split, survival_frame, verify_real_telco,
)
from .kkbox import build_durations
from .predict import OUTPUT_COLUMNS, SURVIVAL_COLUMNS, load_model, predict, run_prediction
from .train import (
    brier_ipcw, censoring_distribution, cox_survival, integrated_brier, kaplan_meier, output_outside_repo,
    run_training, train,
)

FAKE_REVISION = "0123456789abcdef0123456789abcdef01234567"


def synthetic_telco(rows: int = 600, seed: int = 7) -> pd.DataFrame:
    """``telco_clean`` fictif (45 colonnes), suivant un vrai processus de survie censuré.

    Départ latent exponentiel, de risque lié au contrat et à la facture ; fin
    d'observation uniforme sur 1 à 72 mois ; ancienneté = minimum des deux, arrondie au
    mois supérieur ; ``Churn = 1`` si le départ précède la fin d'observation.
    """
    rng = np.random.default_rng(seed)
    contract = rng.choice(["Month-to-Month", "One Year", "Two Year"], rows, p=[0.5, 0.25, 0.25])
    charge = rng.uniform(20, 120, rows).round(2)
    rate = 0.005 * np.exp(1.4 * (contract == "Month-to-Month") + 0.02 * (charge - 70))
    departure = rng.exponential(1 / rate)
    follow_up = rng.uniform(0, 72, rows)
    churn = (departure <= follow_up).astype(int)
    tenure = np.clip(np.ceil(np.minimum(departure, follow_up)), 1, 72).astype(int)
    binary = {name: rng.integers(0, 2, rows) for name in NUMERIC_FEATURES}
    ids = [f"{index:04d}-SYNTH" for index in range(rows)]
    frame = pd.DataFrame({
        "source": "telco",
        "customer_key": [f"telco:{value}" for value in ids],
        "Customer ID": ids,
        **binary,
        "Age": rng.integers(19, 80, rows),
        "Avg Monthly GB Download": rng.integers(0, 85, rows),
        "Avg Monthly Long Distance Charges": rng.uniform(0, 50, rows).round(2),
        "Monthly Charge": charge,
        "Number of Dependents": rng.integers(0, 4, rows),
        "Number of Referrals": rng.integers(0, 11, rows),
        "Referred a Friend": rng.integers(0, 2, rows),
        "Population": rng.integers(100, 100000, rows),
        "City": rng.choice(["Los Angeles", "San Diego", "Fresno"], rows),
        "Zip Code": rng.choice(["90001", "92101", "93650"], rows),
        "Latitude": rng.uniform(32, 42, rows),
        "Longitude": rng.uniform(-124, -114, rows),
        "Contract": contract,
        "Gender": rng.choice(["Female", "Male"], rows),
        "Internet Type": rng.choice(["DSL", "Cable", "Fiber Optic", "No Internet"], rows),
        "Offer": rng.choice(["No Offer", "Offer A", "Offer B", "Offer E"], rows),
        "Payment Method": rng.choice(["Bank Withdrawal", "Credit Card", "Mailed Check"], rows),
        "Satisfaction Score": np.where(churn == 1, rng.integers(1, 3, rows), rng.integers(3, 6, rows)),
        "Tenure in Months": tenure,
        "Total Charges": (charge * tenure).round(2),
        "Total Revenue": (charge * tenure * 1.1).round(2),
        "Total Long Distance Charges": (tenure * 5.0).round(2),
        "Total Extra Data Charges": rng.integers(0, 150, rows),
        "Total Refunds": rng.uniform(0, 30, rows).round(2),
        "Churn": churn,
    })
    return frame


class TelcoDatasetTest(unittest.TestCase):
    def test_duration_event_and_censoring_including_new_arrivals(self):
        telco = synthetic_telco(20)
        telco.loc[0, ["Tenure in Months", "Churn"]] = [2, 0]  # arrivé dans le trimestre, resté
        telco.loc[1, ["Tenure in Months", "Churn"]] = [1, 1]  # arrivé puis parti
        telco.loc[2, ["Tenure in Months", "Churn"]] = [40, 0]
        frame = survival_frame(telco)
        self.assertEqual(len(frame), 20)
        self.assertEqual(frame.loc[0, ["duration", "event"]].tolist(), [2.0, 0])
        self.assertEqual(frame.loc[1, ["duration", "event"]].tolist(), [1.0, 1])
        self.assertEqual(frame.loc[2, ["duration", "event"]].tolist(), [40.0, 0])
        np.testing.assert_array_equal(frame["duration"], telco["Tenure in Months"].astype(float))
        np.testing.assert_array_equal(frame["event"], telco["Churn"])

    def test_invalid_duration_or_event_rejected(self):
        for column, value in (("Tenure in Months", 0), ("Tenure in Months", np.nan), ("Churn", 2)):
            telco = synthetic_telco(10)
            telco[column] = telco[column].astype("float64")
            telco.loc[3, column] = value
            with self.assertRaises(ValueError):
                survival_frame(telco)

    def test_key_built_from_customer_id(self):
        telco = synthetic_telco(5).drop(columns=["customer_key"])
        self.assertEqual(survival_frame(telco)["customer_key"].iloc[0], "telco:0000-SYNTH")

    def test_excludes_identifiers_leakage_and_cumulative_columns(self):
        forbidden = {*IDENTIFIER_COLUMNS, *LEAKAGE_COLUMNS, *EXCLUDED_COLUMNS, *CUMULATIVE_COLUMNS,
                     "Tenure in Months"}
        self.assertFalse(forbidden & set(FEATURES))
        for name in ("Total Charges", "Total Revenue", "Total Long Distance Charges", "Total Extra Data Charges",
                     "Total Refunds", "Number of Referrals", "Referred a Friend", "Satisfaction Score", "City",
                     "Zip Code", "Latitude", "Longitude"):
            self.assertNotIn(name, FEATURES)
        self.assertEqual(CUMULATIVE_COLUMNS["Number of Referrals"], "cumul qui encode l'ancienneté")
        self.assertEqual(CUMULATIVE_COLUMNS["Referred a Friend"], "cumul qui encode l'ancienneté")
        self.assertEqual((len(NUMERIC_FEATURES), len(CATEGORICAL_FEATURES), len(FEATURES)), (23, 4, 27))
        telco = synthetic_telco(10)
        self.assertEqual(telco.shape[1], 45)
        self.assertTrue({"Number of Referrals", "Referred a Friend"} <= set(telco.columns))
        frame = survival_frame(telco)
        self.assertEqual(list(frame.columns), ["customer_key", "duration", "event", *FEATURES])
        self.assertFalse({"Number of Referrals", "Referred a Friend"} & set(frame.columns))
        self.assertEqual(len(FEATURES), len(set(FEATURES)))

    def test_offer_is_excluded_because_it_encodes_tenure(self):
        self.assertEqual(FEATURE_VERSION, "survival_features_v2")
        self.assertIn("révèle l'ancienneté", TENURE_ENCODING_COLUMNS["Offer"])
        self.assertIn("Offer", EXCLUDED_FROM_FEATURES)
        self.assertNotIn("Offer", FEATURES)
        telco = synthetic_telco(300)
        self.assertNotIn("Offer", survival_frame(telco).columns)
        # Changer Offer ne change donc ni les transformations ni les prédictions.
        changed = telco.assign(Offer="Offer A")
        pd.testing.assert_frame_equal(survival_frame(telco), survival_frame(changed))

    def test_training_refuses_generated_or_incomplete_files(self):
        telco = synthetic_telco(50)
        with self.assertRaisesRegex(ValueError, "SYNTH"):
            verify_real_telco(telco)
        renamed = telco.assign(customer_key=[f"telco:{index:04d}-ABCDE" for index in range(50)])
        with self.assertRaisesRegex(ValueError, "7043"):
            verify_real_telco(renamed)
        with tempfile.TemporaryDirectory() as directory:
            telco.to_parquet(Path(directory) / "telco_clean.parquet", index=False)
            with self.assertRaisesRegex(ValueError, "SYNTH"):
                run_training(Path(directory) / "telco_clean.parquet", Path(directory) / "experience", FAKE_REVISION)
            self.assertFalse((Path(directory) / "experience").exists())

    def test_model_trained_with_v1_features_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "model_metadata.json").write_text(json.dumps(
                {"feature_version": "survival_features_v1", "features": [*FEATURES, "Offer"],
                 "horizons_months": [3, 6, 12]}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "survival_features_v2"):
                load_model(Path(directory))

    def test_split_is_stratified_reproducible_and_disjoint(self):
        frame = survival_frame(synthetic_telco(500))
        parts, again = split(frame), split(frame)
        self.assertEqual([len(parts[n]) for n in ("train", "validation", "test")], [300, 100, 100])
        keys = [set(parts[n]["customer_key"]) for n in ("train", "validation", "test")]
        self.assertFalse(keys[0] & keys[1] or keys[0] & keys[2] or keys[1] & keys[2])
        for name in parts:
            pd.testing.assert_frame_equal(parts[name], again[name])
            self.assertAlmostEqual(parts[name]["event"].mean(), frame["event"].mean(), delta=0.02)

    def test_transforms_fit_on_training_only(self):
        parts = split(survival_frame(synthetic_telco(500)))
        fitted = fit_preprocessor(parts["train"])
        shifted = {name: part.copy() for name, part in parts.items()}
        for name in ("validation", "test"):
            shifted[name]["Monthly Charge"] = 10_000.0
            shifted[name]["Contract"] = "Unseen"
        refitted = fit_preprocessor(shifted["train"])
        numeric = fitted.named_transformers_["num"]
        self.assertTrue(np.allclose(numeric[-1].mean_, refitted.named_transformers_["num"][-1].mean_))
        index = NUMERIC_FEATURES.index("Monthly Charge")
        self.assertAlmostEqual(numeric[-1].mean_[index], parts["train"]["Monthly Charge"].mean())
        encoder = fitted.named_transformers_["cat"][-1]
        self.assertEqual([list(c) for c in encoder.categories_],
                         [sorted(parts["train"][name].unique()) for name in CATEGORICAL_FEATURES])


class SurvivalMetricsTest(unittest.TestCase):
    # Exemple à la main : (T, d) = (1, 1), (2, 0), (3, 1), (4, 0).
    durations = np.array([1.0, 2.0, 3.0, 4.0])
    events = np.array([True, False, True, False])

    def test_kaplan_meier_by_hand_and_against_lifelines(self):
        survival = kaplan_meier(self.durations, self.events)
        # S(1) = 3/4 ; S(3) = 3/4 * (1 - 1/2) = 3/8.
        np.testing.assert_allclose(survival.at([0.5, 1, 2, 3, 10]), [1, 0.75, 0.75, 0.375, 0.375])
        np.testing.assert_allclose(survival.before([1, 3]), [1, 0.75])
        rng = np.random.default_rng(1)
        durations, events = rng.integers(1, 30, 200).astype(float), rng.uniform(size=200) < 0.4
        reference = KaplanMeierFitter().fit(durations, events).survival_function_at_times(range(0, 31))
        np.testing.assert_allclose(kaplan_meier(durations, events).at(range(0, 31)), reference.to_numpy())

    def test_censoring_distribution_by_hand(self):
        censoring = censoring_distribution(self.durations, self.events)
        # Censures en 2 (3 à risque) et 4 (1 à risque) : G(2) = 2/3, G(4) = 0.
        np.testing.assert_allclose(censoring.at([1, 2, 3, 4]), [1, 2 / 3, 2 / 3, 0])
        np.testing.assert_allclose(censoring.before([2, 3, 4]), [1, 2 / 3, 2 / 3])

    def test_brier_ipcw_by_hand(self):
        censoring = censoring_distribution(self.durations, self.events)
        predicted = np.array([0.2, 0.6, 0.7, 0.9])
        # t = 2.5 : 0.2²/G(1-) + 0 (censuré avant t) + 0.3²/G(2.5) + 0.1²/G(2.5)
        #         = (0.04 + 0.135 + 0.015) / 4 = 0.0475
        self.assertAlmostEqual(brier_ipcw(self.durations, self.events, predicted, 2.5, censoring), 0.0475)
        # t = 3 : l'événement en 3 compte, pondéré par G(3-) = 2/3.
        #         (0.04 + 0.49 * 1.5 + 0.01 * 1.5) / 4 = 0.1975
        self.assertAlmostEqual(brier_ipcw(self.durations, self.events, predicted, 3.0, censoring), 0.1975)
        # G appris sur un apprentissage dont le suivi s'arrête en 2 (G(2) = 0) : IPCW non défini en 3.
        short = censoring_distribution([1.0, 2.0], [True, False])
        with self.assertRaises(ValueError):
            brier_ipcw([5.0], [False], [0.5], 3.0, short)
        self.assertAlmostEqual(integrated_brier({1: 0.1, 2: 0.3, 3: 0.2}), (0.2 + 0.25) / 2)

    def test_perfect_prediction_scores_zero(self):
        censoring = censoring_distribution(self.durations, self.events)
        predicted = np.array([0.0, 0.5, 1.0, 1.0])
        self.assertEqual(brier_ipcw(self.durations, self.events, predicted, 2.5, censoring), 0.0)


class TrainTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parts = split(survival_frame(synthetic_telco(600)))
        cls.model, cls.report = train(cls.parts)

    def test_report_contents(self):
        report = self.report
        self.assertEqual(report["transforms_fit_on"], "train")
        self.assertIn(report["selected_penalizer"], [row["penalizer"] for row in report["penalizer_search"]])
        for name in ("kaplan_meier", "cox"):
            for part in ("validation", "test"):
                values = report[name][part]
                self.assertEqual(set(values["brier_ipcw"]), {"3", "6", "12"})
                self.assertEqual(set(values["calibration"]), {"3", "6", "12"})
                self.assertTrue(0 <= values["integrated_brier_1_12"] <= 1)
        self.assertEqual(report["kaplan_meier"]["test"]["c_index_harrell"], 0.5)
        self.assertGreater(report["cox"]["test"]["c_index_harrell"], 0.6)
        for part in ("train", "validation", "test"):
            counts = report["partitions"][part]
            self.assertEqual(counts["rows"], counts["events"] + counts["censored"])

    def test_cox_survival_matches_lifelines(self):
        from .dataset import transform

        matrix = transform(self.model.preprocessor, self.parts["test"].head(5))
        ours = cox_survival(self.model.cox, matrix, [3, 6, 12])
        theirs = self.model.cox.predict_survival_function(matrix, times=[3, 6, 12]).to_numpy().T
        np.testing.assert_allclose(ours, theirs, rtol=1e-8)

    def test_final_test_does_not_change_model(self):
        altered = {name: part.copy() for name, part in self.parts.items()}
        altered["test"]["event"] = 1 - altered["test"]["event"]
        altered["test"]["duration"] = altered["test"]["duration"][::-1].to_numpy()
        model, report = train(altered)
        self.assertEqual(report["selected_penalizer"], self.report["selected_penalizer"])
        self.assertEqual(report["penalizer_search"], self.report["penalizer_search"])
        pd.testing.assert_series_equal(model.cox.params_, self.model.cox.params_)
        self.assertEqual(report["cox"]["validation"], self.report["cox"]["validation"])
        self.assertNotEqual(report["cox"]["test"], self.report["cox"]["test"])


class PredictTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.telco = synthetic_telco(600)
        cls.model, _ = train(split(survival_frame(cls.telco)))
        cls.metadata = {"model_version": "run-1", "data_origin": "synthetic", "model_sha256": "f" * 64}

    def test_conditional_survival_bounded_and_decreasing(self):
        active = self.telco.loc[self.telco["Churn"].eq(0)].head(200).copy()
        active["Tenure in Months"] = np.arange(len(active)) % 50 + 1
        scored = predict(active, self.model, self.metadata)
        values = scored[SURVIVAL_COLUMNS].to_numpy()
        self.assertFalse(np.isnan(values).any())
        self.assertTrue(((values >= 0) & (values <= 1)).all())
        self.assertTrue((values[:, 0] >= values[:, 1]).all() and (values[:, 1] >= values[:, 2]).all())
        self.assertTrue(scored["unavailable_reason"].isna().all())

    def test_conditional_survival_equals_ratio(self):
        row = self.telco.loc[self.telco["Churn"].eq(0)].head(1).copy()
        row["Tenure in Months"] = 10
        from .dataset import transform

        survival = cox_survival(self.model.cox, transform(self.model.preprocessor, row), [10, 13, 16, 22])[0]
        scored = predict(row, self.model, self.metadata)
        np.testing.assert_allclose(scored[SURVIVAL_COLUMNS].to_numpy()[0], survival[1:] / survival[0], rtol=1e-10)

    def test_no_date_column_and_output_contract(self):
        scored = predict(self.telco.head(30), self.model, self.metadata)
        self.assertEqual(list(scored.columns), OUTPUT_COLUMNS)
        self.assertFalse(any(pd.api.types.is_datetime64_any_dtype(scored[c]) for c in scored.columns))
        self.assertFalse([c for c in scored.columns if "date" in c.lower() or c.endswith("_at")
                          or "remaining" in c.lower()])
        self.assertTrue(scored["horizon_unit"].eq("months").all())
        self.assertTrue(scored["data_origin"].eq("synthetic").all())

    def test_unusable_rows_keep_null_with_reason(self):
        rows = self.telco.loc[self.telco["Churn"].eq(0)].head(4).copy().reset_index(drop=True)
        rows["Tenure in Months"] = rows["Tenure in Months"].astype("float64")
        rows.loc[0, FEATURES] = np.nan
        rows.loc[1, "Tenure in Months"] = np.nan
        rows.loc[2, "Churn"] = 1
        # T + 3 dans le suivi, T + 6 au-delà : seul survival_3m reste calculable.
        rows.loc[3, "Tenure in Months"] = self.model.max_training_duration - 5
        scored = predict(rows, self.model, self.metadata)
        self.assertEqual(scored["unavailable_reason"].tolist(),
                         ["no_features", "invalid_tenure", "already_churned", "horizon_beyond_follow_up"])
        self.assertTrue(scored.loc[:2, SURVIVAL_COLUMNS].isna().all().all())
        self.assertTrue(scored.loc[3, "survival_3m"] > 0)
        self.assertTrue(scored.loc[3, ["survival_6m", "survival_12m"]].isna().all())

    def test_partial_features_are_imputed(self):
        rows = self.telco.loc[self.telco["Churn"].eq(0)].head(1).copy()
        rows[FEATURES[:-1]] = np.nan
        scored = predict(rows, self.model, self.metadata)
        self.assertTrue(scored[SURVIVAL_COLUMNS].notna().all().all())


class EndToEndTest(unittest.TestCase):
    def test_train_then_predict_outside_repo(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            telco = synthetic_telco(500)
            telco.to_parquet(root / "telco_clean.parquet", index=False)
            # Lignes de commande réelles : le pickle écrit sous ``python -m`` doit se relire.
            repo = Path(__file__).resolve().parents[2]
            environment = {**os.environ, "MLFLOW_DISABLE_AGENT_HINT": "1"}
            subprocess.run([sys.executable, "-m", "models.survival.train", "--telco", str(root / "telco_clean.parquet"),
                            "--output-dir", str(root / "experience"), "--code-revision", FAKE_REVISION, "--test-data"],
                           cwd=repo, env=environment, check=True, capture_output=True)
            subprocess.run([sys.executable, "-m", "models.survival.predict", "--telco",
                            str(root / "telco_clean.parquet"), "--model-dir", str(root / "experience"),
                            "--output", str(root / "cli.parquet")], cwd=repo, env=environment, check=True,
                           capture_output=True)
            self.assertEqual(len(pd.read_parquet(root / "cli.parquet")), 500)
            metadata = json.loads((root / "experience" / "model_metadata.json").read_text(encoding="utf-8"))
            for name in ("model.pkl", "model_metadata.json", "evaluation.json", "tracking.db"):
                self.assertTrue((root / "experience" / name).exists(), name)
            saved = json.loads((root / "experience" / "model_metadata.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["data_origin"], "synthetic")
            self.assertEqual(saved["code_revision"], FAKE_REVISION)
            self.assertEqual(saved["features"], FEATURES)
            self.assertEqual(len(saved["dataset_sha256"]["telco"]), 64)
            predictions = run_prediction(root / "telco_clean.parquet", root / "experience", root / "pred.parquet")
            self.assertEqual(len(predictions), 500)
            self.assertTrue(predictions["model_version"].eq(metadata["model_version"]).all())
            self.assertTrue(predictions.loc[telco["Churn"].eq(1).to_numpy(), "unavailable_reason"]
                            .eq("already_churned").all())
            with self.assertRaises(ValueError):
                run_training(root / "telco_clean.parquet", root / "experience", FAKE_REVISION)
            with self.assertRaises(ValueError):
                run_training(root / "telco_clean.parquet", root / "other", "abc")
            (root / "experience" / "model.pkl").write_bytes(b"tampered")
            with self.assertRaises(ValueError):
                load_model(root / "experience")

    def test_outputs_refused_inside_repo(self):
        with self.assertRaises(ValueError):
            output_outside_repo(Path(__file__).parent / "experience")


class KKBoxTest(unittest.TestCase):
    def test_renewed_churned_censored_and_missing_registration(self):
        def tx(msno, date, expire, cancel=0):
            return {"msno": msno, "transaction_date": date, "membership_expire_date": expire, "is_cancel": cancel}

        transactions = pd.DataFrame([
            # A : renouvelé à chaque expiration, dont le 01/03 (fenêtre couverte) → censuré.
            tx("A", "2016-12-01", "2017-01-01"), tx("A", "2016-12-31", "2017-02-01"),
            tx("A", "2017-01-31", "2017-03-01"), tx("A", "2017-03-01", "2017-04-01"),
            # B : expiration le 01/01/2017 sans renouvellement → départ.
            tx("B", "2016-12-01", "2017-01-01"),
            # C : expiration le 15/03, après la limite observable du 01/03 → censuré.
            tx("C", "2017-01-15", "2017-02-15"), tx("C", "2017-02-15", "2017-03-15"),
            # D : absent de members → écarté.
            tx("D", "2016-12-01", "2017-01-01"),
            # E : la seule « reconduction » est annulée → départ le 01/12/2016.
            tx("E", "2016-11-01", "2016-12-01"), tx("E", "2016-12-05", "2017-01-05", cancel=1),
        ])
        members = pd.DataFrame({"msno": ["A", "B", "C", "E", "Z"],
                                "registration_init_time": [20160101, 20160601, 20170115, 20160101, 20150101]})
        durations, report = build_durations(transactions, members, pd.Timestamp("2017-03-31"))
        rows = durations.set_index("customer_key")
        self.assertEqual(list(rows.index), ["kkbox:A", "kkbox:B", "kkbox:C", "kkbox:E"])
        self.assertEqual(rows.loc["kkbox:A", ["event", "duration_days"]].tolist(), [0, 425])
        self.assertEqual(rows.loc["kkbox:A", "end_at"], pd.Timestamp("2017-03-01"))
        self.assertEqual(rows.loc["kkbox:B", ["event", "duration_days"]].tolist(), [1, 214])
        self.assertEqual(rows.loc["kkbox:C", ["event", "duration_days"]].tolist(), [0, 45])
        self.assertEqual(rows.loc["kkbox:E", ["event", "duration_days"]].tolist(), [1, 335])
        self.assertEqual(report["members"], 5)
        self.assertEqual(report["members_without_registration_date"], 1)
        self.assertEqual(report["members_retained"], 4)
        self.assertEqual(report["observable_events"], 2)
        self.assertEqual(report["censored_fraction"], 0.5)
        self.assertEqual(report["observable_expirations_through"], "2017-03-01")
        self.assertEqual(report["months_covered"], 5)
        self.assertFalse(report["trains_model"])

    def test_negative_duration_excluded(self):
        transactions = pd.DataFrame([{"msno": "A", "transaction_date": "2016-12-01",
                                      "membership_expire_date": "2017-01-01", "is_cancel": 0}])
        members = pd.DataFrame({"msno": ["A"], "registration_init_time": ["2017-03-20"]})
        durations, report = build_durations(transactions, members, pd.Timestamp("2017-03-31"))
        self.assertTrue(durations.empty)
        self.assertEqual(report["members_with_negative_duration"], 1)


if __name__ == "__main__":
    unittest.main()
