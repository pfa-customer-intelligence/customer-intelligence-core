"""Tests de régression de l'extraction Feast KKBox (T10).

Les tests unitaires ci-dessous tournent toujours, sans base ni données réelles.
Ils vérifient le contrat de datation et de fraîcheur de l'extraction :

1. une publication plus récente arrivée après la date de prédiction ne change pas le
   snapshot servi à cette date historique ;
2. un backfill tardif conserve sa date de disponibilité réelle et n'est jamais
   utilisé pour une date de prédiction antérieure ;
3. une observation ancienne publiée récemment est reconnue : la fraîcheur
   d'observation (``prediction_at - observed_through``) est distincte de la fraîcheur
   de publication (``available_at - observed_through``, ``published_at - observation_end``) ;
4. deux instants distincts qui tombent au même instant PostgreSQL (microseconde)
   sont détectés comme une collision avant toute requête ;
5. ``observed_through <= available_at <= prediction_at`` est contrôlé, le fuseau
   unique est UTC à la microseconde, et la sortie respecte le contrat (une ligne par
   demande, clés sources, variables nulles si indisponibles) ;
6. ``availability_basis`` est renseigné pour une demande servie et nul sinon, une
   demande listée comme absente du lot reçoit ``customer_not_in_batch``, et le chemin
   Feast rend la même chose que le chemin politique, y compris pour des snapshots
   rejoués sans ``published_at`` ni ``observation_end``.

Le test PostgreSQL (``PostgresGoldTest``) vérifie l'adaptateur Gold réel contre une
base PostgreSQL : il est ignoré sans ``T10_POSTGRES_DSN``.
"""

import sys
import unittest
from unittest import mock

import pandas as pd

from .contract import FreshnessPolicy, to_contract_time
from .extract import extract, extract_feast, main
from .feature_definitions import FEATURES, FEATURE_VERSION

#: Politique des tests : bornes larges et explicites, pour ne dépendre que de la règle testée.
OPEN = FreshnessPolicy(max_snapshot_age="P10D", max_observation_lag="P2D",
                       publish_lag_tolerance="P30D")


def to_utc(value):
    """Accepte un timestamp avec fuseau tel quel, ou une chaîne ISO 8601 lue en UTC."""
    stamp = pd.Timestamp(value)
    return stamp if stamp.tzinfo is not None else stamp.tz_localize("UTC")


def snapshot(customer_key, observed_through, available_at, batch_id, value, **extra):
    record = {
        "customer_key": customer_key,
        "observed_through": to_utc(observed_through),
        "available_at": to_utc(available_at),
        "batch_id": batch_id,
        "feature_version": FEATURE_VERSION,
    }
    for feature in FEATURES:
        record[feature] = float(value)
    record.update({name: to_utc(value) if value is not None else pd.NaT
                   for name, value in extra.items()})
    return record


def snapshots_frame(records):
    frame = pd.DataFrame(records, columns=[*["customer_key", "observed_through", "available_at",
                                              "batch_id", "feature_version", *FEATURES],
                                            "observation_end", "published_at"])
    for name in ("observed_through", "available_at", "observation_end", "published_at"):
        frame[name] = pd.to_datetime(frame[name], utc=True)
    for name in FEATURES:
        frame[name] = frame[name].astype("float64")
    return frame


def requests_frame(rows):
    return pd.DataFrame({
        "customer_key": [row[0] for row in rows],
        "prediction_at": pd.to_datetime([row[1] for row in rows], utc=True),
    })


def dated_snapshots():
    """Snapshots du membre « membre » à trois lots, et un membre inconnu demandé."""
    return snapshots_frame([
        # lot A : février complet, disponible le 1er mars, publié le 1er mars.
        snapshot("kkbox:membre", "2017-02-28", "2017-03-01", "kkbox-a", 3.0,
                 observation_end="2017-03-01", published_at="2017-03-01"),
        # lot B : backfill tardif d'une observation ancienne (disponible le 20 mars).
        snapshot("kkbox:membre", "2017-02-28", "2017-03-20", "kkbox-backfill", 40.0,
                 observation_end="2017-03-01", published_at="2017-03-20"),
        # lot C : « futur » pour une demande du 2 mars (disponible le 3 mars).
        snapshot("kkbox:membre", "2017-03-02", "2017-03-03", "kkbox-c", 900.0,
                 observation_end="2017-03-03", published_at="2017-03-03"),
    ])


