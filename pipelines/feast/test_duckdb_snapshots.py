"""Snapshots DuckDB : même résultat que ``gold.read_gold`` en rejeu, sur un petit jeu aléatoire.

La comparaison exige ``T10_POSTGRES_DSN`` (rôle autorisé à créer une base) ; les autres tests, non.
"""

import datetime as dt
import tempfile
import unittest
import uuid
from pathlib import Path

import numpy as np
import pandas as pd

from .duckdb_snapshots import compute_snapshots
from .extract import extract
from .feature_definitions import FEATURES
from .test_gold import ADMIN_DSN, PACKAGE_SCHEMA, _insert_logs, _insert_transactions

BATCH = "kkbox-petit"


def small_dataset(seed=42):
    """40 membres, activité et demandes de janvier à mars 2017 ; bornes de fenêtre incluses."""
    rng = np.random.default_rng(seed)
    start = dt.date(2017, 1, 1)
    day = lambda n: start + dt.timedelta(days=int(n))
    transactions = [(f"kkbox:m{rng.integers(30)}", float(rng.integers(0, 200)), day(rng.integers(90)))
                    for _ in range(200)]
    logs = [(f"kkbox:m{rng.integers(10, 38)}", day(rng.integers(90)), float(rng.integers(1, 80_000)))
            for _ in range(600)]
    requests = {(f"kkbox:m{rng.integers(40)}", day(rng.integers(20, 95))) for _ in range(150)}
    # Bornes : le 30e jour avant la demande compte, le jour de la demande ne compte pas.
    transactions += [("kkbox:borne", 1.0, dt.date(2017, 2, 1)), ("kkbox:borne", 10.0, dt.date(2017, 3, 3)),
                     ("kkbox:borne", 100.0, dt.date(2017, 1, 31))]
    logs += [("kkbox:borne", dt.date(2017, 2, 1), 5.0), ("kkbox:borne", dt.date(2017, 3, 3), 50.0)]
    requests |= {("kkbox:borne", dt.date(2017, 3, 3)), ("kkbox:absent", dt.date(2017, 3, 3))}
    frame = pd.DataFrame(sorted(requests), columns=["customer_key", "prediction_at"])
    # Une heure quelconque du jour : la fenêtre s'arrête au début du jour.
    frame["prediction_at"] = pd.to_datetime(frame["prediction_at"]).dt.tz_localize("UTC") + pd.Timedelta(hours=7)
    return transactions, logs, frame


class DuckdbSnapshotsTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.transactions, self.logs, self.requests = small_dataset()
        msno = lambda key: key.removeprefix("kkbox:")
        pd.DataFrame([(msno(k), a, pd.Timestamp(d)) for k, a, d in self.transactions],
                     columns=["msno", "actual_amount_paid", "transaction_date"]).to_parquet(self.root / "tx.parquet")
        logs = pd.DataFrame([(msno(k), pd.Timestamp(d), s) for k, d, s in self.logs],
                            columns=["msno", "date", "total_secs"])
        (self.root / "logs").mkdir()
        for month, part in logs.groupby(logs["date"].dt.strftime("%Y-%m")):
            part.to_parquet(self.root / "logs" / f"{month}.parquet", index=False)
        self.requests.to_parquet(self.root / "requests.parquet", index=False)

    def snapshots(self, batch=BATCH, name="snapshots.parquet"):
        compute_snapshots(self.root / "requests.parquet", self.root / "tx.parquet", self.root / "logs", batch,
                          self.root / name, memory_limit="300MB", threads=2)
        return pd.read_parquet(self.root / name)

    def test_window_bounds_and_absent_member(self):
        frame = self.snapshots().set_index("customer_key")
        self.assertEqual(frame.loc["kkbox:borne", list(FEATURES)].tolist(), [1.0, 1.0, 1.0, 5.0])
        self.assertNotIn("kkbox:absent", frame.index)

    def test_invalid_inputs_are_refused(self):
        with self.assertRaises(ValueError):
            self.snapshots(batch=" ", name="a.parquet")
        self.requests.assign(customer_key="telco:1").to_parquet(self.root / "requests.parquet", index=False)
        with self.assertRaises(ValueError):
            self.snapshots(name="b.parquet")

    @unittest.skipUnless(ADMIN_DSN, "PostgreSQL réel requis : définir T10_POSTGRES_DSN")
    def test_same_result_as_gold_replay(self):
        import psycopg
        from psycopg.conninfo import make_conninfo
        from psycopg.rows import dict_row

        from .gold import read_gold

        name = f"t33_{uuid.uuid4().hex[:12]}"
        with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            admin.execute(f'CREATE DATABASE "{name}"')
        try:
            dsn = make_conninfo(ADMIN_DSN, dbname=name)
            with psycopg.connect(dsn) as connection:
                connection.execute(PACKAGE_SCHEMA)
                connection.execute("INSERT INTO publish.published_batch VALUES ('kkbox', %s, 1, now())", (BATCH,))
                _insert_transactions(connection, 1, self.transactions)
                _insert_logs(connection, 1, self.logs)
            with psycopg.connect(dsn, row_factory=dict_row) as connection:
                gold = read_gold(self.requests, connection, availability="replay")
        finally:
            with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
                admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')
        duck = self.snapshots()
        order = ["customer_key", "available_at"]
        columns = [*order, "observed_through", "batch_id", "feature_version", *FEATURES]
        times = {column: "datetime64[ns, UTC]" for column in ("available_at", "observed_through")}
        ordered = lambda frame: frame.astype(times).sort_values(order).reset_index(drop=True)[columns]
        pd.testing.assert_frame_equal(ordered(duck), ordered(gold.snapshots), rtol=1e-12)
        self.assertGreater(len(duck), 100)
        self.assertIn("kkbox:absent", set(gold.absent["customer_key"]))
        # Même table de variables après l'extraction, demandes sans snapshot comprises.
        pd.testing.assert_frame_equal(extract(self.requests, duck)[list(FEATURES)],
                                      extract(self.requests, gold.snapshots)[list(FEATURES)], rtol=1e-12)


if __name__ == "__main__":
    unittest.main()
