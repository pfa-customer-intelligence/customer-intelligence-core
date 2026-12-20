"""Base applicative en écriture (T21, réutilisée par T20) : schémas ``agents`` et ``retention``.

La connexion suit le modèle de ``gold.connect`` : PostgreSQL (``APP_DATABASE_URL``,
compte d'écriture limité au schéma applicatif) ou DuckDB local (``APP_DUCKDB_PATH``,
développement et tests seulement). Elle est distincte de la connexion Gold, qui
reste en lecture seule ; aucune requête de cette connexion ne vise un schéma Gold.
"""

import re
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

import duckdb
import psycopg
from fastapi import HTTPException
from psycopg.rows import dict_row

from app.core.config import Settings
from app.gold import Database

APP_SCHEMAS = ("agents", "retention")
GOLD_SCHEMAS = re.compile(r"\b(gold|publish|ingestion|app_read)\s*\.", re.IGNORECASE)

RUN_KINDS = ("retention", "copilot")
RUN_STATUSES = ("queued", "running", "succeeded", "failed", "no_eligible")
# T21 ne produit que ces deux états ; T22 étendra la contrainte pour ses décisions.
PROPOSAL_STATUSES = ("preparee", "en_attente")


def _values(items):
    return ",".join(f"'{item}'" for item in items)


