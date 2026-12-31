"""Vérifie le protocole T11 sur des exemples datés générés en mémoire.

1. séparation temporelle train / validation / test et exclusions comptées ;
2. labels sans fenêtre de 30 jours refusés ;
3. le test final ne change ni le modèle ni le seuil ;
4. scoring éligible avec contexte d'expiration, inéligible laissé nul, SHAP local
   qui reconstitue la marge, traçabilité (dates, horizon, lot, version, origine) ;
5. choix de seuil distinct et traçable (version + empreinte) ;
6. préparation des labels KKBox (renouvellement, résiliation, suivi incomplet) ;
7. compatibilité T10 : chaîne réelle make_fixture → extract → partition/train → score,
   métadonnées recopiées, contexte joint par clé, mode replay refusé au scoring.
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from pipelines.feast.extract import extract
from pipelines.feast.make_fixture import build

from .dataset import FEATURES, FEATURE_VERSION, HORIZON_DAYS, availability_basis_counts, partition, validate_features
from .labels import prepare_labels
from .score import CONTRIBUTION_COLUMNS, score
from .telco import telco_assessment
from . import train as train_module
from .train import decision_config, train


def examples():
    features, labels = [], []
    for day in ("2017-01-01", "2017-02-15", "2017-04-01"):
        prediction = pd.Timestamp(day, tz="UTC")
        expiration = prediction + pd.Timedelta(days=1)
        for index in range(16):
            key = {"customer_key": f"kkbox:synthetic-{index}", "prediction_at": prediction}
            features.append({
                **key, "batch_id": "synthetic-v1", "feature_version": FEATURE_VERSION,
                "observed_through": prediction - pd.Timedelta(days=1),
                "available_at": prediction,
                **dict(zip(FEATURES, [float(index), float(index * 2), 3.0, float(index * 15)])),
            })
            labels.append({
                **key, "expires_at": expiration, "label_known_at": expiration + pd.Timedelta(days=30),
                "is_churn": int(index > 7),
            })
    return pd.DataFrame(features), pd.DataFrame(labels)


def dates():
    return tuple(pd.Timestamp(day, tz="UTC") for day in ("2017-02-15", "2017-04-01", "2017-05-10"))


def metadata(report, model_version="test-fixture"):
    return {
        "feature_version": FEATURE_VERSION, "features": FEATURES,
        "threshold": report["xgboost"]["threshold"],
        "horizon_days_after_expiration": HORIZON_DAYS, "model_version": model_version,
        "data_origin": "synthetic", "decision_config": report["xgboost"]["decision_config"],
    }


class ChurnTest(unittest.TestCase):
    def test_temporal_separation_and_late_labels(self):
        features, labels = examples()
        labels.loc[0, "label_known_at"] = dates()[0]
        parts, exclusions, cohorts = partition(features, labels, *dates())
        self.assertEqual([len(parts[name]) for name in parts], [15, 16, 16])
        self.assertEqual(exclusions["train"]["unavailable_label_with_features"], 1)
        self.assertLess(parts["train"]["label_known_at"].max(), dates()[0])
        self.assertLess(parts["validation"]["label_known_at"].max(), dates()[1])
        self.assertGreaterEqual(parts["test"]["prediction_at"].min(), dates()[1])
        # Les cohortes rapportent taille, équilibre des classes et exclusions.
        self.assertEqual(cohorts["train"]["rows"], 15)
        self.assertEqual(cohorts["train"]["excluded"], 1)
        self.assertAlmostEqual(cohorts["test"]["churn_prevalence"], 0.5)

    def test_rejects_labels_without_full_renewal_window(self):
        features, labels = examples()
        labels.loc[0, "label_known_at"] = labels.loc[0, "expires_at"]
        with self.assertRaisesRegex(ValueError, "30 jours"):
            partition(features, labels, *dates())

    def test_final_test_labels_do_not_change_model_or_threshold(self):
        features, labels = examples()
        parts, _, _ = partition(features, labels, *dates())
        original, original_report = train(parts)
        labels.loc[labels["prediction_at"].ge(dates()[1]), "is_churn"] ^= 1
        new_parts, _, _ = partition(features, labels, *dates())
        changed, changed_report = train(new_parts)
        self.assertEqual(original.get_booster().save_raw(), changed.get_booster().save_raw())
        self.assertEqual(original_report["xgboost"]["threshold"], changed_report["xgboost"]["threshold"])
        self.assertNotEqual(original_report["xgboost"]["test"]["pr_auc"], changed_report["xgboost"]["test"]["pr_auc"])

    def test_transforms_are_fit_on_training_only(self):
        features, labels = examples()
        parts, _, _ = partition(features, labels, *dates())
        _, report = train(parts)
        # Les médianes viennent de l'entraînement (index 0..15) : un test perturbé ne les change pas.
        perturbed = {name: part.copy() for name, part in parts.items()}
        perturbed["test"][FEATURES] = perturbed["test"][FEATURES] * 1000.0
        _, other = train(perturbed)
        self.assertEqual(report["transforms"]["medians"], other["transforms"]["medians"])
        self.assertEqual(report["transforms"]["scaler_mean"], other["transforms"]["scaler_mean"])

    def test_cross_validation_keeps_each_member_in_one_fold(self):
        rng = np.random.default_rng(0)
        frame = pd.DataFrame(rng.normal(size=(600, len(FEATURES))), columns=FEATURES)
        frame["customer_key"] = [f"kkbox:{number % 200}" for number in range(600)]
        frame["is_churn"] = (rng.random(600) < 0.3).astype(int)
        seen = []

        class Spy:
            def fit(self, values, labels):
                self.members = set(frame.loc[values.index, "customer_key"])

            def predict_proba(self, values):
                held = set(frame.loc[values.index, "customer_key"])
                seen.append((self.members & held, held))
                return np.column_stack([np.zeros(len(values)), rng.random(len(values))])

        with mock.patch.object(train_module, "build_models", lambda: (Spy(), Spy())):
            report = train_module.cross_validation(frame)
        self.assertEqual(len(seen), 10)
        self.assertTrue(all(not common for common, _ in seen))
        self.assertEqual(set().union(*(held for _, held in seen)), set(frame["customer_key"]))
        self.assertEqual(len(report["xgboost"]["roc_auc"]["values"]), 5)

    def test_decision_config_is_distinct_and_traceable(self):
        first = decision_config("xgboost", 0.42)
        second = decision_config("xgboost", 0.43)
        self.assertEqual(first["decision_version"], "kkbox_churn_decision_v1")
        self.assertNotEqual(first["fingerprint"], second["fingerprint"])
        self.assertEqual(first["fingerprint"], decision_config("xgboost", 0.42)["fingerprint"])

    def test_scoring_and_shap_are_consistent_and_ineligible_scores_are_null(self):
        features, labels = examples()
        parts, _, _ = partition(features, labels, *dates())
        model, report = train(parts)
        requested = features.iloc[-16:].copy().reset_index(drop=True)
        context = labels.iloc[-16:][["customer_key", "prediction_at", "expires_at"]].copy().reset_index(drop=True)
        # Un client sans variable : inéligible ; un autre sans contexte d'expiration : inéligible.
        requested.loc[requested.index[0], FEATURES] = np.nan
        requested.loc[requested.index[1], "customer_key"] = "kkbox:sans-expiration"
        # Le contexte porte une ligne pour chacun des 14 autres clients seulement.
        context = context.iloc[2:].reset_index(drop=True)
        scores = score(requested, model.get_booster(), metadata(report), context)
        self.assertTrue(scores[["probability", "risk_class"]].iloc[0].isna().all())
        self.assertEqual(scores.loc[0, "eligibility_reason"], "no_features")
        self.assertTrue(pd.isna(scores.loc[1, "probability"]))
        self.assertEqual(scores.loc[1, "eligibility_reason"], "no_expiration_context")
        self.assertEqual(report["xgboost"]["test"]["rows"], 16)
        self.assertIn("brier", report["reference_logistique"]["test"])
        explained = scores.iloc[2:]
        self.assertTrue(explained["probability"].notna().all())
        margin = explained[CONTRIBUTION_COLUMNS].sum(axis=1)
        np.testing.assert_allclose(1 / (1 + np.exp(-margin)), explained["probability"], atol=1e-6)
        # Traçabilité : dates, horizon effectif, lot, version du modèle, origine.
        for column in ("expires_at", "effective_horizon_days", "batch_id", "model_version",
                       "data_origin", "decision_version", "decision_fingerprint", "observed_through",
                       "available_at"):
            self.assertIn(column, scores.columns)
        self.assertTrue(explained["model_version"].eq("test-fixture").all())
        self.assertTrue(explained["data_origin"].eq("synthetic").all())
        self.assertTrue(explained["effective_horizon_days"].eq(1.0).all())

    def test_scoring_requires_expiration_context(self):
        features, labels = examples()
        parts, _, _ = partition(features, labels, *dates())
        model, report = train(parts)
        requested = features.iloc[-16:].copy().reset_index(drop=True)
        with self.assertRaisesRegex(ValueError, "contexte d'expiration"):
            score(requested, model.get_booster(), metadata(report), None)

    def test_expiration_outside_horizon_is_ineligible(self):
        features, labels = examples()
        parts, _, _ = partition(features, labels, *dates())
        model, report = train(parts)
        requested = features.iloc[-16:].copy().reset_index(drop=True)
        context = labels.iloc[-16:][["customer_key", "prediction_at", "expires_at"]].copy().reset_index(drop=True)
        context.loc[0, "expires_at"] = context.loc[0, "prediction_at"] + pd.Timedelta(days=400)
        scores = score(requested, model.get_booster(), metadata(report), context)
        self.assertEqual(scores.loc[0, "eligibility_reason"], "expiration_outside_horizon")
        self.assertTrue(pd.isna(scores.loc[0, "probability"]))


class FeastCompatibilityTest(unittest.TestCase):
    """Sortie réelle de ``pipelines.feast.extract`` et métadonnées T10 au scoring."""

    def trained(self):
        features, labels = examples()
        parts, _, _ = partition(features, labels, *dates())
        model, report = train(parts)
        return features, labels, model.get_booster(), metadata(report)

    def test_real_chain_from_fixture_to_scores(self):
        with tempfile.TemporaryDirectory(prefix="t11-chain-") as directory:
            root = Path(directory)
            build(root, customers=40, seed=7)
            requests = pd.read_parquet(root / "requests.parquet")
            labels = pd.read_parquet(root / "labels.parquet")
            snapshots = pd.read_parquet(root / "snapshots.parquet")
        extraction = extract(requests, snapshots)
        self.assertIn("availability_basis", extraction.columns)
        self.assertTrue(extraction["availability_basis"].dropna().eq("snapshot").all())
        boundaries = tuple(pd.Timestamp(day, tz="UTC") for day in ("2017-03-20", "2017-05-20", "2017-07-30"))
        parts, exclusions, cohorts = partition(extraction, labels, *boundaries)
        model, report = train(parts)
        self.assertTrue(report["shap_reconstructs_margin"]["consistent"])
        self.assertIn("missing_features_by_reason", exclusions["train"])
        counts = availability_basis_counts(parts)
        self.assertEqual(counts["train"], {"snapshot": cohorts["train"]["rows"]})
        self.assertEqual(sum(sum(value.values()) for value in counts.values()),
                         sum(cohort["rows"] for cohort in cohorts.values()))
        requested = extraction.loc[extraction["prediction_at"].eq(extraction["prediction_at"].max())]
        context = labels[["customer_key", "prediction_at", "expires_at"]]
        scores = score(requested, model.get_booster(), metadata(report), context)
        self.assertEqual(len(scores), len(requested))
        self.assertTrue(scores["probability"].notna().all())
        self.assertTrue(scores["effective_horizon_days"].eq(10.0).all())
        for column in ("availability_basis", "unavailable_reason", "published_at", "observation_end"):
            self.assertIn(column, scores.columns)
        self.assertTrue(scores["availability_basis"].eq("snapshot").all())
        np.testing.assert_array_equal(scores["published_at"].to_numpy(), requested["published_at"].to_numpy())

    def test_features_accept_availability_basis_and_reject_unknown_values(self):
        features, _ = examples()
        features["availability_basis"] = "publication"
        features.loc[0, "availability_basis"] = None
        features.loc[1, "availability_basis"] = "replay"
        features.loc[2, "availability_basis"] = "snapshot"
        validated = validate_features(features)
        self.assertIsNone(validated.loc[0, "availability_basis"])
        features.loc[3, "availability_basis"] = "live"
        with self.assertRaisesRegex(ValueError, "availability_basis"):
            validate_features(features)

    def test_mixed_and_partial_context_is_joined_by_key(self):
        features, labels, model, model_metadata = self.trained()
        requested = features.iloc[-16:].copy().reset_index(drop=True)
        context = labels.iloc[-16:][["customer_key", "prediction_at", "expires_at"]].copy()
        # Expiration propre à chaque client, contexte mélangé, deux demandes absentes,
        # et une ligne de contexte d'une autre date de prédiction.
        context["expires_at"] = context["prediction_at"] + pd.to_timedelta(range(1, 17), unit="D")
        expected = context.set_index("customer_key")["expires_at"]
        context = context.iloc[2:].sample(frac=1.0, random_state=3)
        stray = context.iloc[[0]].copy()
        stray["prediction_at"] -= pd.Timedelta(days=60)
        stray["expires_at"] = stray["prediction_at"]
        context = pd.concat([stray, context]).reset_index(drop=True)
        scores = score(requested, model, model_metadata, context)
        for position in (0, 1):
            self.assertTrue(pd.isna(scores.loc[position, "expires_at"]))
            self.assertTrue(pd.isna(scores.loc[position, "effective_horizon_days"]))
            self.assertEqual(scores.loc[position, "eligibility_reason"], "no_expiration_context")
        for _, row in scores.iloc[2:].iterrows():
            self.assertEqual(row["expires_at"], expected[row["customer_key"]])
            self.assertAlmostEqual(row["effective_horizon_days"],
                                   (row["expires_at"] - row["prediction_at"]).total_seconds() / 86400.0)
        self.assertTrue(scores.iloc[2:]["probability"].notna().all())

    def test_customer_not_in_batch_is_no_features_and_keeps_reason(self):
        features, labels, model, model_metadata = self.trained()
        requested = features.iloc[-16:].copy().reset_index(drop=True)
        requested["availability_basis"] = "publication"
        requested["unavailable_reason"] = None
        requested.loc[0, FEATURES] = np.nan
        requested.loc[0, ["batch_id", "availability_basis"]] = None
        requested.loc[0, "unavailable_reason"] = "customer_not_in_batch"
        context = labels.iloc[-16:][["customer_key", "prediction_at", "expires_at"]]
        scores = score(requested, model, model_metadata, context)
        self.assertEqual(scores.loc[0, "eligibility_reason"], "no_features")
        self.assertEqual(scores.loc[0, "unavailable_reason"], "customer_not_in_batch")
        self.assertTrue(scores.loc[0, ["probability", *CONTRIBUTION_COLUMNS]].isna().all())
        self.assertTrue(scores.loc[1:, "availability_basis"].eq("publication").all())

    def test_missing_features_are_broken_down_by_unavailable_reason(self):
        features, labels = examples()
        features["unavailable_reason"] = None
        for position, reason in ((0, "customer_not_in_batch"), (1, "customer_not_in_batch"),
                                 (2, "no_snapshot_before_prediction")):
            features.loc[position, FEATURES] = np.nan
            features.loc[position, "unavailable_reason"] = reason
        _, exclusions, _ = partition(features, labels, *dates())
        self.assertEqual(exclusions["train"]["missing_features"], 3)
        self.assertEqual(exclusions["train"]["missing_features_by_reason"],
                         {"customer_not_in_batch": 2, "no_snapshot_before_prediction": 1})
        self.assertEqual(exclusions["test"]["missing_features_by_reason"], {})

    def test_replay_features_are_refused_at_scoring(self):
        features, labels, model, model_metadata = self.trained()
        requested = features.iloc[-16:].copy().reset_index(drop=True)
        requested["availability_basis"] = "publication"
        requested.loc[5, "availability_basis"] = "replay"
        context = labels.iloc[-16:][["customer_key", "prediction_at", "expires_at"]]
        with self.assertRaisesRegex(ValueError, "replay"):
            score(requested, model, model_metadata, context)


class LabelPreparationTest(unittest.TestCase):
    def transactions(self):
        return pd.DataFrame({
            "msno": ["churn", "renew", "renew", "cancel", "other-month"],
            "transaction_date": pd.to_datetime([
                "2017-02-10", "2017-02-10", "2017-03-20", "2017-02-10", "2017-01-10"]),
            "membership_expire_date": pd.to_datetime([
                "2017-03-15", "2017-03-15", "2017-04-20", "2017-03-15", "2017-02-15"]),
            "is_cancel": [0, 0, 0, 1, 0],
        })

    def test_renewal_cancel_and_target_month_rules(self):
        labels, report = prepare_labels(self.transactions(), coverage_through=pd.Timestamp("2017-06-30"))
        by_key = labels.set_index("customer_key")
        self.assertEqual(by_key.loc["kkbox:churn", "is_churn"], 1)
        self.assertEqual(by_key.loc["kkbox:renew", "is_churn"], 0)
        # Une résiliation annulée et une expiration d'un autre mois ne sont pas éligibles.
        self.assertNotIn("kkbox:cancel", by_key.index)
        self.assertNotIn("kkbox:other-month", by_key.index)
        self.assertEqual(report["eligible_expirations"], 2)
        self.assertEqual(report["label_known"], 2)

    def test_incomplete_follow_up_gives_no_label_and_is_reported(self):
        # Couverture arrêtée au 20 mars : la fenêtre de 30 jours (14 avril) n'est pas couverte.
        labels, report = prepare_labels(self.transactions(), coverage_through=pd.Timestamp("2017-03-20"))
        self.assertTrue(labels["label_known_at"].isna().all())
        self.assertTrue(labels["is_churn"].isna().all())
        self.assertEqual(report["label_unknown_incomplete_follow_up"], 2)
        self.assertEqual(report["label_known"], 0)

    def test_renewal_cases_around_expiration(self):
        """A : renouvelé le jour de l'expiration ; B : renouvellement anticipé hors cohorte ;
        C : renouvelé dans les 30 jours ; D : aucun renouvellement."""
        transactions = pd.DataFrame({
            "msno": ["A", "A", "B", "B", "C", "C", "D"],
            "transaction_date": pd.to_datetime([
                "2017-02-28", "2017-03-31", "2017-02-28", "2017-03-15", "2017-02-28", "2017-04-10",
                "2017-02-28"]),
            "membership_expire_date": pd.to_datetime([
                "2017-03-31", "2017-04-30", "2017-03-31", "2017-04-30", "2017-03-31", "2017-05-10",
                "2017-03-31"]),
            "is_cancel": [0, 0, 0, 0, 0, 0, 0],
        })
        labels, report = prepare_labels(transactions, coverage_through=pd.Timestamp("2017-06-30"))
        by_key = labels.set_index("customer_key")
        self.assertEqual(by_key.loc["kkbox:A", "is_churn"], 0)
        self.assertNotIn("kkbox:B", by_key.index)
        self.assertEqual(by_key.loc["kkbox:C", "is_churn"], 0)
        self.assertEqual(by_key.loc["kkbox:D", "is_churn"], 1)
        self.assertEqual(report["eligible_expirations"], 3)
        expires = pd.Timestamp("2017-03-31", tz="UTC")
        self.assertTrue(labels["expires_at"].eq(expires).all())
        self.assertTrue(labels["prediction_at"].eq(expires - pd.Timedelta(days=1)).all())
        self.assertTrue(labels["label_known_at"].eq(expires + pd.Timedelta(days=30)).all())

    def test_renewal_after_window_or_cancelled_is_churn(self):
        transactions = pd.DataFrame({
            "msno": ["late", "late", "cancelled", "cancelled"],
            "transaction_date": pd.to_datetime(["2017-02-28", "2017-05-01", "2017-02-28", "2017-04-05"]),
            "membership_expire_date": pd.to_datetime(["2017-03-31", "2017-06-01", "2017-03-31", "2017-05-05"]),
            "is_cancel": [0, 0, 0, 1],
        })
        labels, _ = prepare_labels(transactions, coverage_through=pd.Timestamp("2017-06-30"))
        self.assertEqual(labels.set_index("customer_key")["is_churn"].to_dict(),
                         {"kkbox:cancelled": 1, "kkbox:late": 1})

    def test_train_labels_are_only_compared_never_used(self):
        train_labels = pd.DataFrame({"msno": ["churn", "renew"], "is_churn": [1, 1]})
        labels, report = prepare_labels(self.transactions(), train_labels=train_labels,
                                        coverage_through=pd.Timestamp("2017-06-30"))
        self.assertEqual(report["compared_with_train"], 2)
        self.assertEqual(report["agreement_with_train"], 0.5)
        # Le label calculé reste celui de la règle, pas celui de train.
        self.assertEqual(labels.set_index("customer_key").loc["kkbox:renew", "is_churn"], 0)


class TelcoAssessmentTest(unittest.TestCase):
    def test_single_quarter_export_flags_leakage_and_temporal_limits(self):
        columns = ["Gender", "Age", "Contract", "Satisfaction Score", "Churn", "Churn Reason"]
        assessment = telco_assessment(columns, rows=True, quarters=1)
        self.assertIn("Satisfaction Score", assessment.leakage_columns)
        self.assertIn("Churn", assessment.excluded_columns)
        self.assertTrue(assessment.supports_xgboost_baseline)
        self.assertFalse(assessment.supports_temporal_validation)
        self.assertFalse(assessment.supports_feast_historical)
        self.assertTrue(assessment.supports_survival)
        self.assertFalse(assessment.supports_clv)
        self.assertTrue(any("troncature à gauche" in reason for reason in assessment.reasons))
        self.assertIn("CLV impossible : Monthly Charge ou Tenure in Months absent", assessment.reasons)
        self.assertTrue(any("un seul trimestre" in reason for reason in assessment.reasons))

    def test_monthly_charge_and_tenure_support_clv(self):
        assessment = telco_assessment(["Monthly Charge", "Tenure in Months", "Churn"], rows=True, quarters=1)
        self.assertTrue(assessment.supports_clv)
        self.assertIn("CLV possible (T13) : Monthly Charge et survie T12 ; valeur synthétique", assessment.reasons)

    def test_two_quarters_lift_the_temporal_limit(self):
        assessment = telco_assessment(["Satisfaction Score", "Churn"], rows=True, quarters=2)
        self.assertTrue(assessment.supports_temporal_validation)
        self.assertFalse(assessment.supports_feast_historical)

    def test_empty_rows_cannot_support_the_baseline(self):
        assessment = telco_assessment(["Churn"], rows=False, quarters=1)
        self.assertFalse(assessment.supports_xgboost_baseline)


if __name__ == "__main__":
    unittest.main()
