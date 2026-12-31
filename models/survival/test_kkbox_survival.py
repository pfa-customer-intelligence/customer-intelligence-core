"""Survie KKBox : entrée retardée, risque de base, départs prédits, prédiction, sur des jeux fabriqués."""

import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from . import kkbox_landmark, kkbox_predict, kkbox_train
from .dataset import split
from .kkbox_train import FEATURES, HORIZONS_DAYS, fit_cox, survival_frame
from .train import StepFunction, breslow_cumulative_hazard, kaplan_meier

REVISION = "0" * 40
COVERAGE = pd.Timestamp("2017-03-31")


def tx(msno, date, expire, cancel=0, **changed):
    return {"msno": msno, "transaction_date": pd.Timestamp(date), "membership_expire_date": pd.Timestamp(expire),
            "is_cancel": cancel, "payment_method_id": 41, "payment_plan_days": 30, "plan_list_price": 149.0,
            "actual_amount_paid": 149.0, "is_auto_renew": 1, **changed}


def member(msno, registered, **changed):
    return {"msno": msno, "registration_init_time": pd.Timestamp(registered), "city": 1, "bd": 30.0, "gender": "male",
            "registered_via": 7, **changed}


def subscribers(count=1500, seed=0):
    """Abonnés mensuels : départ à chaque échéance avec 5 % (renouvellement automatique) ou 20 % (manuel) de risque."""
    rng = np.random.default_rng(seed)
    transactions, members = [], []
    for number in range(count):
        name, auto = f"m{number:05d}", int(rng.random() < 0.6)
        first = pd.Timestamp("2015-01-01") + pd.Timedelta(days=int(rng.integers(0, 600)))
        members.append(member(name, first - pd.Timedelta(days=int(rng.integers(0, 1500))), city=int(rng.integers(1, 4))))
        date = first
        while date <= COVERAGE:
            expire = date + pd.Timedelta(days=30)
            transactions.append(tx(name, date, expire, is_auto_renew=auto))
            if rng.random() < (0.05 if auto else 0.20):
                break
            date = expire
    return pd.DataFrame(transactions), pd.DataFrame(members)


class FrameTest(unittest.TestCase):
    def test_delayed_entry_and_entry_features_by_hand(self):
        transactions = pd.DataFrame([
            # A : inscrit le 01/01/2010, vu à partir du 01/12/2016 ; départ le 01/01/2017.
            tx("A", "2016-12-01", "2017-01-01", payment_plan_days=31),
            # B : la première transaction est annulée, l'entrée est la suivante ; toujours abonné.
            tx("B", "2016-10-01", "2016-11-01", cancel=1, payment_method_id=10),
            tx("B", "2016-12-01", "2017-02-01", payment_method_id=20), tx("B", "2017-02-01", "2017-05-01", payment_method_id=30),
            # C : entre après la dernière expiration observable du 01/03 → aucun suivi.
            tx("C", "2017-03-10", "2017-04-10"),
            # D : transaction avant l'inscription → entrée à 0.
            tx("D", "2016-12-01", "2017-01-01"),
        ])
        members = pd.DataFrame([member("A", "2010-01-01"), member("B", "2016-01-01"), member("C", "2017-02-20"),
                                member("D", "2016-12-11")])
        frame, report = survival_frame(transactions, members, COVERAGE)
        rows = frame.set_index("customer_key")
        self.assertEqual(sorted(rows.index), ["kkbox:A", "kkbox:B", "kkbox:D"])
        self.assertEqual(rows.loc["kkbox:A", ["entry", "duration", "event"]].tolist(), [2526, 2557, 1])
        self.assertEqual(rows.loc["kkbox:B", ["entry", "duration", "event"]].tolist(), [335, 425, 0])
        self.assertEqual(rows.loc["kkbox:B", "payment_method_id"], 20)
        self.assertEqual(rows.loc["kkbox:D", ["entry", "duration", "event"]].tolist(), [0, 21, 1])
        self.assertEqual((report["members_without_follow_up"], report["members_entering_before_registration"]), (1, 1))

    def test_later_transactions_do_not_change_features(self):
        transactions, members = subscribers(60)
        first = transactions.sort_values("transaction_date").groupby("msno").head(1)
        order = ["msno", *FEATURES]
        pd.testing.assert_frame_equal(kkbox_train.entry_features(transactions.sample(frac=1, random_state=1), members)[order],
                                      kkbox_train.entry_features(first, members)[order])

    def test_excluded_columns_are_not_features(self):
        self.assertFalse(set(FEATURES) & set(kkbox_train.EXCLUDED_FROM_FEATURES))

    def test_sample_is_fixed(self):
        population = [f"m{number}" for number in range(1000)]
        chosen = kkbox_train.sample_members(population, 100)
        self.assertEqual(len(set(chosen)), 100)
        self.assertEqual(list(chosen), list(kkbox_train.sample_members(population[::-1], 100)))