class FeastContractTest(unittest.TestCase):
    def test_historical_request_ignores_newer_publication_after_prediction(self):
        # Demande du 1er mars 12:00 : seul le lot A est publié à cette date.
        requests = requests_frame([("kkbox:membre", "2017-03-01T12:00Z"),
                                   ("kkbox:membre", "2017-03-06T12:00Z")])
        frames = dated_snapshots()
        result = extract(requests, frames, OPEN)
        self.assertEqual(result.loc[0, "transaction_count_30d"], 3.0)
        self.assertEqual(result.loc[0, "batch_id"], "kkbox-a")
        # À la date plus récente, le lot C est disponible et plus récent : il prime.
        self.assertEqual(result.loc[1, "transaction_count_30d"], 900.0)
        self.assertEqual(result.loc[1, "batch_id"], "kkbox-c")
        self.assertEqual(result["customer_key"].tolist(), ["kkbox:membre", "kkbox:membre"])

    def test_late_backfill_keeps_its_real_availability_and_is_never_used_earlier(self):
        frames = dated_snapshots()
        requests = requests_frame([("kkbox:membre", "2017-03-10T00:00Z"),
                                   ("kkbox:membre", "2017-03-20T00:00Z")])
        result = extract(requests, frames, FreshnessPolicy(max_snapshot_age="P30D", max_observation_lag="P30D"))
        # Au 10 mars, le backfill (disponible le 20 mars) n'est pas encore connu : le lot C,
        # daté du 2 mars et disponible le 3, reste le plus récent utilisable.
        self.assertEqual(result.loc[0, "batch_id"], "kkbox-c")
        # Le jour de sa disponibilité, le backfill est utilisable, avec sa date réelle.
        self.assertEqual(result.loc[1, "batch_id"], "kkbox-backfill")
        self.assertEqual(result.loc[1, "available_at"], pd.Timestamp("2017-03-20", tz="UTC"))
        # Sa date de disponibilité réelle reste le 20 mars : jamais antérieure.
        self.assertGreater(result.loc[1, "available_at"], pd.Timestamp("2017-03-19T23:59:59.999999", tz="UTC"))

    def test_old_observation_published_recently_is_reported_distinctly(self):
        frames = dated_snapshots()
        # Le backfill est disponible le 20 mars, mais son observation s'arrête le 28 février.
        requests = requests_frame([("kkbox:membre", "2017-03-25T00:00Z")])
        generous = FreshnessPolicy(max_snapshot_age="P60D", max_observation_lag="P60D")
        result = extract(requests, frames, generous)
        self.assertEqual(result.loc[0, "batch_id"], "kkbox-backfill")
        # La fraîcheur d'observation se lit sur observed_through : 25 jours ici.
        age = result.loc[0, "prediction_at"] - result.loc[0, "observed_through"]
        self.assertEqual(age, pd.Timedelta(days=25))
        # Le délai de publication (observation_end -> published_at = 19 jours) est distinct.
        publish_lag = result.loc[0, "published_at"] - result.loc[0, "observation_end"]
        self.assertEqual(publish_lag, pd.Timedelta(days=19))
        # Avec une politique stricte sur l'âge, ce backfill est refusé.
        strict = extract(requests, frames, FreshnessPolicy(max_snapshot_age="P10D", max_observation_lag="P60D"))
        self.assertTrue(strict.loc[0, list(FEATURES)].isna().all())
        self.assertIn("stale_snapshot", strict.loc[0, "unavailable_reason"])

    def test_stale_snapshot_is_refused_by_the_configurable_freshness_policy(self):
        frames = dated_snapshots()
        requests = requests_frame([("kkbox:membre", "2017-03-08T00:00Z")])
        strict = FreshnessPolicy(max_snapshot_age="P2D", max_observation_lag="P30D")
        result = extract(requests, frames, strict)
        # Le lot C a une fin d'observation au 2 mars : 6 jours d'âge, refusé par la politique.
        self.assertTrue(result.loc[0, list(FEATURES)].isna().all())
        self.assertIn("stale_snapshot", result.loc[0, "unavailable_reason"])
        lenient = FreshnessPolicy(max_snapshot_age="P10D", max_observation_lag="P30D")
        result = extract(requests, frames, lenient)
        self.assertEqual(result.loc[0, "batch_id"], "kkbox-c")

    def test_late_publication_is_refused_by_publication_freshness(self):
        frames = dated_snapshots()
        requests = requests_frame([("kkbox:membre", "2017-06-01T00:00Z")])
        # Lot publié le 1er mai pour une observation finie le 1er mars : 61 jours de retard.
        frames.loc[0, "published_at"] = pd.Timestamp("2017-05-01", tz="UTC")
        frames.loc[0, "available_at"] = pd.Timestamp("2017-05-01", tz="UTC")
        result = extract(requests, frames, FreshnessPolicy(max_snapshot_age="P365D", max_observation_lag="P365D"))
        self.assertTrue(result.loc[0, list(FEATURES)].isna().all())
        self.assertIn("late_publication", result.loc[0, "unavailable_reason"])

    def test_observation_lag_between_end_and_availability_is_bounded(self):
        frames = dated_snapshots()
        # Le backfill est disponible le 20 mars pour une observation finie le 1er mars : 19 jours.
        requests = requests_frame([("kkbox:membre", "2017-03-25T00:00Z")])
        result = extract(requests, frames, FreshnessPolicy(max_snapshot_age="P60D", max_observation_lag="P10D"))
        self.assertTrue(result.loc[0, list(FEATURES)].isna().all())
        self.assertIn("observation_lag", result.loc[0, "unavailable_reason"])

    def test_timestamps_that_collapse_at_postgres_precision_are_detected(self):
        base = pd.Timestamp("2017-03-01T00:00:00.123456", tz="UTC")
        later = base + pd.Timedelta(microseconds=1)
        self.assertNotEqual(base, later)
        # Deux snapshots de la même clé à deux instants distincts : pas de collision.
        frames = snapshots_frame([
            snapshot("kkbox:membre", "2017-02-28", base, "a", 1.0),
            snapshot("kkbox:membre", "2017-03-01", later, "b", 2.0),
        ])
        requests = requests_frame([("kkbox:membre", "2017-03-02T00:00Z")])
        result = extract(requests, frames, OPEN)
        self.assertEqual(result.loc[0, "batch_id"], "b")
        # Deux snapshots au même instant à la microseconde près : collision refusée avant requête.
        colliding = snapshots_frame([
            snapshot("kkbox:membre", "2017-02-28", base, "a", 1.0),
            snapshot("kkbox:membre", "2017-03-01", base, "b", 2.0),
        ])
        with self.assertRaisesRegex(ValueError, "Collision de snapshots"):
            extract(requests, colliding, OPEN)
        # Deux demandes pour la même clé au même instant : collision refusée.
        duplicate = requests_frame([("kkbox:membre", base), ("kkbox:membre", base)])
        with self.assertRaisesRegex(ValueError, "Collision de demandes"):
            extract(duplicate, frames, OPEN)

    def test_sub_microsecond_instants_are_refused_not_truncated(self):
        value = pd.Series([pd.Timestamp("2017-03-01T00:00:00.1234567", tz="UTC")])
        with self.assertRaisesRegex(ValueError, "microseconde"):
            to_contract_time(value)
        good = pd.Series([pd.Timestamp("2017-03-01T00:00:00.123456", tz="UTC")])
        self.assertEqual(to_contract_time(good).iloc[0], good.iloc[0])

    def test_timezone_is_utc_and_validation_rejects_bad_relationship(self):
        requests = requests_frame([("kkbox:membre", "2017-03-01T12:00Z")])
        frames = dated_snapshots()
        # Un snapshot disponible avant la fin de son observation est refusé.
        broken = frames.copy()
        broken.loc[0, "observed_through"] = pd.Timestamp("2017-03-05", tz="UTC")
        with self.assertRaisesRegex(ValueError, "fin de son observation"):
            extract(requests, broken, OPEN)
        # Un snapshot disponible avant la publication de son lot est refusé.
        early = frames.copy()
        early.loc[0, "published_at"] = pd.Timestamp("2017-03-05", tz="UTC")
        with self.assertRaisesRegex(ValueError, "publication de son lot"):
            extract(requests, early, OPEN)
        # Une clé d'une autre source est refusée.
        other = requests_frame([("telco:membre", "2017-03-01T12:00Z")])
        with self.assertRaisesRegex(ValueError, "KKBox"):
            extract(other, frames, OPEN)
        # Un snapshot sans fuseau est refusé.
        naive = frames.copy()
        naive["available_at"] = naive["available_at"].dt.tz_localize(None)
        with self.assertRaisesRegex(ValueError, "fuseau"):
            extract(requests, naive, OPEN)
        # Le fuseau de sortie est UTC, à la précision PostgreSQL.
        result = extract(requests, frames, OPEN)
        for column in ("observed_through", "available_at", "observation_end", "published_at"):
            self.assertIsInstance(result[column].dtype, pd.DatetimeTZDtype)
            self.assertEqual(str(result[column].dtype.tz), "UTC")

    def test_output_contract_one_row_per_request_with_nulls_when_unavailable(self):
        requests = requests_frame([("kkbox:membre", "2017-03-01T12:00Z"),
                                   ("kkbox:inconnu", "2017-03-01T12:00Z"),
                                   ("kkbox:membre", "2017-03-06T12:00Z")])
        frames = dated_snapshots()
        result = extract(requests, frames, OPEN)
        self.assertEqual(len(result), 3)
        self.assertEqual(result["customer_key"].tolist(), requests["customer_key"].tolist())
        self.assertEqual(result["prediction_at"].tolist(), requests["prediction_at"].tolist())
        self.assertTrue(result["feature_version"].eq(FEATURE_VERSION).all())
        unknown = result.iloc[1]
        self.assertTrue(pd.isna(unknown[list(FEATURES)]).all())
        self.assertIsNone(unknown["batch_id"])
        self.assertEqual(unknown["unavailable_reason"], "no_snapshot_before_prediction")
        served = result.iloc[0]
        self.assertTrue(pd.isna(served["unavailable_reason"]))
        self.assertEqual(served["observed_through"], pd.Timestamp("2017-02-28", tz="UTC"))
        self.assertEqual(served["available_at"], pd.Timestamp("2017-03-01", tz="UTC"))

    def test_empty_snapshots_keep_requests_and_nulls(self):
        requests = requests_frame([("kkbox:membre", "2017-03-01T12:00Z")])
        result = extract(requests, snapshots_frame([]), OPEN)
        self.assertEqual(len(result), 1)
        self.assertTrue(result[list(FEATURES)].isna().all().all())
        self.assertIsNotNone(result["unavailable_reason"].iloc[0])

    def test_feast_path_and_policy_path_agree(self):
        requests = requests_frame([("kkbox:membre", "2017-03-01T12:00Z"),
                                   ("kkbox:inconnu", "2017-03-01T12:00Z"),
                                   ("kkbox:membre", "2017-03-06T12:00Z")])
        frames = dated_snapshots()
        direct = extract(requests, frames, OPEN)
        through_feast = extract_feast(requests, frames, OPEN)
        self.assertEqual(direct["customer_key"].tolist(), through_feast["customer_key"].tolist())
        self.assertEqual(direct["batch_id"].tolist(), through_feast["batch_id"].tolist())
        self.assertEqual(direct["unavailable_reason"].tolist(), through_feast["unavailable_reason"].tolist())
        self.assertEqual(direct["availability_basis"].tolist(), through_feast["availability_basis"].tolist())
        for column in FEATURES:
            pd.testing.assert_series_equal(direct[column], through_feast[column])


    def test_availability_basis_is_set_for_served_requests_only(self):
        requests = requests_frame([("kkbox:membre", "2017-03-01T12:00Z"),
                                   ("kkbox:inconnu", "2017-03-01T12:00Z")])
        result = extract(requests, dated_snapshots(), OPEN)
        self.assertEqual(result.loc[0, "availability_basis"], "snapshot")
        self.assertIsNone(result.loc[1, "availability_basis"])
        columns = result.columns.tolist()
        self.assertEqual(columns.index("availability_basis"), columns.index("feature_version") + 1)
        replay = extract(requests, dated_snapshots(), OPEN, availability_basis="replay")
        self.assertEqual(replay.loc[0, "availability_basis"], "replay")
        with self.assertRaisesRegex(ValueError, "availability_basis"):
            extract(requests, dated_snapshots(), OPEN, availability_basis="latest")

    def test_absent_requests_get_customer_not_in_batch(self):
        requests = requests_frame([("kkbox:inconnu", "2017-03-01T12:00Z"),
                                   ("kkbox:inconnu", "2017-03-02T12:00Z"),
                                   ("kkbox:membre", "2017-03-01T12:00Z")])
        # Seule la première demande est déclarée absente ; la seconde reste sans snapshot.
        absent = requests.iloc[:1].copy()
        result = extract(requests, dated_snapshots(), OPEN, absent=absent)
        self.assertEqual(result.loc[0, "unavailable_reason"], "customer_not_in_batch")
        self.assertTrue(result.loc[0, list(FEATURES)].isna().all())
        self.assertEqual(result.loc[1, "unavailable_reason"], "no_snapshot_before_prediction")
        self.assertTrue(pd.isna(result.loc[2, "unavailable_reason"]))
        # Sans snapshot du tout, le motif d'absence s'applique aussi.
        empty = extract(requests.iloc[:1], snapshots_frame([]), OPEN, absent=absent)
        self.assertEqual(empty.loc[0, "unavailable_reason"], "customer_not_in_batch")

    def test_feast_path_matches_policy_path_for_replayed_snapshots(self):
        # Snapshots rejoués : available_at = observed_through, sans colonnes de publication.
        frames = dated_snapshots().drop(columns=["observation_end", "published_at"]).iloc[[0, 2]]
        frames["available_at"] = frames["observed_through"]
        requests = requests_frame([("kkbox:membre", "2017-03-01T12:00Z"),
                                   ("kkbox:inconnu", "2017-03-01T12:00Z"),
                                   ("kkbox:membre", "2017-03-06T12:00Z")])
        absent = requests.iloc[[1]].copy()
        context = {"availability_basis": "replay", "absent": absent}
        direct = extract(requests, frames, OPEN, **context)
        through_feast = extract_feast(requests, frames, OPEN, **context)
        pd.testing.assert_frame_equal(direct, through_feast)
        self.assertEqual(direct["batch_id"].tolist(), ["kkbox-a", None, "kkbox-c"])
        self.assertEqual(direct["availability_basis"].tolist(), ["replay", None, "replay"])
        self.assertEqual(direct.loc[1, "unavailable_reason"], "customer_not_in_batch")
        self.assertTrue(direct["published_at"].isna().all())

    def test_availability_option_requires_gold(self):
        argv = ["extract", "--snapshots", "s.parquet", "--requests", "r.parquet",
                "--output", "/nonexistent/out.parquet", "--availability", "replay"]
        with mock.patch.object(sys, "argv", argv), mock.patch("sys.stderr"):
            with self.assertRaises(SystemExit):
                main()


if __name__ == "__main__":
    unittest.main()
