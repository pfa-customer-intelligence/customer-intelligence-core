"""Tests de T09 sur PostgreSQL : les deux critères de la fiche sont démontrés.

1. Un échec bloquant empêche une publication incohérente : un lot dont les contrôles échouent
   n'est jamais publié, et le Gold garde le lot publié précédent.
2. Une reprise retrouve un état valide : rejouer un run ou une étape ne change ni le journal
   ni le Gold, et un lot rejoué est contrôlé lui-même, pas le dernier lot importé.

Les lots sont de vrais Parquet synthétiques importés par T06 (LocalStore), transformés et
contrôlés par dbt, puis publiés. Prérequis, jamais ignorés :

- T09_POSTGRES_DSN : rôle PostgreSQL 16.4 autorisé à créer une base ; chaque test crée puis
  supprime sa propre base ;
- DBT_BIN : exécutable dbt de l'environnement dbt (pipelines/dbt/requirements.txt).

    T09_POSTGRES_DSN="host=localhost port=5432 user=<rôle> password=<mot de passe> dbname=postgres" \\
    DBT_BIN=/chemin/vers/venv-dbt/bin/dbt \\
        python -m unittest pipelines.airflow.test_publication -v
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

AIRFLOW_DIR = Path(__file__).resolve().parent
DAGS = AIRFLOW_DIR / "dags"
INGESTION = AIRFLOW_DIR.parent / "ingestion"
ADMIN_DSN = os.getenv("T09_POSTGRES_DSN")

# Airflow lit sa configuration à l'import : base de métadonnées SQLite jetable, sans exemples.
_AIRFLOW_HOME = tempfile.TemporaryDirectory()
os.environ["AIRFLOW_HOME"] = _AIRFLOW_HOME.name
os.environ["AIRFLOW__CORE__LOAD_EXAMPLES"] = "False"
os.environ["AIRFLOW__CORE__DAGS_FOLDER"] = str(DAGS)
os.environ["AIRFLOW__CORE__UNIT_TEST_MODE"] = "True"

if str(INGESTION) not in sys.path:
    sys.path.insert(0, str(INGESTION))

import psycopg  # noqa: E402
from airflow.models import DagBag  # noqa: E402
from airflow.utils.state import TaskInstanceState  # noqa: E402
from objectstore import LocalStore  # noqa: E402
from psycopg.conninfo import conninfo_to_dict, make_conninfo  # noqa: E402
from test_ingest import bank_customers, bank_transactions, deposit_bank  # noqa: E402

from pipelines.airflow.dags import customer_intelligence_pipeline as pipeline  # noqa: E402

DAG_ID = "customer_intelligence_pipeline"


def setUpModule():
    if not ADMIN_DSN:
        raise RuntimeError("T09_POSTGRES_DSN requis : rôle PostgreSQL 16.4 autorisé à créer une base.")
    if not shutil.which(os.environ.get("DBT_BIN", "dbt")):
        raise RuntimeError("DBT_BIN requis : exécutable dbt de l'environnement dbt (pipelines/dbt/requirements.txt).")
    from airflow.utils import db

    db.initdb()


def tearDownModule():
    _AIRFLOW_HOME.cleanup()


class FakeTaskInstance:
    """XCom minimal pour appeler les tâches hors d'Airflow (le test g passe par Airflow lui-même)."""

    def __init__(self):
        self.batch_pk = None

    def xcom_pull(self, task_ids):
        assert task_ids == "import"
        return self.batch_pk