class CoxTest(unittest.TestCase):
    def test_same_coefficients_as_lifelines_with_delayed_entry(self):
        from lifelines import CoxPHFitter

        rng = np.random.default_rng(3)
        x = pd.DataFrame(rng.normal(size=(400, 3)), columns=["a", "b", "c"])
        entry = rng.uniform(0, 5, 400)
        time = entry + rng.exponential(1 / (0.2 * np.exp(x["a"] * 0.8 - x["b"] * 0.5)))
        part = pd.DataFrame({"entry": entry, "duration": np.minimum(time, 12.0), "event": (time <= 12).astype(int)})
        part = part[part["duration"] > part["entry"]]
        x = x.loc[part.index]
        reference = CoxPHFitter().fit(x.join(part), "duration", "event", entry_col="entry").params_
        np.testing.assert_allclose(fit_cox(x, part, 0.0).to_numpy(), reference.to_numpy(), atol=1e-5)
        # Sans l'entrée, le résultat est différent : le test distingue bien les deux ensembles à risque.
        self.assertGreater(np.abs(fit_cox(x, part.assign(entry=0.0), 0.0) - reference).max(), 1e-3)

    def test_penalty_shrinks_coefficients(self):
        rng = np.random.default_rng(4)
        x = pd.DataFrame({"a": rng.normal(size=300)})
        part = pd.DataFrame({"entry": 0.0, "duration": rng.exponential(np.exp(-x["a"])), "event": 1})
        self.assertLess(abs(fit_cox(x, part, 1.0)["a"]), abs(fit_cox(x, part, 0.001)["a"]))


class EvaluationTest(unittest.TestCase):
    def test_horizon_outcomes_by_hand(self):
        part = pd.DataFrame({"entry_at": pd.to_datetime(["2016-01-01", "2016-01-01", "2016-01-01", "2017-02-01"]),
                             "entry": [100.0, 0.0, 0.0, 0.0], "duration": [190.0, 91.0, 400.0, 20.0], "event": [1, 1, 0, 1]})
        kept, departed = kkbox_train.horizon_outcomes(part, 90, pd.Timestamp("2017-03-01"))
        self.assertEqual(kept.index.tolist(), [0, 1, 2])  # le dernier n'est pas suivi 90 jours
        self.assertEqual(departed.tolist(), [1.0, 0.0, 0.0])

    def test_departure_probability_by_hand(self):
        baseline = StepFunction(np.array([50.0, 120.0]), np.array([0.1, 0.4]), initial=0.0)
        got = kkbox_train.departure_probability(baseline, [0.0, 50.0], 90, [1.0, 2.0])
        np.testing.assert_allclose(got, [1 - np.exp(-0.1), 1 - np.exp(-0.6)])

    def test_training_check_refuses_a_baseline_that_ignores_entry(self):
        frame, report = survival_frame(*subscribers(400), COVERAGE)
        end, risk = pd.Timestamp(report["observable_expirations_through"]), np.ones(len(frame))
        good = breslow_cumulative_hazard(frame["duration"], frame["event"], frame["entry"], risk)
        check = kkbox_train.check_training_departures(good, frame, risk, end)
        self.assertAlmostEqual(check["expected_departures_cumulative_hazard"], check["observed_departures"], places=6)
        ignoring = breslow_cumulative_hazard(frame["duration"], frame["event"], np.zeros(len(frame)), risk)
        with self.assertRaisesRegex(ValueError, "Risque de base"):
            kkbox_train.check_training_departures(ignoring, frame, risk, end)


class EndToEndTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temporary.name)
        cls.transactions, cls.members = subscribers()
        cls.transactions.to_parquet(cls.root / "tx.parquet", index=False)
        cls.members.to_parquet(cls.root / "members.parquet", index=False)
        cls.metadata = kkbox_train.run_training(cls.root / "tx.parquet", cls.root / "members.parquet", cls.root / "model",
                                                REVISION, COVERAGE, data_origin="synthetic")

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def test_model_beats_reference_and_finds_the_risk_factor(self):
        import json

        report = json.loads((self.root / "model" / "evaluation.json").read_text(encoding="utf-8"))
        cox, reference = report["cox"]["test"], report["kaplan_meier"]["test"]
        self.assertGreater(cox["c_index_truncated"], 0.6)
        self.assertEqual(reference["c_index_truncated"], 0.5)
        self.assertLess(cox["horizons"]["180"]["brier"], reference["horizons"]["180"]["brier"])
        self.assertLess(report["cox_coefficients"]["cat__is_auto_renew_1"], -0.8)
        for horizon in HORIZONS_DAYS:
            row = cox["horizons"][str(horizon)]
            self.assertAlmostEqual(row["predicted_departure_rate"], row["observed_departure_rate"], delta=0.08)

    def test_prediction_contract_reasons_and_blocks(self):
        as_of = pd.Timestamp("2017-04-01")
        whole = kkbox_predict.run_prediction(self.root / "tx.parquet", self.root / "members.parquet", self.root / "model",
                                             self.root / "p1.parquet", as_of)
        blocks = kkbox_predict.run_prediction(self.root / "tx.parquet", self.root / "members.parquet", self.root / "model",
                                              self.root / "p2.parquet", as_of, size=400)
        self.assertEqual(whole.columns.tolist(), kkbox_predict.OUTPUT_COLUMNS)
        pd.testing.assert_frame_equal(whole.sort_values("customer_key").reset_index(drop=True),
                                      blocks.sort_values("customer_key").reset_index(drop=True))
        self.assertEqual(len(whole), self.members["msno"].nunique())
        served = whole[whole["unavailable_reason"].isna()]
        self.assertGreater(len(served), 100)
        self.assertTrue(((served["survival_90d"] >= served["survival_180d"])
                         & (served["survival_180d"] >= served["survival_365d"]) & served["survival_365d"].between(0, 1)).all())
        gone = whole["unavailable_reason"].eq("no_current_subscription")
        self.assertTrue(gone.any() and whole.loc[gone, kkbox_predict.SURVIVAL_COLUMNS].isna().all(axis=None))

    def test_landmark_uses_the_partition_and_only_past_transactions(self):
        model, _ = kkbox_predict.load_model(self.root / "model")
        frame, population = survival_frame(self.transactions, self.members, COVERAGE)
        as_of = pd.Timestamp("2016-01-01")
        report = kkbox_landmark.landmark(self.transactions, self.members, model, as_of, frame, population)
        test = split(frame)["test"]
        # Présents : entrés avant la date et pas encore partis à cette date.
        present = test[(test["entry_at"] < as_of) & (test["entry_at"] + pd.to_timedelta(
            test["duration"] - test["entry"], unit="D") >= as_of)]
        self.assertEqual(report["members"], len(present))
        for row in report["horizons"].values():
            self.assertAlmostEqual(row["predicted_departure_rate"], row["observed_departure_rate"], delta=0.12)
        with self.assertRaisesRegex(ValueError, "Suivi trop court"):
            kkbox_landmark.landmark(self.transactions, self.members, model, "2016-12-01", frame, population)

    def test_returning_member_and_future_transactions(self):
        as_of = pd.Timestamp("2017-04-01")
        transactions = pd.DataFrame([
            tx("retour", "2016-01-01", "2016-02-01"), tx("retour", "2017-03-15", "2017-04-15"),
            tx("futur", "2017-03-15", "2017-04-15"), tx("inconnu", "2017-03-15", "2017-04-15"),
        ])
        members = pd.DataFrame([member("retour", "2015-06-01"), member("futur", "2017-03-15")])
        state = kkbox_predict.member_state(transactions, members, as_of).set_index("msno")
        self.assertEqual(state.loc["retour", "unavailable_reason"], "departed_before")
        self.assertEqual(state.loc["inconnu", "unavailable_reason"], "invalid_tenure")
        self.assertTrue(pd.isna(state.loc["futur", "unavailable_reason"]))
        self.assertEqual(state.loc["futur", "tenure_days"], 17)

    def test_modified_model_is_refused(self):
        import shutil

        copy = self.root / "modifie"
        shutil.copytree(self.root / "model", copy)
        with (copy / "model.pkl").open("ab") as handle:
            handle.write(b"x")
        with self.assertRaisesRegex(ValueError, "empreinte"):
            kkbox_predict.load_model(copy)

    def test_kaplan_meier_reference_uses_entry(self):
        frame, _ = survival_frame(self.transactions, self.members, COVERAGE)
        with_entry = kaplan_meier(frame["duration"], frame["event"], frame["entry"])
        without = kaplan_meier(frame["duration"], frame["event"])
        self.assertLess(with_entry.at(900.0), without.at(900.0))


if __name__ == "__main__":
    unittest.main()
