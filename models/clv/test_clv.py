"""Vérifie l'estimation de CLV T13 sur des données fabriquées en mémoire.

1. survie conditionnelle partagée avec la prédiction T12 ;
2. formule calculée à la main (actualisation, marge) ;
3. motifs, priorités et valeurs nulles, jamais de zéro artificiel ;
4. sens de variation avec l'horizon et le taux d'actualisation ;
5. paramètres invalides et CLTV refusée en entrée ;
6. comparaison à la CLTV sur la seule partition test ;
7. revenu et CLV KKBox, motifs ;
8. chaîne train → CLV de bout en bout, sorties hors du dépôt.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

from models.survival.dataset import FEATURES, HORIZONS_MONTHS, split, survival_frame, transform
from models.survival.predict import SURVIVAL_COLUMNS, conditional_survival, predict
from models.survival.test_survival import FAKE_REVISION, synthetic_telco
from models.survival.train import cox_survival, train

from models.survival.kkbox_train import KkboxSurvivalModel, fit_preprocessor
from models.survival.train import StepFunction

from .kkbox import DAYS_PER_MONTH, monthly_revenue
from .kkbox import estimate_clv as estimate_kkbox_clv
from .telco import OUTPUT_COLUMNS, estimate_clv, evaluate_against_cltv, run_clv

METADATA = {"model_version": "run-1", "data_origin": "synthetic", "model_sha256": "f" * 64}
REASON_COLUMNS = ["revenue_clv", "margin_clv"]


class ClvTelcoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.telco = synthetic_telco(600)
        model, _ = train(split(survival_frame(cls.telco)))
        # Suivi de l'apprentissage fixé à 72 mois (plafond Telco) pour des bornes déterministes.
        cls.model = replace(model, max_training_duration=72.0)
        cls.active = cls.telco.loc[cls.telco["Churn"].eq(0)].head(20).reset_index(drop=True)

    def rows(self, count: int, tenure: float = 10.0) -> pd.DataFrame:
        rows = self.active.head(count).copy()
        rows["Tenure in Months"] = float(tenure)
        return rows

    def test_conditional_survival_matches_predict_and_cox(self):
        rows = self.active.copy()
        rows["Tenure in Months"] = np.arange(len(rows)) % 40 + 1
        tenure = rows["Tenure in Months"].to_numpy(dtype="float64")
        values = conditional_survival(self.model, rows, tenure, HORIZONS_MONTHS)
        self.assertEqual(values.shape, (len(rows), len(HORIZONS_MONTHS)))
        np.testing.assert_array_equal(values, predict(rows, self.model, METADATA)[SURVIVAL_COLUMNS].to_numpy())
        survival = cox_survival(self.model, transform(self.model.preprocessor, rows.head(1)),
                                [tenure[0], *(tenure[0] + h for h in HORIZONS_MONTHS)])[0]
        np.testing.assert_allclose(values[0], survival[1:] / survival[0], rtol=1e-10)

    def test_formula_by_hand(self):
        row = self.rows(1)
        row["Monthly Charge"] = 50.0
        months = np.arange(1, 13)
        survival = conditional_survival(self.model, row, np.array([10.0]), months)[0]
        undiscounted = estimate_clv(row, self.model, METADATA, discount_rate=0.0).iloc[0]
        self.assertAlmostEqual(undiscounted["revenue_clv"], 50.0 * survival.sum(), places=10)
        discounted = estimate_clv(row, self.model, METADATA, discount_rate=0.10, margin_rate=0.3).iloc[0]
        expected = 50.0 * sum(survival[m - 1] * 1.1 ** (-m / 12) for m in months)
        self.assertAlmostEqual(discounted["revenue_clv"], expected, places=10)
        self.assertAlmostEqual(discounted["margin_clv"], expected * 0.3, places=10)
        self.assertEqual(discounted["margin_rate"], 0.3)
        self.assertTrue(pd.isna(undiscounted["margin_clv"]) and pd.isna(undiscounted["margin_rate"]))
        self.assertTrue(pd.isna(undiscounted["unavailable_reason"]))

    def test_output_contract(self):
        clv = estimate_clv(self.telco.head(30), self.model, METADATA)
        self.assertEqual(list(clv.columns), OUTPUT_COLUMNS)
        self.assertFalse(any(pd.api.types.is_datetime64_any_dtype(clv[c]) for c in clv.columns))
        self.assertFalse([c for c in clv.columns if "date" in c.lower() or c.endswith("_at")])
        expected = {"horizon_months": 12, "horizon_unit": "months", "discount_rate_annual": 0.10,
                    "amount_unit": "source", "clv_version": "clv_v1", "model_version": "run-1",
                    "data_origin": "synthetic", "model_sha256": "f" * 64}
        for column, value in expected.items():
            self.assertTrue(clv[column].eq(value).all(), column)

    def test_reasons_priority_and_nulls(self):
        rows = self.rows(10)
        rows["Monthly Charge"] = rows["Monthly Charge"].astype(object)
        rows.loc[0, ["Tenure in Months", "Churn"]] = [np.nan, 1]  # invalid_tenure avant already_churned
        rows.loc[1, FEATURES] = np.nan  # no_features avant invalid_revenue (Monthly Charge vide)
        rows.loc[2, ["Churn", "Monthly Charge"]] = [1, -5.0]  # already_churned avant invalid_revenue
        rows.loc[3, ["Monthly Charge", "Tenure in Months"]] = ["abc", 61]  # invalid_revenue avant l'horizon
        rows.loc[4, "Monthly Charge"] = -1.0
        rows.loc[5, "Monthly Charge"] = np.nan
        rows.loc[6, "Tenure in Months"] = 61  # 61 + 12 > 72
        rows.loc[7, "Tenure in Months"] = 60  # 60 + 12 = 72 : calculée
        rows.loc[8, "Monthly Charge"] = 0.0
        rows.loc[9, "Tenure in Months"] = -2
        clv = estimate_clv(rows, self.model, METADATA, margin_rate=0.5)
        self.assertEqual(clv["unavailable_reason"].tolist()[:7] + [clv["unavailable_reason"].iloc[9]],
                         ["invalid_tenure", "no_features", "already_churned", "invalid_revenue", "invalid_revenue",
                          "invalid_revenue", "horizon_beyond_follow_up", "invalid_tenure"])
        unavailable = clv["unavailable_reason"].notna()
        self.assertTrue(clv.loc[unavailable, REASON_COLUMNS].isna().all().all())
        self.assertFalse(clv.loc[unavailable, REASON_COLUMNS].eq(0).any().any())
        self.assertTrue(clv.loc[7, "revenue_clv"] > 0 and pd.isna(clv.loc[7, "unavailable_reason"]))
        self.assertEqual(clv.loc[8, ["revenue_clv", "margin_clv"]].tolist(), [0.0, 0.0])
        self.assertTrue(pd.isna(clv.loc[8, "unavailable_reason"]))

    def test_monotonic_in_horizon_and_rate(self):
        rows = self.rows(10, tenure=5)
        by_horizon = np.array([estimate_clv(rows, self.model, METADATA, horizon_months=h)["revenue_clv"].to_numpy()
                               for h in range(1, 25)])
        self.assertTrue((np.diff(by_horizon, axis=0) >= 0).all())
        by_rate = np.array([estimate_clv(rows, self.model, METADATA, discount_rate=r)["revenue_clv"].to_numpy()
                            for r in (0.0, 0.05, 0.10, 0.30)])
        self.assertTrue((np.diff(by_rate, axis=0) <= 0).all())

    def test_invalid_parameters_and_cltv_input_rejected(self):
        rows = self.rows(2)
        for kwargs in ({"horizon_months": 0}, {"horizon_months": 1.5}, {"horizon_months": True},
                       {"discount_rate": -0.01}, {"margin_rate": 0.0}, {"margin_rate": 1.2},
                       {"margin_rate": -0.1}):
            with self.assertRaises(ValueError, msg=kwargs):
                estimate_clv(rows, self.model, METADATA, **kwargs)
        self.assertEqual(estimate_clv(rows, self.model, METADATA, margin_rate=1.0)["margin_rate"].iloc[0], 1.0)
        with self.assertRaises(ValueError):
            estimate_clv(rows.assign(CLTV=4000), self.model, METADATA)

    def test_evaluation_on_test_partition_only(self):
        clv = estimate_clv(self.telco, self.model, METADATA)
        test_keys = set(split(survival_frame(self.telco))["test"]["customer_key"])
        validation = self.telco[["source", "customer_key", "Customer ID", "Churn"]].assign(
            CLTV=clv["revenue_clv"].to_numpy())
        computed_test = validation["customer_key"].isin(test_keys) & clv["revenue_clv"].notna().to_numpy()
        missing = validation.index[computed_test][:2]
        validation.loc[missing, "CLTV"] = np.nan
        report = evaluate_against_cltv(self.telco, clv, validation)
        self.assertEqual(report["rows_test"], len(test_keys))
        self.assertEqual(report["exclusions"]["cltv_missing"], 2)
        self.assertGreater(report["exclusions"]["already_churned"], 0)
        self.assertEqual(report["rows_compared"] + sum(report["exclusions"].values()), report["rows_test"])
        self.assertAlmostEqual(report["spearman"], 1.0)
        self.assertEqual(report["top_20_overlap"], 1.0)
        self.assertEqual(report["parameters"], {"horizon_months": 12, "discount_rate_annual": 0.10,
                                                "margin_rate": None})
        self.assertEqual((report["clv_version"], report["data_origin"], report["model_version"]),
                         ("clv_v1", "synthetic", "run-1"))
        self.assertIn("pas une vérité", report["note"])
        # Les clients hors test n'influencent pas le rapport ; la clé se reconstruit depuis Customer ID.
        shuffled = validation.drop(columns=["customer_key"])
        outside = ~validation["customer_key"].isin(test_keys)
        shuffled.loc[outside, "CLTV"] = np.random.default_rng(0).uniform(0, 9000, int(outside.sum()))
        self.assertEqual(evaluate_against_cltv(self.telco, clv, shuffled), report)
        foreign = pd.concat([validation, pd.DataFrame({"customer_key": ["kkbox:A"], "CLTV": [1.0]})])
        with self.assertRaises(ValueError):
            evaluate_against_cltv(self.telco, clv, foreign)


class KKBoxRevenueTest(unittest.TestCase):
    def test_last_uncancelled_transaction_before_as_of(self):
        def tx(msno, date, expire, paid, days, cancel=0):
            return {"msno": msno, "transaction_date": date, "membership_expire_date": expire, "is_cancel": cancel,
                    "actual_amount_paid": paid, "payment_plan_days": days}

        transactions = pd.DataFrame([
            tx("A", "2017-01-01", "2017-01-31", 149, 30), tx("A", "2017-02-01", "2017-02-08", 99, 7),
            tx("A", "2017-02-10", "2017-02-08", 0, 7, cancel=1),  # annulée : ignorée
            tx("A", "2017-03-15", "2017-04-14", 200, 30),  # après as_of : ignorée
            tx("B", "2017-02-01", "2017-03-01", 129, 0),  # plan à 0 jour
            tx("C", "2017-02-01", "2017-03-01", 129, 30, cancel=1),  # seulement annulée : écarté
            tx("D", "2017-03-01", "2017-03-31", 129, 30),  # seulement après as_of : écarté
            # E : même jour, l'expiration la plus lointaine départage.
            tx("E", "2017-02-05", "2017-04-05", 60, 30), tx("E", "2017-02-05", "2017-03-05", 45, 30),
            tx("F", "2017-02-05", "2017-03-05", -1, 30),  # montant négatif
        ])
        revenue, report = monthly_revenue(transactions, pd.Timestamp("2017-02-28 15:00"))
        rows = revenue.set_index("customer_key")
        self.assertEqual(list(rows.index), ["kkbox:A", "kkbox:B", "kkbox:E", "kkbox:F"])
        self.assertAlmostEqual(rows.loc["kkbox:A", "monthly_revenue"], 424.2857142857143)
        self.assertEqual(rows.loc["kkbox:A", "last_transaction_at"], pd.Timestamp("2017-02-01"))
        self.assertEqual(rows.loc["kkbox:E", "monthly_revenue"], 60.0)
        self.assertTrue(rows.loc[["kkbox:B", "kkbox:F"], "monthly_revenue"].isna().all())
        self.assertTrue(rows["as_of"].eq(pd.Timestamp("2017-02-28")).all())
        self.assertEqual(report, {"as_of": "2017-02-28", "members_retained": 4, "members_with_revenue": 2,
                                  "invalid_revenue": 2, "members_discarded": 2})
        latest, latest_report = monthly_revenue(transactions)
        self.assertEqual(latest_report["as_of"], "2017-03-15")
        self.assertEqual(latest.set_index("customer_key").loc["kkbox:A", "monthly_revenue"], 200.0)

    def test_missing_column_rejected(self):
        with self.assertRaises(ValueError):
            monthly_revenue(pd.DataFrame({"msno": ["A"]}))


class KKBoxClvTest(unittest.TestCase):
    AS_OF = pd.Timestamp("2017-04-01")

    def tx(self, msno, date, expire, **changed):
        return {"msno": msno, "transaction_date": pd.Timestamp(date), "membership_expire_date": pd.Timestamp(expire),
                "is_cancel": 0, "payment_method_id": 41, "payment_plan_days": 30, "plan_list_price": 149.0,
                "actual_amount_paid": 100.0, "is_auto_renew": 1, **changed}

    def model(self, transactions, members, hazard_per_day=0.01, longest=5000.0):
        from models.survival.kkbox_train import FEATURES, entry_features

        days = np.arange(1.0, longest + 1)
        preprocessor = fit_preprocessor(entry_features(transactions, members)[FEATURES])
        columns = len(preprocessor.get_feature_names_out())
        baseline = StepFunction(days, days * hazard_per_day, initial=0.0)
        return KkboxSurvivalModel(preprocessor, pd.Series(np.zeros(columns)), baseline, baseline, 0.1, longest)

    def test_formula_by_hand_and_reasons(self):
        transactions = pd.DataFrame([
            self.tx("actif", "2017-03-15", "2017-04-15"),
            self.tx("offert", "2017-03-15", "2017-04-15", actual_amount_paid=0.0),
            self.tx("fini", "2017-02-01", "2017-03-05"),
            self.tx("revenu", "2016-01-01", "2016-02-01"), self.tx("revenu", "2017-03-15", "2017-04-15"),
            self.tx("sans_duree", "2017-03-15", "2017-04-15", payment_plan_days=0),
            self.tx("sans_fiche", "2017-03-15", "2017-04-15"),
            self.tx("ancien", "2017-03-15", "2017-04-15"),
        ])
        members = pd.DataFrame([
            {"msno": name, "registration_init_time": pd.Timestamp(date), "city": 1, "bd": 30.0, "gender": "male",
             "registered_via": 7}
            for name, date in (("actif", "2016-12-22"), ("offert", "2016-12-22"), ("fini", "2016-12-22"),
                               ("revenu", "2015-12-22"), ("sans_duree", "2016-12-22"), ("ancien", "2004-01-01"))])
        metadata = {"model_version": "m", "data_origin": "synthetic", "model_sha256": "0"}
        clv, _ = estimate_kkbox_clv(transactions, members, self.model(transactions, members), metadata, self.AS_OF)
        rows = clv.set_index("customer_key")
        self.assertEqual(rows["unavailable_reason"].dropna().to_dict(), {
            "kkbox:fini": "no_current_subscription", "kkbox:revenu": "departed_before",
            "kkbox:sans_duree": "invalid_revenue", "kkbox:sans_fiche": "invalid_tenure",
            "kkbox:ancien": "horizon_beyond_follow_up"})
        # Risque constant de 0,01 par jour : S(T + 30 m) / S(T) = exp(-0,3 m).
        expected = sum(100 * np.exp(-0.01 * DAYS_PER_MONTH * m) * 1.1 ** (-m / 12) for m in range(1, 13))
        self.assertAlmostEqual(rows.loc["kkbox:actif", "revenue_clv"], expected)
        self.assertEqual(rows.loc["kkbox:actif", "tenure_days"], 100)
        self.assertEqual(rows.loc["kkbox:offert", "revenue_clv"], 0.0)  # abonnement offert : revenu nul valide
        self.assertTrue(rows.loc[rows["unavailable_reason"].notna(), "revenue_clv"].isna().all())
        self.assertTrue(rows["margin_clv"].isna().all() and rows["data_origin"].eq("synthetic").all())


class EndToEndTest(unittest.TestCase):
    def test_train_then_clv_outside_repo(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            telco = synthetic_telco(500)
            telco.to_parquet(root / "telco_clean.parquet", index=False)
            validation = telco[["source", "customer_key", "Customer ID", "Churn"]].assign(
                CLTV=np.random.default_rng(1).integers(2000, 7000, len(telco)))
            validation.to_csv(root / "telco_validation.csv", index=False)
            repo = Path(__file__).resolve().parents[2]
            environment = {**os.environ, "MLFLOW_DISABLE_AGENT_HINT": "1"}
            subprocess.run([sys.executable, "-m", "models.survival.train", "--telco", str(root / "telco_clean.parquet"),
                            "--output-dir", str(root / "experience"), "--code-revision", FAKE_REVISION, "--test-data"],
                           cwd=repo, env=environment, check=True, capture_output=True)
            command = [sys.executable, "-m", "models.clv.telco", "--telco", str(root / "telco_clean.parquet"),
                       "--model-dir", str(root / "experience"), "--output", str(root / "clv.parquet"),
                       "--margin-rate", "0.4", "--validation", str(root / "telco_validation.csv"),
                       "--evaluation", str(root / "evaluation.json")]
            subprocess.run(command, cwd=repo, env=environment, check=True, capture_output=True)
            clv = pd.read_parquet(root / "clv.parquet")
            self.assertEqual(len(clv), 500)
            self.assertEqual(list(clv.columns), OUTPUT_COLUMNS)
            self.assertTrue(clv.loc[telco["Churn"].eq(1).to_numpy(), "unavailable_reason"].eq("already_churned").all())
            report = json.loads((root / "evaluation.json").read_text(encoding="utf-8"))
            self.assertEqual(report["rows_test"], 100)
            self.assertEqual(report["parameters"]["margin_rate"], 0.4)
            self.assertTrue(-1 <= report["spearman"] <= 1 and 0 <= report["top_20_overlap"] <= 1)
            # Fichier existant refusé ; --validation sans --evaluation refusé.
            again = subprocess.run(command, cwd=repo, env=environment, capture_output=True)
            self.assertEqual(again.returncode, 2)
            alone = subprocess.run(command[:-2] + ["--output", str(root / "other.parquet")], cwd=repo,
                                   env=environment, capture_output=True)
            self.assertEqual(alone.returncode, 2)
            with self.assertRaises(ValueError):
                run_clv(root / "telco_clean.parquet", root / "experience", Path(__file__).parent / "clv.parquet")


if __name__ == "__main__":
    unittest.main()
