"""Vérifie le protocole T11 sur des exemples datés générés en mémoire.

1. séparation temporelle train / validation / test et exclusions comptées ;
2. labels sans fenêtre de 30 jours refusés ;
3. le test final ne change ni le modèle ni le seuil ;
4. scoring éligible avec contexte d'expiration, inéligible laissé nul, SHAP local
   qui reconstitue la marge, traçabilité (dates, horizon, lot, version, origine) ;
5. choix de seuil distinct et traçable (version + empreinte) ;
6. préparation des labels KKBox (renouvellement, résiliation, suivi incomplet).
"""

import unittest

import numpy as np
import pandas as pd

from .dataset import FEATURES, FEATURE_VERSION, HORIZON_DAYS, partition
from .labels import prepare_labels
from .score import CONTRIBUTION_COLUMNS, score
from .telco import telco_assessment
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
        self.assertFalse(assessment.supports_survival_or_clv)
        self.assertTrue(any("un seul trimestre" in reason for reason in assessment.reasons))

    def test_two_quarters_lift_the_temporal_limit(self):
        assessment = telco_assessment(["Satisfaction Score", "Churn"], rows=True, quarters=2)
        self.assertTrue(assessment.supports_temporal_validation)
        self.assertFalse(assessment.supports_feast_historical)

    def test_empty_rows_cannot_support_the_baseline(self):
        assessment = telco_assessment(["Churn"], rows=False, quarters=1)
        self.assertFalse(assessment.supports_xgboost_baseline)


if __name__ == "__main__":
    unittest.main()
