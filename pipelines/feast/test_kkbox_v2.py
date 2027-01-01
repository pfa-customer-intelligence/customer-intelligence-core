"""Variables v2 : aucune fuite, même résultat qu'un recalcul ligne par ligne, mêmes valeurs que v1."""

import datetime as dt
import math
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from .duckdb_snapshots import compute_snapshots
from .feature_definitions import FEATURE_VERSION_V2, FEATURES, FEATURES_V2
from .kkbox_v2 import compute_features

COUNTERS = ["num_25", "num_50", "num_75", "num_985", "num_100"]
LOG_COLUMNS = ["msno", "date", *COUNTERS, "num_unq", "total_secs"]
TX_COLUMNS = ["msno", "payment_method_id", "payment_plan_days", "plan_list_price", "actual_amount_paid",
              "is_auto_renew", "transaction_date", "membership_expire_date", "is_cancel"]
START = dt.date(2016, 1, 1)


def day(number) -> dt.date:
    return START + dt.timedelta(days=int(number))


def dataset(seed=7, members=60):
    """Historiques irréguliers : renouvellements anticipés, tardifs, annulations, valeurs absentes, jours égaux."""
    rng = np.random.default_rng(seed)
    transactions, logs, people, requests = [], [], [], []
    for number in range(members):
        name, now = f"m{number}", int(rng.integers(0, 120))
        while now < 420 and number % 15:
            length = int(rng.choice([0, 7, 30, 30, 90]))
            price = float(rng.choice([0, 99, 149, 149, 180]))
            paid = price if rng.random() < 0.8 else float(rng.choice([0, 149]))
            expires = now + (length or 30) + int(rng.integers(-2, 3))
            transactions.append((name, int(rng.integers(30, 42)), length, price, paid, int(rng.random() < 0.7),
                                 day(now), day(expires), int(rng.random() < 0.15)))
            now = max(now, expires + int(rng.choice([-10, -1, 0, 1, 15, 29, 30, 31, 60])))
        for when in rng.choice(430, size=int(rng.integers(0, 200)), replace=False):
            logs.append((name, day(when), *(int(n) for n in rng.integers(0, 6, size=5)), int(rng.integers(0, 20)),
                         float(rng.integers(0, 40_000))))
        if number % 7:
            people.append((name, int(rng.integers(3, 10)), day(rng.integers(-900, 430))))
        requests += [(f"kkbox:{name}", day(when)) for when in rng.choice(np.arange(95, 425), size=3, replace=False)]
    frame = pd.DataFrame(requests, columns=["customer_key", "prediction_at"])
    frame["prediction_at"] = pd.to_datetime(frame["prediction_at"]).dt.tz_localize("UTC") + pd.Timedelta(hours=5)
    return (pd.DataFrame(transactions, columns=TX_COLUMNS), pd.DataFrame(logs, columns=LOG_COLUMNS),
            pd.DataFrame(people, columns=["msno", "registered_via", "registration_init_time"]), frame)


