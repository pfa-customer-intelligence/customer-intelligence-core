"""Tests de l'import T06.

Les tests sans base tournent toujours. Les tests qui démontrent le critère de la fiche (« importer
deux fois le même lot ne double pas les données ; les erreurs sont consultables ») ont besoin d'un
PostgreSQL : ils ne s'exécutent que si T06_POSTGRES_ADMIN_DSN est défini (rôle autorisé à créer une
base). Chaque exécution crée sa propre base temporaire et la supprime à la fin.

    T06_POSTGRES_ADMIN_DSN="host=localhost user=postgres password=... dbname=postgres" \
        python -m unittest discover -s pipelines/ingestion -v
"""

import datetime as dt
import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

import psycopg
import pyarrow as pa
import pyarrow.parquet as pq
from psycopg.conninfo import conninfo_to_dict, make_conninfo

import importer
from contract import check_schema, load_contract, row_violations, snake
from importer import ImportBlocked, ImportConflict, input_fingerprint, run_import
from objectstore import BatchStoreError, LocalStore, MinioStore, select_batch_files

ADMIN_DSN = os.getenv("T06_POSTGRES_ADMIN_DSN")
DAY = dt.date(2019, 1, 1)


# --- fabrication de lots synthétiques (aucune donnée réelle) ---------------------------------

def parquet_bytes(table):
    buffer = io.BytesIO()
    pq.write_table(table, buffer)
    return buffer.getvalue()


def bank_customers(ids=(1, 2, 3)):
    return pa.table({
        "source": ["bank"] * len(ids),
        "customer_id": [f"bank:ttrs:{i}" for i in ids],
        "source_customer_id": pa.array(ids, pa.int64()),
    })


def bank_transactions(rows=((1, 1), (2, 1), (3, 2)), source="bank"):
    """rows = (numéro de ligne, client). `source` permet de fabriquer une faute de périmètre."""
    n = len(rows)
    return pa.table({
        "source": [source] * n,
        "data_origin": ["observed"] * n,
        "is_simulated": [False] * n,
        "transaction_id": [f"ttrs:abc:{row}" for row, _ in rows],
        "source_row_number": pa.array([row for row, _ in rows], pa.int64()),
        "customer_id": [f"bank:ttrs:{c}" for _, c in rows],
        "transaction_date": pa.array([DAY] * n, pa.date32()),
        "amount_raw": pa.array([100] * n, pa.int64()),
        "currency": pa.array([None] * n, pa.string()),
        "account_type_code": pa.array([1] * n, pa.int16()),
        "transaction_type_code": pa.array([2] * n, pa.int16()),
        "merchant_type_code": pa.array([3] * n, pa.int16()),
        "merchant_group_code": pa.array([4] * n, pa.int32()),
        "merchant_category_code": pa.array([5] * n, pa.int16()),
    })


def deposit(root, source, batch, role, name, content, origin="observed", layer="silver"):
    digest = hashlib.sha256(content).hexdigest()
    path = Path(root) / layer / source / batch / origin / role / digest / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return digest