DDL = (
    "CREATE SCHEMA IF NOT EXISTS agents",
    "CREATE SCHEMA IF NOT EXISTS retention",
    f"""CREATE TABLE IF NOT EXISTS agents.runs (
        run_id varchar PRIMARY KEY,
        kind varchar NOT NULL CHECK (kind IN ({_values(RUN_KINDS)})),
        user_sub varchar NOT NULL,
        source varchar NOT NULL,
        mode varchar NOT NULL CHECK (mode IN ('real', 'demo')),
        status varchar NOT NULL CHECK (status IN ({_values(RUN_STATUSES)})),
        error_code varchar,
        error_message varchar,
        limits varchar NOT NULL,
        executions integer NOT NULL DEFAULT 0,
        created_at timestamptz NOT NULL,
        started_at timestamptz,
        finished_at timestamptz,
        result varchar
    )""",
    "CREATE INDEX IF NOT EXISTS runs_user_idx ON agents.runs (user_sub, created_at)",
    # T20 : question de chaque run Copilot et verrou d'un run à la fois par utilisateur.
    """CREATE TABLE IF NOT EXISTS agents.copilot_requests (
        run_id varchar PRIMARY KEY,
        question varchar NOT NULL,
        previous_run_id varchar,
        allowed_sources varchar NOT NULL,
        created_at timestamptz NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS agents.copilot_active (
        user_sub varchar PRIMARY KEY,
        run_id varchar NOT NULL,
        created_at timestamptz NOT NULL
    )""",
    f"""CREATE TABLE IF NOT EXISTS retention.proposals (
        proposal_id varchar PRIMARY KEY,
        proposal_version integer NOT NULL,
        status varchar NOT NULL CHECK (status IN ({_values(PROPOSAL_STATUSES)})),
        status_reason varchar,
        customer_key varchar NOT NULL,
        source varchar NOT NULL,
        usage varchar NOT NULL CHECK (usage = 'retention'),
        idempotency_key varchar NOT NULL UNIQUE,
        offer_id varchar NOT NULL,
        offer_version varchar NOT NULL,
        offer_label varchar NOT NULL,
        cost double precision NOT NULL,
        amount_unit varchar NOT NULL,
        rank_score double precision NOT NULL,
        scores varchar NOT NULL,
        rejected_offers varchar NOT NULL,
        not_selected varchar NOT NULL,
        assumption varchar NOT NULL,
        hypothetical_retention_lift double precision NOT NULL,
        lift_is_simulated boolean NOT NULL DEFAULT true,
        rules_version varchar NOT NULL,
        catalog_version varchar NOT NULL,
        rules_fingerprint varchar NOT NULL,
        input_fingerprint varchar NOT NULL,
        input_snapshot varchar NOT NULL,
        is_simulated boolean NOT NULL,
        provenance varchar NOT NULL,
        justification varchar,
        texte_commercial varchar,
        llm_model varchar,
        prompt_version varchar,
        budget_engaged boolean NOT NULL DEFAULT false,
        run_id varchar NOT NULL,
        prepared_by varchar NOT NULL,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS proposals_list_idx ON retention.proposals (source, status, created_at)",
    "CREATE INDEX IF NOT EXISTS proposals_customer_idx ON retention.proposals (customer_key, usage, created_at)",
    "CREATE INDEX IF NOT EXISTS proposals_run_idx ON retention.proposals (run_id)",
    """CREATE TABLE IF NOT EXISTS retention.active_proposals (
        customer_key varchar NOT NULL,
        usage varchar NOT NULL,
        proposal_id varchar NOT NULL,
        created_at timestamptz NOT NULL,
        PRIMARY KEY (customer_key, usage)
    )""",
    """CREATE TABLE IF NOT EXISTS retention.proposal_events (
        event_id varchar PRIMARY KEY,
        proposal_id varchar NOT NULL,
        proposal_version integer NOT NULL,
        event_type varchar NOT NULL,
        actor varchar NOT NULL,
        run_id varchar,
        detail varchar NOT NULL,
        created_at timestamptz NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS proposal_events_idx ON retention.proposal_events (proposal_id, created_at)",
)

#: Exceptions levées par une violation de clé (insertion ou validation concurrente).
CONFLICT_ERRORS = (duckdb.IntegrityError, duckdb.TransactionException, psycopg.errors.IntegrityError)


class AppUnavailable(Exception):
    """Base applicative non configurée ou injoignable."""


class AppDatabase(Database):
    """Connexion applicative : refuse toute requête qui viserait un schéma Gold."""

    def execute(self, query: str, params=()):
        if GOLD_SCHEMAS.search(query):
            raise PermissionError("La connexion applicative n'accède pas aux schémas Gold.")
        return super().execute(query, params)

    @contextmanager
    def transaction(self):
        """Transaction explicite, annulée sur toute exception."""
        if self.postgres:
            with self.connection.transaction():
                yield self
            return
        self.connection.execute("BEGIN TRANSACTION")
        try:
            yield self
        except BaseException:
            self.connection.execute("ROLLBACK")
            raise
        # Un COMMIT refusé (conflit concurrent) est annulé par DuckDB et remonte à l'appelant.
        self.connection.execute("COMMIT")


def now() -> datetime:
    return datetime.now(timezone.utc)


_schema_lock = threading.Lock()
_schema_ready: set[str] = set()


def ensure_schema(db: AppDatabase, target: str) -> None:
    """Création idempotente des schémas et des tables applicatifs (une fois par base et par processus)."""
    with _schema_lock:
        if target in _schema_ready:
            return
        with db.transaction():
            for statement in DDL:
                db.execute(statement)
        _schema_ready.add(target)


@contextmanager
def connect_app(settings: Settings):
    """Connexion en écriture à la base applicative, schéma créé si besoin."""
    if settings.app_database_url:
        try:
            connection = psycopg.connect(settings.app_database_url, row_factory=dict_row, autocommit=True, connect_timeout=5)
        except psycopg.Error as exc:
            raise AppUnavailable("app_unavailable") from exc
        with connection:
            db = AppDatabase(connection, True)
            ensure_schema(db, settings.app_database_url)
            yield db
    elif settings.app_duckdb_path:
        try:
            connection = duckdb.connect(settings.app_duckdb_path)
        except duckdb.Error as exc:
            raise AppUnavailable("app_unavailable") from exc
        with connection:
            db = AppDatabase(connection, False)
            ensure_schema(db, settings.app_duckdb_path)
            yield db
    else:
        raise AppUnavailable("app_not_configured")


@contextmanager
def read_app(settings: Settings):
    """Variante pour les routes : erreurs au format API, sans détail technique."""
    try:
        with connect_app(settings) as db:
            yield db
    except (AppUnavailable, duckdb.Error, psycopg.Error, OSError) as exc:
        raise HTTPException(503, detail={"code": "app_unavailable", "message": "Base applicative indisponible."}) from exc