class PipelineTestCase(unittest.TestCase):
    """Une base PostgreSQL neuve et un dépôt de lots neuf par test."""

    def setUp(self):
        name = f"t09_{uuid.uuid4().hex[:12]}"
        with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            admin.execute(f'CREATE DATABASE "{name}"')
        self.addCleanup(self.drop_database, name)
        self.dsn = make_conninfo(ADMIN_DSN, dbname=name)
        params = conninfo_to_dict(self.dsn)
        environment = mock.patch.dict(os.environ, {
            "POSTGRES_HOST": params.get("host", "localhost"),
            "POSTGRES_PORT": str(params.get("port", "5432")),
            "POSTGRES_USER": params.get("user", ""),
            "POSTGRES_PASSWORD": params.get("password", ""),
            "POSTGRES_DB": name,
        })
        environment.start()
        self.addCleanup(environment.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = directory.name
        store = mock.patch.object(pipeline, "make_store", lambda: LocalStore(self.root))
        store.start()
        self.addCleanup(store.stop)

    @staticmethod
    def drop_database(name):
        with psycopg.connect(ADMIN_DSN, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

    def query(self, sql, params=()):
        with psycopg.connect(self.dsn) as connection:
            return connection.execute(sql, params).fetchall()

    def context(self, ti, **params):
        return {"params": {"source": "bank", **params}, "ti": ti}

    def import_batch(self, batch_id):
        ti = FakeTaskInstance()
        ti.batch_pk = pipeline.task_import(**self.context(ti, batch_id=batch_id))
        return ti

    def run_pipeline(self, batch_id):
        """import >> transform >> check >> publish, hors d'Airflow ; retourne le contexte du run."""
        ti = self.import_batch(batch_id)
        context = self.context(ti, batch_id=batch_id)
        pipeline.task_transform(**context)
        pipeline.task_check(**context)
        pipeline.task_publish(**context)
        return context

    def gold(self):
        return self.query(
            "SELECT customer_key, batch_id FROM gold.gold_bank_customers ORDER BY customer_key")

    def journal(self):
        return self.query(
            "SELECT source, batch_id, batch_pk, published_at FROM publish.published_batch ORDER BY batch_id")

    def deposit_lot_a(self):
        deposit_bank(self.root, "bank-a")

    def deposit_lot_b(self):
        """Lot B : un client de plus, contenu différent de A (autre empreinte)."""
        deposit_bank(self.root, "bank-b", customers=bank_customers((1, 2, 3, 4)),
                     transactions=bank_transactions(((1, 1), (2, 4))))

    def corrupt(self, batch_pk):
        """Une clé client en double dans le dépôt du lot, comme une ligne glissée après l'import."""
        with psycopg.connect(self.dsn) as connection:
            connection.execute(
                "INSERT INTO staging.bank_customers "
                "(_batch_pk, _source, _origin, _row_number, customer_key, source, customer_id, source_customer_id) "
                "SELECT _batch_pk, _source, _origin, 99, customer_key, source, 'bank:ttrs:dup', source_customer_id "
                "FROM staging.bank_customers WHERE _batch_pk = %s AND customer_key = 'bank:ttrs:1'",
                (batch_pk,),
            )

    def refuse_lot_b(self):
        """Importe B, le corrompt et vérifie que check l'arrête : rien n'est publié."""
        self.deposit_lot_b()
        ti = self.import_batch("bank-b")
        self.corrupt(ti.batch_pk)
        context = self.context(ti, batch_id="bank-b")
        pipeline.task_transform(**context)
        with self.assertRaises(subprocess.CalledProcessError):
            pipeline.task_check(**context)
        return ti.batch_pk


LOT_A = [("bank:ttrs:1", "bank-a"), ("bank:ttrs:2", "bank-a"), ("bank:ttrs:3", "bank-a")]


class DagDefinitionTest(unittest.TestCase):
    def test_a_dag_loads_with_four_ordered_tasks(self):
        dagbag = DagBag(dag_folder=str(DAGS), include_examples=False)
        self.assertEqual(dagbag.import_errors, {})
        dag = dagbag.get_dag(DAG_ID)
        self.assertIsNotNone(dag)
        self.assertEqual(sorted(dag.task_ids), ["check", "import", "publish", "transform"])
        upstream = {task.task_id: task.upstream_task_ids for task in dag.tasks}
        self.assertEqual(upstream, {
            "import": set(), "transform": {"import"}, "check": {"transform"}, "publish": {"check"},
        })
        self.assertEqual(dag.max_active_runs, 1)


class PublicationTest(PipelineTestCase):
    def test_b_valid_batch_is_published_and_gold_shows_it(self):
        self.deposit_lot_a()
        self.run_pipeline("bank-a")
        self.assertEqual(self.gold(), LOT_A)
        journal = self.journal()
        self.assertEqual(len(journal), 1)
        pk = self.query("SELECT batch_pk FROM ingestion.batches WHERE source = 'bank' AND batch_id = 'bank-a'")[0][0]
        self.assertEqual(journal[0][:3], ("bank", "bank-a", pk))

    def test_c_replaying_publish_changes_nothing(self):
        self.deposit_lot_a()
        context = self.run_pipeline("bank-a")
        journal, gold = self.journal(), self.gold()
        pipeline.task_publish(**context)
        self.assertEqual(self.journal(), journal)
        self.assertEqual(self.gold(), gold)
        # Le run entier rejoué : import skipped_duplicate, même lot, rien ne change.
        self.run_pipeline("bank-a")
        self.assertEqual(self.journal(), journal)
        self.assertEqual(self.gold(), gold)

    def test_c2_republishing_keeps_the_copilot_views(self):
        """dbt recrée le Gold et supprime ses vues dépendantes : le Copilot activé doit rester lisible."""
        from pipelines.airflow.publication import restore_copilot_views

        self.deposit_lot_a()
        context = self.run_pipeline("bank-a")
        self.assertFalse(restore_copilot_views())
        with psycopg.connect(self.dsn, autocommit=True) as connection:
            connection.execute("CREATE SCHEMA app_read")
            connection.execute("""CREATE TABLE app_read.model_metrics (customer_key text, source text, batch_id text, kind text,
                as_of timestamptz, value double precision, label text, unit text, horizon text, version text,
                data_origin text, reason text, explanations text)""")
            connection.execute("CREATE SCHEMA copilot")
        pipeline.task_publish(**context)
        pipeline.task_publish(**context)
        self.assertEqual(self.query("SELECT customer_key, batch_id FROM copilot.gold_bank_customers ORDER BY 1"), LOT_A)
        self.assertEqual(self.query("SELECT to_regclass('copilot.gold_telco_customers')"), [(None,)])

    def test_d_failed_check_publishes_nothing_and_gold_keeps_previous_batch(self):
        self.deposit_lot_a()
        self.run_pipeline("bank-a")
        journal = self.journal()
        self.refuse_lot_b()
        # Le candidat contient bien le doublon ; le Gold publié n'en sait rien.
        candidate = self.query(
            "SELECT count(*), count(DISTINCT customer_key) FROM gold_candidate.gold_bank_customers")[0]
        self.assertEqual(candidate, (5, 4))
        self.assertEqual(self.journal(), journal)
        self.assertEqual(self.gold(), LOT_A)

    def test_e_missing_source_or_batch_id_gives_clear_error(self):
        for task in (pipeline.task_import, pipeline.task_transform, pipeline.task_check, pipeline.task_publish):
            with self.subTest(task=task.__name__, missing="source"):
                with self.assertRaisesRegex(ValueError, "Paramètre `source` manquant"):
                    task(params={"batch_id": "bank-a"}, ti=FakeTaskInstance())
            with self.subTest(task=task.__name__, missing="batch_id"):
                with self.assertRaisesRegex(ValueError, "Paramètre `batch_id` manquant"):
                    task(params={"source": "bank"}, ti=FakeTaskInstance())
        with self.assertRaisesRegex(ValueError, "Paramètre `source` inconnu"):
            pipeline.task_import(params={"source": "autre", "batch_id": "x"}, ti=FakeTaskInstance())
        # Sans import réussi, aucun batch_pk : transform refuse avant de lancer dbt.
        with self.assertRaisesRegex(ValueError, "batch_pk invalide"):
            pipeline.task_transform(**self.context(FakeTaskInstance(), batch_id="bank-a"))
        self.assertEqual(self.query("SELECT to_regclass('publish.published_batch')"), [(None,)])

    def test_f_replaying_old_batch_after_refused_batch_keeps_it_and_never_publishes_refused(self):
        self.deposit_lot_a()
        self.run_pipeline("bank-a")
        journal = self.journal()
        refused_pk = self.refuse_lot_b()
        # B est le dernier lot importé ; le rejeu de A contrôle A, pas B : check passe.
        current = self.query("SELECT batch_id FROM ingestion.v_current_batches WHERE source = 'bank'")
        self.assertEqual(current, [("bank-b",)])
        self.run_pipeline("bank-a")
        self.assertEqual(self.journal(), journal)
        self.assertEqual(self.gold(), LOT_A)
        self.assertEqual(self.query("SELECT count(*) FROM publish.published_batch WHERE batch_pk = %s",
                                    (refused_pk,)), [(0,)])


class AirflowRunTest(PipelineTestCase):
    def test_g_airflow_run_passes_parameters_to_every_task(self):
        self.deposit_lot_a()
        dagrun = pipeline.dag.test(run_conf={"source": "bank", "batch_id": "bank-a"})
        states = {ti.task_id: ti.state for ti in dagrun.get_task_instances()}
        self.assertEqual(states, {task_id: TaskInstanceState.SUCCESS
                                  for task_id in ("import", "transform", "check", "publish")})
        self.assertEqual(self.gold(), LOT_A)
        self.assertEqual([row[:2] for row in self.journal()], [("bank", "bank-a")])


if __name__ == "__main__":
    unittest.main()