def deposit_bank(root, batch, customers=None, transactions=None, manifest=True, manifest_patch=None):
    files = {
        "bank_customers.parquet": parquet_bytes(customers if customers is not None else bank_customers()),
        "bank_transactions.parquet": parquet_bytes(transactions if transactions is not None else bank_transactions()),
    }
    exports = {}
    for name, content in files.items():
        deposit(root, "bank", batch, "data", name, content)
        exports[name] = {"sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}
    if manifest:
        report = {"source": "bank", "exports": exports}
        if manifest_patch:
            report["exports"]["bank_transactions.parquet"]["bytes"] += manifest_patch
        deposit(root, "bank", batch, "provenance", "quality.json", json.dumps(report).encode())


def telco_table(ids):
    from contract import load_contract as lc
    table = lc("telco").tables["telco_clean"]
    types = {"string": pa.string(), "integer": pa.int64(), "number": pa.float64()}
    data = {}
    for name, column in table.columns.items():
        if name == "Customer ID":
            data[name] = pa.array(ids, pa.string())
        elif name == "source":
            data[name] = pa.array(["telco"] * len(ids), pa.string())
        elif name == "customer_key":
            data[name] = pa.array([f"telco:{i}" for i in ids], pa.string())
        elif column.allowed:
            data[name] = pa.array([column.allowed[0]] * len(ids), types[column.type])
        elif column.min is not None:
            data[name] = pa.array([column.min] * len(ids), types[column.type])
        else:
            data[name] = pa.array(["x"] * len(ids), pa.string()) if column.type == "string" \
                else pa.array([1] * len(ids), types[column.type])
    return pa.table(data)


def telco_export(ids):
    """Parquet Telco comme le vrai export T01 : source, customer_key, puis les colonnes de dictionary.md."""
    dictionary = Path(__file__).resolve().parents[2] / "data_prep" / "telco" / "dictionary.md"
    types = {"int64": pa.int64(), "float64": pa.float64(), "str": pa.string()}
    data = {"source": pa.array(["telco"] * len(ids)), "customer_key": pa.array([f"telco:{i}" for i in ids])}
    for line in dictionary.read_text(encoding="utf-8").splitlines()[4:]:
        name, kind = [cell.strip() for cell in line.strip("|").split("|")[:2]]
        if name == "Customer ID":
            data[name] = pa.array(ids, pa.string())
        elif name in ("Tenure in Months", "Satisfaction Score"):
            data[name] = pa.array([1] * len(ids), types[kind])
        else:
            data[name] = pa.array(["x"] * len(ids)) if kind == "str" else pa.array([0] * len(ids), types[kind])
    return pa.table(data)


# --- tests sans base ---------------------------------------------------------------------------

class ContractTests(unittest.TestCase):
    def test_all_contracts_load_and_name_columns_uniquely(self):
        for source in ("telco", "kkbox", "amex", "bank"):
            contract = load_contract(source)
            self.assertEqual(contract.version, "staging-0.1")
            for table in contract.tables.values():
                self.assertIn(table.customer_id_column, table.columns)
                self.assertTrue(set(table.key) <= set(table.columns))
        # KKBox : transactions et user_logs n'ont pas de clé métier imposée (doublons conservés par T02).
        self.assertEqual(load_contract("kkbox").tables["user_logs"].key, ())
        self.assertEqual(snake("Customer ID"), "customer_id")
        self.assertEqual(snake("customer_ID"), "customer_id")
        self.assertEqual(snake("S_2"), "s_2")

    def test_schema_rejects_missing_column_and_wrong_type(self):
        table = load_contract("bank").tables["bank_customers"]
        good = bank_customers().schema
        self.assertEqual(check_schema(good, table), [])
        errors = check_schema(bank_customers().drop_columns(["source_customer_id"]).schema, table)
        self.assertEqual(errors, ["colonne obligatoire absente : source_customer_id"])
        wrong = bank_customers().set_column(2, "source_customer_id", pa.array(["1", "2", "3"])).schema
        self.assertIn("type invalide pour source_customer_id", check_schema(wrong, table)[0])
        extra = bank_customers().append_column("inattendue", pa.array([1, 2, 3])).schema
        self.assertIn("non prévues", check_schema(extra, table)[0])

    def test_row_rules_flag_source_nulls_values_and_prefix(self):
        table = load_contract("bank").tables["bank_transactions"]
        batch = bank_transactions([(1, 1), (2, 1)], source="amex").to_batches()[0]
        self.assertIn("source_mismatch:source", row_violations(batch, table, "bank"))
        data = bank_transactions([(1, 1), (2, 1)]).to_pydict()
        data["merchant_category_code"] = [5, 99]
        data["customer_id"] = ["bank:ttrs:1", "amex:9"]
        data["transaction_id"] = ["a", None]
        batch = pa.table(data, schema=bank_transactions().schema).to_batches()[0]
        found = row_violations(batch, table, "bank")
        self.assertEqual(set(found), {
            "above_maximum:merchant_category_code", "customer_key_not_prefixed:customer_id",
            "null_in_required_column:transaction_id"})
        self.assertEqual(found["above_maximum:merchant_category_code"][1].to_pylist(), [False, True])

    def test_telco_export_columns_match_the_contract(self):
        table = load_contract("telco").tables["telco_clean"]
        export = telco_export(["C-1"])
        self.assertEqual(export.column_names[:3], ["source", "customer_key", "Age"])
        self.assertEqual(check_schema(export.schema, table), [])
        self.assertEqual(row_violations(export.to_batches()[0], table, "telco"), {})

    def test_supplied_customer_key_must_match_source_and_customer_id(self):
        table = load_contract("telco").tables["telco_clean"]
        data = telco_export(["C-1", "C-2", "C-3"]).to_pydict()
        data["customer_key"] = ["telco:C-1", "telco:C-9", "kkbox:C-3"]
        found = row_violations(pa.table(data).to_batches()[0], table, "telco")
        self.assertEqual(set(found), {"customer_key_mismatch"})
        self.assertEqual(found["customer_key_mismatch"][0], "customer_key")
        self.assertEqual(found["customer_key_mismatch"][1].to_pylist(), [False, True, True])

    def test_undeclared_customer_key_column_still_blocks_schema_elsewhere(self):
        table = load_contract("bank").tables["bank_customers"]
        extra = bank_customers().append_column("customer_key", pa.array(["bank:ttrs:1", "bank:ttrs:2", "bank:ttrs:3"]))
        self.assertEqual(check_schema(extra.schema, table), ["colonnes non prévues par le contrat : customer_key"])

    def test_fingerprint_depends_on_content_and_origin_not_on_batch_name(self):
        with tempfile.TemporaryDirectory() as root:
            deposit_bank(root, "r1")
            deposit_bank(root, "r2")
            deposit_bank(root, "r3", customers=bank_customers((1, 2)))
            contract = load_contract("bank")
            store = LocalStore(root)
            prints = {}
            for batch in ("r1", "r2", "r3"):
                files, _, origin = select_batch_files(store.list_batch("silver", "bank", batch), contract)
                prints[batch] = input_fingerprint(origin, files)
                if batch == "r1":
                    self.assertNotEqual(prints[batch], input_fingerprint("synthetic", files))
            self.assertEqual(prints["r1"], prints["r2"])
            self.assertNotEqual(prints["r1"], prints["r3"])

    def test_ambiguous_or_incomplete_batches_are_refused(self):
        contract = load_contract("bank")
        with tempfile.TemporaryDirectory() as root:
            deposit_bank(root, "r1")
            deposit(root, "bank", "r1", "data", "bank_customers.parquet",
                    parquet_bytes(bank_customers((7,))))  # seconde version du même fichier
            with self.assertRaisesRegex(BatchStoreError, "Plusieurs versions"):
                select_batch_files(LocalStore(root).list_batch("silver", "bank", "r1"), contract)
        with tempfile.TemporaryDirectory() as root:
            deposit(root, "bank", "r1", "data", "bank_customers.parquet", parquet_bytes(bank_customers()))
            with self.assertRaisesRegex(BatchStoreError, "absent"):
                select_batch_files(LocalStore(root).list_batch("silver", "bank", "r1"), contract)
        with tempfile.TemporaryDirectory() as root:
            deposit_bank(root, "r1")
            deposit(root, "bank", "r1", "data", "bank_customers.parquet",
                    parquet_bytes(bank_customers()), origin="synthetic")
            with self.assertRaisesRegex(BatchStoreError, "origines|Plusieurs versions"):
                select_batch_files(LocalStore(root).list_batch("silver", "bank", "r1"), contract)

    def test_minio_store_lists_only_t05_keys(self):
        class Item:
            def __init__(self, name, size):
                self.object_name, self.size = name, size

        digest = "a" * 64

        class Client:
            def list_objects(self, bucket, prefix, recursive):
                assert (bucket, prefix, recursive) == ("silver", "bank/r1/", True)
                return [Item(f"bank/r1/observed/data/{digest}/bank_customers.parquet", 10),
                        Item("bank/r1/notes.txt", 1)]

        files = MinioStore(Client()).list_batch("silver", "bank", "r1")
        self.assertEqual([(f.name, f.role, f.origin, f.sha256) for f in files],
                         [("bank_customers.parquet", "data", "observed", digest)])


# --- tests avec PostgreSQL ---------------------------------------------------------------------

@unittest.skipUnless(ADMIN_DSN, "T06_POSTGRES_ADMIN_DSN non défini")
class DatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.name = f"t06_test_{os.getpid()}"
        with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            admin.execute(f'CREATE DATABASE "{cls.name}" ENCODING \'UTF8\' TEMPLATE template0')
        cls.dsn = make_conninfo(ADMIN_DSN, dbname=cls.name)

    @classmethod
    def tearDownClass(cls):
        with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{cls.name}" WITH (FORCE)')

    def setUp(self):
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute("DROP SCHEMA IF EXISTS ingestion, staging CASCADE")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.store = LocalStore(self.root)

    def run_bank(self, batch="r1", **kwargs):
        return run_import(self.store, self.dsn, "bank", batch, **kwargs)

    def scalar(self, query, params=()):
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            return conn.execute(query, params).fetchone()[0]

    def count(self, table):
        """Nombre de lignes ; 0 si la table n'existe pas (la création est annulée avec le lot)."""
        if self.scalar("SELECT to_regclass(%s)", (table,)) is None:
            return 0
        return self.scalar(f"SELECT count(*) FROM {table}")

    def outcomes(self):
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            return [r[0] for r in conn.execute("SELECT outcome FROM ingestion.attempts ORDER BY attempt_id")]

    # Critère de la fiche T06 : importer deux fois le même lot ne double pas les données.
    def test_same_batch_twice_does_not_duplicate(self):
        deposit_bank(self.root, "r1")
        first = self.run_bank()
        self.assertEqual((first.status, first.rows_loaded, first.rows_rejected), ("loaded", 6, 0))
        self.assertEqual(self.scalar("SELECT reltuples FROM pg_class WHERE oid = 'staging.bank_transactions'::regclass"), 3)
        second = self.run_bank()
        self.assertEqual(second.status, "skipped_duplicate")
        self.assertEqual((self.count("staging.bank_customers"), self.count("staging.bank_transactions")), (3, 3))
        self.assertEqual(self.outcomes(), ["loaded", "skipped_duplicate"])
        self.assertEqual(self.scalar("SELECT count(*) FROM ingestion.batches WHERE status = 'succeeded'"), 1)

    def test_same_files_under_another_batch_id_are_not_loaded_again(self):
        deposit_bank(self.root, "r1")
        deposit_bank(self.root, "r2")
        self.run_bank("r1")
        result = self.run_bank("r2")
        self.assertEqual(result.status, "skipped_duplicate")
        self.assertIn("r1", result.detail)
        self.assertEqual(self.count("staging.bank_transactions"), 3)

    def test_batch_id_reused_with_other_content_is_a_conflict(self):
        deposit_bank(self.root, "r1")
        self.run_bank()
        deposit_bank(self.root, "r1", customers=bank_customers((1, 2, 3, 4)))  # nouvelle clé, même lot
        with self.assertRaises((ImportConflict, ImportBlocked)):
            self.run_bank()
        self.assertEqual(self.count("staging.bank_customers"), 3)

    def test_lineage_and_current_batch_view(self):
        deposit_bank(self.root, "r1")
        result = self.run_bank()
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            row = conn.execute(
                "SELECT _batch_pk, _source, _origin, customer_key FROM staging.bank_customers ORDER BY customer_key LIMIT 1"
            ).fetchone()
            current = conn.execute("SELECT batch_id, rows_loaded FROM ingestion.v_current_batches WHERE source = 'bank'").fetchone()
        self.assertEqual(row, (result.batch_pk, "bank", "observed", "bank:ttrs:1"))
        self.assertEqual(current, ("r1", 6))

    def test_homonymous_customers_stay_distinct_between_sources(self):  # DAT-01
        table = telco_table(["C-1", "C-2"])
        deposit(self.root, "telco", "t1", "data", "telco_clean.parquet", parquet_bytes(table), origin="synthetic")
        run_import(self.store, self.dsn, "telco", "t1")
        self.assertEqual(self.scalar("SELECT min(customer_key) FROM staging.telco_customers"), "telco:C-1")
        deposit_bank(self.root, "r1", customers=bank_customers((1,)), transactions=bank_transactions([(1, 1)]))
        self.run_bank()
        keys = self.scalar("SELECT count(DISTINCT customer_key) FROM (SELECT customer_key FROM staging.telco_customers "
                           "UNION ALL SELECT customer_key FROM staging.bank_customers) k")
        self.assertEqual(keys, 3)
        self.assertEqual(self.scalar("SELECT _origin FROM staging.telco_customers LIMIT 1"), "synthetic")

    def test_real_telco_export_loads_and_keeps_its_customer_key(self):
        export = telco_export(["C-1", "C-2"])
        deposit(self.root, "telco", "t1", "data", "telco_clean.parquet", parquet_bytes(export))
        result = run_import(self.store, self.dsn, "telco", "t1")
        self.assertEqual((result.status, result.rows_loaded, result.rows_rejected), ("loaded", 2, 0))
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            rows = conn.execute("SELECT customer_key, source, customer_id FROM staging.telco_customers "
                                "ORDER BY customer_key").fetchall()
            key_columns = conn.execute(
                "SELECT count(*) FROM information_schema.columns WHERE table_schema = 'staging' "
                "AND table_name = 'telco_customers' AND column_name = 'customer_key'").fetchone()[0]
        self.assertEqual(rows, [("telco:C-1", "telco", "C-1"), ("telco:C-2", "telco", "C-2")])
        self.assertEqual(key_columns, 1)

    def test_mismatched_customer_key_is_rejected_and_blocks_by_default(self):
        data = telco_export(["C-1", "C-2", "C-3"]).to_pydict()
        data["customer_key"][1] = "telco:C-9"
        deposit(self.root, "telco", "t1", "data", "telco_clean.parquet", parquet_bytes(pa.table(data)))
        with self.assertRaisesRegex(ImportBlocked, "1 ligne\\(s\\) rejetée\\(s\\) sur 3"):
            run_import(self.store, self.dsn, "telco", "t1")
        self.assertEqual(self.count("staging.telco_customers"), 0)
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            rejects = conn.execute("SELECT row_number, reason, column_name, value FROM ingestion.rejects").fetchall()
        self.assertEqual(rejects, [(2, "customer_key_mismatch", "customer_key", "telco:C-9")])
        result = run_import(self.store, self.dsn, "telco", "t1", max_reject_ratio=0.5)
        self.assertEqual((result.rows_read, result.rows_loaded, result.rows_rejected), (3, 2, 1))
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            summary = conn.execute("SELECT reject_summary FROM ingestion.batch_files").fetchone()[0]
        self.assertEqual(summary, {"customer_key_mismatch": 1})
        self.assertEqual(self.scalar("SELECT max(customer_key) FROM staging.telco_customers"), "telco:C-3")

    def test_undeclared_customer_key_column_blocks_other_sources(self):
        # AmEx statements accepte les colonnes non déclarées : seule la réserve technique bloque.
        statements = pa.table({"source": ["amex"], "customer_ID": ["a1"],
                               "S_2": pa.array([dt.datetime(2018, 3, 1)], pa.timestamp("ns")),
                               "customer_key": ["amex:a1"]})
        labels = pa.table({"source": ["amex"], "customer_ID": ["a1"], "target": pa.array([0], pa.int64())})
        deposit(self.root, "amex", "a1", "data", "statements.parquet", parquet_bytes(statements))
        deposit(self.root, "amex", "a1", "data", "labels.parquet", parquet_bytes(labels))
        with self.assertRaisesRegex(ImportBlocked, "customer_key entre en conflit avec une colonne technique"):
            run_import(self.store, self.dsn, "amex", "a1", check_manifest=False)
        self.assertEqual(self.count("staging.amex_statements"), 0)
        self.assertEqual(self.scalar("SELECT status FROM ingestion.batches"), "failed")

    def test_schema_violation_blocks_everything_and_is_consultable(self):
        deposit_bank(self.root, "r1", customers=bank_customers().drop_columns(["source_customer_id"]))
        with self.assertRaisesRegex(ImportBlocked, "colonne obligatoire absente : source_customer_id"):
            self.run_bank()
        self.assertIsNone(self.scalar("SELECT to_regclass('staging.bank_transactions')"))
        self.assertEqual(self.scalar("SELECT status FROM ingestion.batches"), "failed")
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            kinds = [r[0] for r in conn.execute("SELECT kind FROM ingestion.v_errors")]
        self.assertIn("batch", kinds)
        self.assertIn("file", kinds)
        self.assertIn("attempt:blocked", kinds)

    def test_row_rejects_are_counted_listed_and_block_by_default(self):
        bad = bank_transactions([(1, 1), (2, 1), (2, 2), (4, 1)])
        data = bad.to_pydict()
        data["transaction_id"] = ["ttrs:abc:1", "ttrs:abc:2", "ttrs:abc:2", "ttrs:abc:4"]  # doublon de clé
        data["merchant_category_code"] = [5, 5, 5, 99]  # hors domaine
        deposit_bank(self.root, "r1", transactions=pa.table(data, schema=bad.schema))
        with self.assertRaisesRegex(ImportBlocked, "2 ligne\\(s\\) rejetée\\(s\\) sur 7"):
            self.run_bank()
        self.assertEqual(self.count("staging.bank_customers"), 0)  # rien n'est publié
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            rejects = conn.execute("SELECT row_number, reason, value FROM ingestion.rejects ORDER BY row_number").fetchall()
        self.assertEqual([(r[0], r[1]) for r in rejects],
                         [(3, "duplicate_key"), (4, "above_maximum:merchant_category_code")])
        self.assertEqual(rejects[0][2], "ttrs:abc:2")
        # Avec un seuil explicite, le lot passe et les rejets exacts sont enregistrés.
        result = self.run_bank(max_reject_ratio=0.5)
        self.assertEqual((result.rows_read, result.rows_loaded, result.rows_rejected), (7, 5, 2))
        self.assertEqual(self.count("staging.bank_transactions"), 2)
        self.assertEqual(self.scalar("SELECT status FROM ingestion.batches"), "succeeded")

    def test_blocking_relation_check_rolls_back(self):
        deposit_bank(self.root, "r1", transactions=bank_transactions([(1, 1), (2, 99)]))
        with self.assertRaisesRegex(ImportBlocked, "transactions_to_customers \\(1\\)"):
            self.run_bank()
        self.assertEqual(self.count("staging.bank_customers"), 0)
        self.assertEqual(self.scalar("SELECT violations FROM ingestion.batch_checks"), 1)

    def test_failure_in_second_file_leaves_no_row_from_first_file(self):
        deposit_bank(self.root, "r1")
        real = importer.load_table
        calls = []

        def flaky(loader, source, origin, batch_pk, table, path, limit):
            calls.append(table.name)
            if len(calls) == 2:
                raise RuntimeError("panne simulée")
            return real(loader, source, origin, batch_pk, table, path, limit)

        with mock.patch.object(importer, "load_table", flaky):
            with self.assertRaisesRegex(RuntimeError, "panne simulée"):
                self.run_bank()
        self.assertEqual(self.count("staging.bank_customers"), 0)
        self.assertEqual(self.scalar("SELECT status FROM ingestion.batches"), "failed")
        self.assertEqual(self.outcomes(), ["failed"])
        result = self.run_bank()  # reprise du même lot : repart proprement
        self.assertEqual((result.status, result.rows_loaded), ("loaded", 6))
        self.assertEqual(self.count("staging.bank_customers"), 3)

    def test_manifest_mismatch_and_missing_manifest_block(self):
        deposit_bank(self.root, "r1", manifest_patch=1)
        with self.assertRaisesRegex(ImportBlocked, "Taille différente du manifeste"):
            self.run_bank()
        deposit_bank(self.root, "r2", manifest=False, transactions=bank_transactions([(9, 1)]))
        with self.assertRaisesRegex(ImportBlocked, "Manifeste quality.json absent"):
            self.run_bank("r2")
        self.assertEqual(self.run_bank("r2", check_manifest=False).status, "loaded")

    def test_corrupted_object_is_detected(self):
        deposit_bank(self.root, "r1")
        victim = next((Path(self.root) / "silver" / "bank" / "r1").rglob("bank_customers.parquet"))
        victim.write_bytes(victim.read_bytes() + b"x")
        with self.assertRaisesRegex(ImportBlocked, "altéré"):
            self.run_bank()
        self.assertEqual(self.outcomes(), ["blocked"])

    def test_schema_drift_between_batches_is_blocked(self):
        deposit_bank(self.root, "r1")
        self.run_bank("r1")
        changed = bank_customers((5,)).set_column(2, "source_customer_id", pa.array([5], pa.int32()))
        deposit_bank(self.root, "r2", customers=changed, transactions=bank_transactions([(8, 5)]))
        with self.assertRaisesRegex(ImportBlocked, "diffère de staging.bank_customers"):
            self.run_bank("r2")
        self.assertEqual(self.count("staging.bank_customers"), 3)

    def test_two_concurrent_imports_of_the_same_batch_load_once(self):
        deposit_bank(self.root, "r1")
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(self.run_bank) for _ in range(2)]
            outcomes = []
            for future in futures:
                try:
                    outcomes.append(future.result().status)
                except ImportConflict:
                    outcomes.append("conflict")
        self.assertEqual(outcomes.count("loaded"), 1)
        self.assertEqual(self.count("staging.bank_transactions"), 3)
        self.assertEqual(self.scalar("SELECT count(*) FROM ingestion.batches WHERE status = 'succeeded'"), 1)

    def test_killed_import_can_be_resumed_at_once(self):
        """Processus tué en plein chargement, requête encore active côté serveur : relancer suffit."""
        deposit_bank(self.root, "r1")
        code = ("import sys, importer; from objectstore import LocalStore\n"
                "def bloque(loader, *_):\n"
                "    print('chargé', flush=True); loader.execute('SELECT pg_sleep(60)')\n"
                "importer.relation_violations = bloque\n"
                "importer.run_import(LocalStore(sys.argv[1]), sys.argv[2], 'bank', 'r1')\n")
        process = subprocess.Popen([sys.executable, "-c", code, self.root, self.dsn], stdout=subprocess.PIPE,
                                   cwd=Path(importer.__file__).parent, env={**os.environ, "PYTHONIOENCODING": "utf-8"})
        self.assertEqual(process.stdout.readline().decode().strip(), "chargé")
        process.send_signal(signal.SIGKILL)
        process.wait()
        process.stdout.close()
        self.assertEqual(self.scalar("SELECT status FROM ingestion.batches"), "running")
        self.assertEqual(self.count("staging.bank_transactions"), 0)
        batch_pk = self.scalar("SELECT batch_pk FROM ingestion.batches")
        started = time.monotonic()
        result = self.run_bank()
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual((result.status, result.batch_pk, result.rows_loaded), ("loaded", batch_pk, 6))
        self.assertEqual((self.count("staging.bank_customers"), self.count("staging.bank_transactions")), (3, 3))
        self.assertEqual(self.scalar("SELECT status FROM ingestion.batches"), "succeeded")

    def test_purge_removes_rows_and_allows_reimport(self):
        deposit_bank(self.root, "r1")
        self.run_bank()
        importer.purge_batch(self.dsn, load_contract("bank"), "bank", "r1")
        self.assertEqual((self.count("staging.bank_customers"), self.count("staging.bank_transactions")), (0, 0))
        self.assertEqual(self.scalar("SELECT status FROM ingestion.batches"), "purged")
        self.assertEqual(self.run_bank().status, "loaded")
        self.assertEqual(self.count("staging.bank_transactions"), 3)

    def test_kkbox_orphans_are_a_warning_not_a_block(self):
        members = pa.table({"source_system": ["kkbox"], "msno": ["m1"], "city": pa.array([1.0]),
                            "bd": pa.array([None], pa.float64()), "gender": pa.array([None], pa.string()),
                            "registered_via": pa.array([3.0]),
                            "registration_init_time": pa.array([dt.datetime(2015, 1, 1)], pa.timestamp("ns")),
                            "bd_raw_invalid": [False], "is_simulated": [False]})
        train = pa.table({"source_system": ["kkbox", "kkbox"], "msno": ["m1", "ghost"],
                          "is_churn": pa.array([0, 1], pa.int8()), "is_simulated": [False, False]})
        tx = pa.table({"msno": ["m1"], "payment_method_id": [41.0], "payment_plan_days": [30.0],
                       "plan_list_price": [149.0], "actual_amount_paid": [149.0], "is_auto_renew": [1.0],
                       "transaction_date": pa.array([dt.datetime(2017, 1, 1)], pa.timestamp("ns")),
                       "membership_expire_date": pa.array([dt.datetime(2017, 2, 1)], pa.timestamp("ns")),
                       "is_cancel": [0.0]})
        logs = pa.table({"msno": ["m1", "m1"], "date": pa.array([dt.datetime(2017, 1, 1)] * 2, pa.timestamp("ns")),
                         "num_25": [1.0, 1.0], "num_50": [0.0, 0.0], "num_75": [0.0, 0.0], "num_985": [0.0, 0.0],
                         "num_100": [2.0, 2.0], "num_unq": [3.0, 3.0], "total_secs": [100.0, 100.0]})
        exports = {"members": members, "train": train, "transactions": tx, "user_logs": logs}
        lines = ["table,lignes_source,lignes_exportees,lignes_non_retenues"]
        for name, table in exports.items():
            deposit(self.root, "kkbox", "k1", "data", f"{name}_clean.parquet", parquet_bytes(table))
            lines.append(f"{name},{table.num_rows},{table.num_rows},0")
        deposit(self.root, "kkbox", "k1", "provenance", "synthese_exports.csv", "\n".join(lines).encode())
        result = run_import(self.store, self.dsn, "kkbox", "k1")
        self.assertEqual((result.status, result.rows_loaded), ("loaded", 6))
        # (msno, date) en double dans user_logs : conservé, la clé métier n'est pas imposée par T02.
        self.assertEqual(self.count("staging.kkbox_user_logs"), 2)
        self.assertEqual(self.scalar("SELECT violations FROM ingestion.batch_checks WHERE check_name = 'train_to_members'"), 1)
        self.assertEqual(self.scalar("SELECT timestamp '2015-01-01' = registration_init_time FROM staging.kkbox_members"), True)


if __name__ == "__main__":
    unittest.main()