def by_hand(tx: pd.DataFrame, logs: pd.DataFrame, person, end: dt.date) -> dict:
    """Recalcul direct d'une demande, sans DuckDB : boucles et listes, pour contrôler le SQL."""
    days = lambda n: dt.timedelta(days=n)
    past = [row for row in tx.to_dict("records") if row["transaction_date"] < end]
    heard = [row for row in logs.to_dict("records") if end - days(90) <= row["date"] < end]
    empty = {name: math.nan for name in FEATURES_V2}
    if person is not None and person["registration_init_time"] < end:
        empty["days_since_registration"] = (end - person["registration_init_time"]).days
        empty["registered_via"] = person["registered_via"]
    if not past and not heard:
        return empty
    out = dict(empty)
    recent = [row for row in past if row["transaction_date"] >= end - days(30)]
    valid = [row for row in past if not row["is_cancel"]]
    cancels = [row["transaction_date"] for row in past if row["is_cancel"]]
    length = lambda row: row["payment_plan_days"] or None
    price = lambda row: None if row["plan_list_price"] == 0 and row["actual_amount_paid"] > 0 else row["plan_list_price"]
    out |= {"transaction_count_30d": len(recent), "paid_amount_30d": sum(r["actual_amount_paid"] for r in recent),
            "transaction_count_total": len(valid), "cancel_count_total": len(cancels), "churn_count_total": 0,
            "plan_change_count": 0, "price_change_count": 0, "cancelled_after_last_payment": int(bool(cancels))}
    if past:
        out["days_since_first_transaction"] = (end - min(r["transaction_date"] for r in past)).days
    if cancels:
        out["days_since_last_cancel"] = (end - max(cancels)).days
    if valid:
        last = max(r["transaction_date"] for r in valid)
        out["days_since_last_transaction"] = (end - last).days
        out["cancelled_after_last_payment"] = int(bool(cancels) and max(cancels) >= last)
        out["auto_renew_share"] = sum(r["is_auto_renew"] for r in valid) / len(valid)
        now = max(valid, key=lambda r: (r["membership_expire_date"], r["transaction_date"], r["actual_amount_paid"]))
        out |= {"plan_days": length(now), "plan_list_price": price(now), "plan_paid_amount": now["actual_amount_paid"],
                "plan_auto_renew": now["is_auto_renew"], "payment_method_id": now["payment_method_id"]}
        if price(now) is not None:
            out["plan_discount"] = price(now) - now["actual_amount_paid"]
        if length(now):
            out["plan_price_per_day"] = now["actual_amount_paid"] / length(now)
        ordered = sorted(valid, key=lambda r: (r["transaction_date"], r["membership_expire_date"], r["actual_amount_paid"]))
        for name, read in (("plan_change_count", length), ("price_change_count", price)):
            known = [read(r) for r in ordered if read(r) is not None]
            out[name] = sum(a != b for a, b in zip(known, known[1:]))
        # Départs : règle des labels rejouée la veille de chaque expiration passée.
        for expires in {r["membership_expire_date"] for r in valid}:
            before = [r["membership_expire_date"] for r in valid if r["transaction_date"] <= expires - days(1)]
            renewed = any(expires - days(1) < r["transaction_date"] <= expires + days(30)
                          and r["membership_expire_date"] > expires for r in valid)
            observed = expires + days(30) < end
            out["churn_count_total"] += bool(before and max(before) == expires and not renewed and observed)
    for size in (7, 30, 90):
        window = [r for r in heard if r["date"] >= end - days(size)]
        plays = sum(sum(r[c] for c in COUNTERS) for r in window)
        out |= {f"listening_days_{size}d": len({r["date"] for r in window}),
                f"listening_seconds_{size}d": sum(r["total_secs"] for r in window),
                f"unique_tracks_{size}d": sum(r["num_unq"] for r in window),
                f"completed_share_{size}d": sum(r["num_100"] for r in window) / plays if plays else math.nan}
    earlier = [r for r in heard if end - days(60) <= r["date"] < end - days(30)]
    now_seconds, old_seconds = out["listening_seconds_30d"], sum(r["total_secs"] for r in earlier)
    out["listening_days_change"] = out["listening_days_30d"] - len(earlier)
    if heard:
        out["days_since_last_listening"] = (end - max(r["date"] for r in heard)).days
    if now_seconds + old_seconds:
        out["listening_seconds_change"] = (now_seconds - old_seconds) / (now_seconds + old_seconds)
    return {name: math.nan if value is None else value for name, value in out.items()}


