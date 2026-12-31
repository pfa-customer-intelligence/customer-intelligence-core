"""Orchestration T09 : import, transformations, contrôles et publication d'un lot.

Un run traite un lot (source, batch_id) et enchaîne `import >> transform >> check >> publish` :

- import : import reproductible T06 ; le batch_pk du lot passe aux étapes suivantes par XCom ;
- transform : dbt construit ce lot candidat dans des schémas `*_candidate`, à part du Gold publié ;
- check : dbt teste le lot candidat ; un seul échec arrête le run, et rien n'est publié ;
- publish : le Gold publié est reconstruit sur `publish.v_published_batches`, puis le lot est
  inscrit au journal dans une transaction : le Gold bascule au COMMIT, une seule fois par lot.

Une reprise rejoue le run : chaque étape est idempotente, et le Gold ne montre jamais qu'un lot
contrôlé et publié.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from datetime import datetime as dt
from datetime import timedelta
from pathlib import Path

from airflow import DAG
from airflow.operators.python import PythonOperator

LOGGER = logging.getLogger(__name__)

REPO = Path(__file__).resolve().parents[3]
DBT_PROJECT = REPO / "pipelines" / "dbt"
INGESTION_PROJECT = REPO / "pipelines" / "ingestion"
for path in (REPO, INGESTION_PROJECT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

SOURCES = ("telco", "kkbox", "amex", "bank")


def run_parameters(context) -> tuple[str, str]:
    """Lit et vérifie les paramètres obligatoires `source` et `batch_id` du run."""
    params = context.get("params") or {}
    source, batch_id = params.get("source"), params.get("batch_id")
    if not source:
        raise ValueError(f"Paramètre `source` manquant : {', '.join(SOURCES)}.")
    if source not in SOURCES:
        raise ValueError(f"Paramètre `source` inconnu : {source!r} ({', '.join(SOURCES)} attendu).")
    if not batch_id:
        raise ValueError("Paramètre `batch_id` manquant : identifiant du lot déposé par T05.")
    return source, batch_id


def imported_batch_pk(context) -> int:
    """batch_pk poussé par l'étape import, vérifié comme entier."""
    from pipelines.airflow.publication import candidate_batch_pk

    return candidate_batch_pk(context["ti"].xcom_pull(task_ids="import"))


def model_selection(source: str) -> list[str]:
    """Modèles dbt d'une source : ses vues staging et gold, et le dictionnaire des indicateurs."""
    return [f"stg_{source}_*", f"gold_{source}_*", "gold_indicator_dictionary"]


def run_dbt(*args: str) -> None:
    """Lance dbt (exécutable DBT_BIN, sinon `dbt`) sur PostgreSQL ; échoue si dbt échoue."""
    command = [
        os.environ.get("DBT_BIN", "dbt"), *args,
        "--project-dir", str(DBT_PROJECT),
        "--profiles-dir", str(DBT_PROJECT),
    ]
    LOGGER.info("dbt : %s", command)
    subprocess.run(command, check=True, env={**os.environ, "DBT_TARGET": "postgres"})


def candidate_vars(batch_pk: int) -> str:
    return json.dumps({"candidate_batch_pk": batch_pk})


def make_store():
    """Stockage objet des lots Silver déposés par T05."""
    from objectstore import MinioStore

    return MinioStore()


def task_import(**context) -> int:
    """Importe le lot par T06 et retourne son batch_pk (poussé en XCom)."""
    source, batch_id = run_parameters(context)
    from importer import dsn_from_environment, run_import

    result = run_import(make_store(), dsn_from_environment(), source, batch_id)
    if result.status not in ("loaded", "skipped_duplicate"):
        raise RuntimeError(f"Import T06 sans résultat exploitable : {result.status}")
    LOGGER.info("Import T06 (%s, %s) : %s, batch_pk %s, %s lignes chargées",
                source, batch_id, result.status, result.batch_pk, result.rows_loaded)
    return result.batch_pk


def task_transform(**context) -> None:
    """Construit le lot candidat dans les schémas `*_candidate`, sans toucher au Gold publié."""
    source, _ = run_parameters(context)
    variables = candidate_vars(imported_batch_pk(context))
    run_dbt("seed", "--vars", variables)
    run_dbt("run", "--vars", variables, "--select", *model_selection(source))


def task_check(**context) -> None:
    """Teste le lot candidat et les tables de dépôt de sa source ; un échec arrête le run."""
    source, _ = run_parameters(context)
    variables = candidate_vars(imported_batch_pk(context))
    run_dbt("test", "--vars", variables, "--select", *model_selection(source), f"source:staging.{source}_*")


def task_publish(**context) -> None:
    """Reconstruit le Gold publié, puis inscrit le lot au journal dans une transaction."""
    from pipelines.airflow.publication import apply_schema, publish_batch, restore_copilot_views

    source, _ = run_parameters(context)
    batch_pk = imported_batch_pk(context)
    apply_schema()
    run_dbt("seed")
    run_dbt("run", "--select", *model_selection(source))
    published = publish_batch(batch_pk)
    restore_copilot_views()
    LOGGER.info("Lot %s %s", batch_pk, "publié" if published else "déjà publié : rien n'a changé")


def build_dag() -> DAG:
    dag = DAG(
        dag_id="customer_intelligence_pipeline",
        description="Import, transformations, contrôles et publication d'un lot (T09)",
        start_date=dt(2026, 1, 1),
        schedule=None,
        catchup=False,
        max_active_runs=1,
        default_args={"retries": 2, "retry_delay": timedelta(minutes=5)},
        params={"source": None, "batch_id": None},
        tags=["phase-2", "t09"],
    )

    import_task = PythonOperator(task_id="import", python_callable=task_import, dag=dag)
    transform = PythonOperator(task_id="transform", python_callable=task_transform, dag=dag)
    check = PythonOperator(task_id="check", python_callable=task_check, dag=dag)
    publish = PythonOperator(task_id="publish", python_callable=task_publish, dag=dag)

    import_task >> transform >> check >> publish
    return dag


dag = build_dag()