class KkboxV2Test(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.transactions, self.logs, self.members, self.requests = dataset()

    def compute(self, transactions=None, logs=None, members=None, requests=None, name="v2", **options):
        folder = self.root / name
        (folder / "logs").mkdir(parents=True)
        pick = lambda given, default: default if given is None else given
        logs = pick(logs, self.logs)
        pick(transactions, self.transactions).to_parquet(folder / "tx.parquet", index=False)
        pick(members, self.members).to_parquet(folder / "members.parquet", index=False)
        pick(requests, self.requests).to_parquet(folder / "requests.parquet", index=False)
        for month in pd.period_range("2015-10", "2017-12", freq="M").astype(str):
            logs[logs["date"].map(lambda d: f"{d:%Y-%m}") == month].to_parquet(folder / "logs" / f"{month}.parquet", index=False)
        compute_features(folder / "requests.parquet", folder / "tx.parquet", folder / "members.parquet", folder / "logs",
                         "essai", folder / "out.parquet", memory_limit="400MB", threads=2, **options)
        return pd.read_parquet(folder / "out.parquet")

    def test_rows_after_prediction_change_nothing(self):
        """Contrôle bloquant : des lignes datées du jour de la demande ou d'après ne changent aucune variable."""
        before = self.compute(name="avant")
        rng = np.random.default_rng(1)
        transactions, logs, members = [self.transactions], [self.logs], self.members.copy()
        for key, at in self.requests.itertuples(index=False):
            # Une seule demande par membre ici : tout ce qui suit est postérieur à toutes ses demandes.
            latest = self.requests.loc[self.requests["customer_key"] == key, "prediction_at"].max().date()
            if at.date() != latest:
                continue
            msno = key.removeprefix("kkbox:")
            for shift in (0, 1, 20, 45):
                when = latest + dt.timedelta(days=shift)
                transactions.append(pd.DataFrame([(msno, 3, 400, 1999.0, 1.0, int(rng.integers(2)), when,
                                                   when + dt.timedelta(days=900), int(rng.integers(2)))], columns=TX_COLUMNS))
                logs.append(pd.DataFrame([(msno, when, 50, 50, 50, 50, 999, 999, 80_000.0)], columns=LOG_COLUMNS))
        # Une inscription postérieure à toutes les demandes est une information future.
        known = set(members["msno"])
        late = pd.DataFrame([(f"m{n}", 9, day(600)) for n in range(60) if f"m{n}" not in known], columns=members.columns)
        after = self.compute(pd.concat(transactions), pd.concat(logs), pd.concat([members, late]), name="apres")
        self.assertGreater(len(late), 0)
        pd.testing.assert_frame_equal(before, after, check_exact=True)

    def test_each_request_ignores_its_own_future(self):
        """Une demande donne les mêmes valeurs quand l'historique est coupé à son propre jour."""
        whole = self.compute(name="tout").set_index(["customer_key", "prediction_at"])
        for index, (key, at) in enumerate(self.requests.sample(12, random_state=3).itertuples(index=False)):
            end = at.date()
            cut = self.compute(self.transactions[self.transactions["transaction_date"] < end], self.logs[self.logs["date"] < end],
                               self.members[self.members["registration_init_time"] < end],
                               self.requests[(self.requests["customer_key"] == key) & (self.requests["prediction_at"] == at)],
                               name=f"coupe-{index}")
            np.testing.assert_array_equal(cut[list(FEATURES_V2)].to_numpy()[0], whole.loc[(key, at), list(FEATURES_V2)].to_numpy(float))

    def test_same_values_as_row_by_row_calculation(self):
        got = self.compute().set_index(["customer_key", "prediction_at"])
        people = self.members.set_index("msno").to_dict("index")
        for key, at in self.requests.itertuples(index=False):
            msno = key.removeprefix("kkbox:")
            expected = by_hand(self.transactions[self.transactions["msno"] == msno], self.logs[self.logs["msno"] == msno],
                               people.get(msno), at.date())
            for name in FEATURES_V2:
                np.testing.assert_allclose(got.loc[(key, at), name], expected[name], rtol=1e-9, err_msg=f"{key} {at} {name}")
        # Le jeu aléatoire couvre bien les cas délicats.
        self.assertGreater(got["churn_count_total"].max(), 1)
        for name in ("plan_days", "plan_list_price", "days_since_last_cancel", "registered_via", "completed_share_7d"):
            self.assertTrue(got[name].isna().any() and got[name].notna().any(), name)

    def test_v1_features_are_unchanged(self):
        got = self.compute(name="v2")
        folder = self.root / "v2"
        for path in (folder / "logs").iterdir():  # v1 lit le dossier entier : pas de mois vide
            if pd.read_parquet(path).empty:
                path.unlink()
        compute_snapshots(folder / "requests.parquet", folder / "tx.parquet", folder / "logs", "essai", folder / "v1.parquet",
                          memory_limit="400MB", threads=2)
        v1 = pd.read_parquet(folder / "v1.parquet")
        v1["day"] = v1["observed_through"].dt.date
        got = got[got["batch_id"].notna()].assign(day=lambda f: f["prediction_at"].dt.date)
        both = got.merge(v1, on=["customer_key", "day"], suffixes=("", "_v1"))
        self.assertEqual(len(both), len(got))
        for name in FEATURES:
            np.testing.assert_array_equal(both[name], both[f"{name}_v1"])

    def test_member_groups_give_the_same_values(self):
        """Un grand nombre de demandes est traité par groupes de membres, sans changer les valeurs."""
        whole, groups = self.compute(name="entier"), self.compute(name="groupes", max_requests=len(self.requests) // 3)
        pd.testing.assert_frame_equal(whole, groups, check_exact=False, rtol=1e-12)

    def test_past_departure_waits_for_its_thirty_days(self):
        expires = dt.date(2016, 6, 1)
        transactions = pd.DataFrame([("a", 41, 30, 149.0, 149.0, 1, dt.date(2016, 5, 2), expires, 0)], columns=TX_COLUMNS)
        dates = [expires + dt.timedelta(days=shift) for shift in (29, 30, 31, 32)]
        requests = pd.DataFrame({"customer_key": "kkbox:a", "prediction_at": pd.to_datetime(dates).tz_localize("UTC")})
        got = self.compute(transactions, requests=requests).sort_values("prediction_at")
        # Le 30e jour n'est entièrement observé que le lendemain.
        self.assertEqual(got["churn_count_total"].tolist(), [0, 0, 1, 1])

    def test_invalid_inputs_are_refused(self):
        with self.assertRaises(ValueError):
            self.compute(requests=self.requests.assign(customer_key="telco:1"), name="cle")
        with self.assertRaises(ValueError):
            self.compute(requests=pd.concat([self.requests, self.requests]), name="double")
        early = self.requests.assign(prediction_at=self.requests["prediction_at"] - pd.Timedelta(days=500))
        with self.assertRaisesRegex(ValueError, "absents"):
            self.compute(requests=early, name="mois")

    def test_feast_returns_the_same_values(self):
        from feast import FeatureStore
        from feast.repo_config import RepoConfig

        from .feature_definitions import definitions

        got = self.compute()
        served = got[got["batch_id"].notna()]
        columns = ["customer_key", "observed_through", "available_at", "batch_id", "feature_version", *FEATURES_V2]
        path = self.root / "snapshots.parquet"
        served[columns].to_parquet(path, index=False)
        objects = definitions(path, ("observed_through",), FEATURE_VERSION_V2)
        store = FeatureStore(config=RepoConfig(project="t37", provider="local", registry=str(self.root / "registry.db"),
                                               offline_store={"type": "file"}, online_store=None))
        store.apply(list(objects))
        entities = served[["customer_key", "prediction_at"]].rename(columns={"prediction_at": "event_timestamp"})
        found = store.get_historical_features(entity_df=entities, features=objects[2]).to_df()
        merged = served.merge(found, left_on=["customer_key", "prediction_at"], right_on=["customer_key", "event_timestamp"],
                              suffixes=("", "_feast"))
        self.assertEqual(len(merged), len(served))
        for name in FEATURES_V2:
            np.testing.assert_array_equal(merged[name], merged[f"{name}_feast"], err_msg=name)


if __name__ == "__main__":
    unittest.main()
