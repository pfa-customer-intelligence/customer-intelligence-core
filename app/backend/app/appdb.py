"""Base applicative en écriture (T21, étendue T22) : schémas ``agents`` et ``retention``.

La connexion suit le modèle de ``gold.connect`` : PostgreSQL (``APP_DATABASE_URL``,
compte d'écriture limité au schéma applicatif) ou DuckDB local (``APP_DUCKDB_PATH``,
développement et tests seulement). Elle est distincte de la connexion Gold, qui
reste en lecture seule ; aucune requête de cette connexion ne vise un schéma Gold.

T22 ajoute la migration d'une base T21 existante : les propositions, versions et
événements sont préservés, la contrainte de statut est étendue aux décisions du
manager, et les tables de décision, d'engagement et de CRM sont créées.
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

APP_SCHEMAS = ("agents", "retention", "ops")
GOLD_SCHEMAS = re.compile(r"\b(gold|publish|ingestion|app_read)\s*\.", re.IGNORECASE)

RUN_KINDS = ("retention", "copilot")
RUN_STATUSES = ("queued", "running", "succeeded", "failed", "no_eligible")
# T22 ajoute les décisions du manager ; T21 ne produit toujours que preparee/en_attente.
PROPOSAL_STATUSES = ("preparee", "en_attente", "approuvee", "refusee", "a_reexaminer")
DECISION_STATUSES = ("approuvee", "refusee", "a_reexaminer")
FINAL_DECISION_STATUSES = ("approuvee", "refusee")
RUN_MODES = ("real", "demo")
TICKET_STATUSES = ("ouvert", "en_cours", "clos")
TICKET_PRIORITIES = ("basse", "moyenne", "haute")

#: Colonnes T21 copiées telles quelles lors de la reconstruction DuckDB.
PROPOSAL_BASE_COLUMNS = (
    "proposal_id", "proposal_version", "status", "status_reason", "customer_key", "source", "usage",
    "idempotency_key", "offer_id", "offer_version", "offer_label", "cost", "amount_unit", "rank_score",
    "scores", "rejected_offers", "not_selected", "assumption", "hypothetical_retention_lift",
    "lift_is_simulated", "rules_version", "catalog_version", "rules_fingerprint", "input_fingerprint",
    "input_snapshot", "is_simulated", "provenance", "justification", "texte_commercial", "llm_model",
    "prompt_version", "budget_engaged", "run_id", "prepared_by", "created_at", "updated_at",
)


def _values(items):
    return ",".join(f"'{item}'" for item in items)


PROPOSAL_TABLE = f"""CREATE TABLE IF NOT EXISTS retention.proposals (
    proposal_id varchar PRIMARY KEY,
    proposal_version integer NOT NULL,
    status varchar NOT NULL CONSTRAINT proposals_t22_status_check CHECK (status IN ({_values(PROPOSAL_STATUSES)})),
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
)"""

DDL = (
    "CREATE SCHEMA IF NOT EXISTS agents",
    "CREATE SCHEMA IF NOT EXISTS retention",
    f"""CREATE TABLE IF NOT EXISTS agents.runs (
        run_id varchar PRIMARY KEY,
        kind varchar NOT NULL CHECK (kind IN ({_values(RUN_KINDS)})),
        user_sub varchar NOT NULL,
        source varchar NOT NULL,
        mode varchar NOT NULL CHECK (mode IN ({_values(RUN_MODES)})),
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
    PROPOSAL_TABLE,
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
    # T22 : décision (manager), engagement, ticket unique et suivi CRM.
    """CREATE TABLE IF NOT EXISTS retention.proposal_decisions (
        decision_id varchar PRIMARY KEY,
        proposal_id varchar NOT NULL,
        proposal_version integer NOT NULL,
        decision varchar NOT NULL,
        decided_by varchar NOT NULL,
        decided_at timestamptz NOT NULL,
        reason varchar,
        budget_amount double precision NOT NULL DEFAULT 0,
        amount_unit varchar NOT NULL,
        budget_engaged boolean NOT NULL DEFAULT false,
        idempotency_key varchar NOT NULL UNIQUE,
        error_code varchar,
        error_detail varchar,
        created_at timestamptz NOT NULL,
        UNIQUE (proposal_id, proposal_version)
    )""",
    "CREATE INDEX IF NOT EXISTS decisions_proposal_idx ON retention.proposal_decisions (proposal_id, created_at)",
    """CREATE TABLE IF NOT EXISTS retention.tickets (
        ticket_id varchar PRIMARY KEY,
        proposal_id varchar NOT NULL UNIQUE,
        decision_id varchar NOT NULL,
        source varchar NOT NULL,
        customer_key varchar NOT NULL,
        owner varchar NOT NULL,
        due_at timestamptz NOT NULL,
        priority varchar NOT NULL,
        status varchar NOT NULL,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS retention.ticket_events (
        ticket_event_id varchar PRIMARY KEY,
        ticket_id varchar NOT NULL,
        event_type varchar NOT NULL,
        actor varchar NOT NULL,
        detail varchar NOT NULL,
        created_at timestamptz NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS ticket_events_idx ON retention.ticket_events (ticket_id, created_at)",
    # T22 : plafonds par source ; la campagne T23 ajoute son propre plafond.
    """CREATE TABLE IF NOT EXISTS retention.budget_caps (
        source varchar PRIMARY KEY,
        cap_amount double precision NOT NULL CHECK (cap_amount >= 0),
        amount_unit varchar NOT NULL DEFAULT 'source',
        updated_by varchar,
        updated_at timestamptz
    )""",
    # T22 : résultats de contact saisis dans le CRM (toujours simulés, aucun contact réel).
    """CREATE TABLE IF NOT EXISTS retention.ticket_results (
        result_id varchar PRIMARY KEY,
        ticket_id varchar NOT NULL,
        proposal_id varchar NOT NULL,
        outcome varchar NOT NULL,
        comment varchar,
        is_simulated boolean NOT NULL DEFAULT true,
        actor varchar NOT NULL,
        created_at timestamptz NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS ticket_results_idx ON retention.ticket_results (ticket_id, created_at)",
    # T23 : campagnes (une source, un segment, un budget) et leur historique.
    "ALTER TABLE retention.proposals ADD COLUMN IF NOT EXISTS campaign_id varchar",
    "CREATE INDEX IF NOT EXISTS proposals_campaign_idx ON retention.proposals (campaign_id)",
    """CREATE TABLE IF NOT EXISTS retention.campaigns (
        campaign_id varchar PRIMARY KEY,
        name varchar NOT NULL,
        source varchar NOT NULL,
        segment varchar NOT NULL,
        budget_amount double precision NOT NULL CHECK (budget_amount >= 0),
        amount_unit varchar NOT NULL DEFAULT 'source',
        status varchar NOT NULL CHECK (status IN ('brouillon', 'active', 'cloturee')),
        created_by varchar NOT NULL,
        created_at timestamptz NOT NULL,
        updated_at timestamptz NOT NULL
    )""",
    "ALTER TABLE retention.campaigns ADD COLUMN IF NOT EXISTS starts_at timestamptz",
    "ALTER TABLE retention.campaigns ADD COLUMN IF NOT EXISTS ends_at timestamptz",
    "ALTER TABLE retention.campaigns ADD COLUMN IF NOT EXISTS owner varchar",
    "ALTER TABLE retention.campaigns ADD COLUMN IF NOT EXISTS eligible_offers varchar DEFAULT '[]'",
    "CREATE INDEX IF NOT EXISTS campaigns_source_idx ON retention.campaigns (source, status, created_at)",
    "UPDATE retention.campaigns SET eligible_offers='[]' WHERE eligible_offers IS NULL",
    """CREATE TABLE IF NOT EXISTS retention.campaign_events (
        campaign_event_id varchar PRIMARY KEY,
        campaign_id varchar NOT NULL,
        event_type varchar NOT NULL,
        actor varchar NOT NULL,
        detail varchar NOT NULL,
        created_at timestamptz NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS campaign_events_idx ON retention.campaign_events (campaign_id, created_at)",
    # T24 : exports filtres figes et journal d'audit des actions sensibles.
    "CREATE SCHEMA IF NOT EXISTS ops",
    """CREATE TABLE IF NOT EXISTS ops.exports (
        export_id varchar PRIMARY KEY,
        idempotency_key varchar NOT NULL UNIQUE,
        actor varchar NOT NULL,
        resource varchar NOT NULL CHECK (resource IN ('customers', 'proposals', 'indicators')),
        format varchar NOT NULL CHECK (format IN ('csv', 'json')),
        filters varchar NOT NULL,
        source_scope varchar NOT NULL,
        columns varchar NOT NULL,
        row_count integer NOT NULL,
        sha256 varchar NOT NULL,
        content varchar NOT NULL,
        created_at timestamptz NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS exports_actor_idx ON ops.exports (actor, created_at)",
    """CREATE TABLE IF NOT EXISTS ops.audit_events (
        event_id varchar PRIMARY KEY,
        export_id varchar,
        event_type varchar NOT NULL,
        actor varchar NOT NULL,
        source_scope varchar NOT NULL,
        detail varchar NOT NULL,
        created_at timestamptz NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS audit_events_created_idx ON ops.audit_events (created_at)",
    "CREATE INDEX IF NOT EXISTS audit_events_export_idx ON ops.audit_events (export_id, created_at)",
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


def _upgrade_proposals(db: AppDatabase) -> None:
    """Met à niveau une base T21 : préserve les lignes et étend les statuts autorisés.

    PostgreSQL modifie la contrainte en place. DuckDB ne sait pas retirer une contrainte :
    les index sont supprimés, la table est renommée, recréée avec le schéma T22 puis les
    lignes T21 sont copiées à l'identique. Les index sont recréés par le DDL.
    """
    if not db.has_relation("retention", "proposals"):
        return
    if db.postgres:
        if db.one("""SELECT 1 FROM pg_constraint WHERE conrelid='retention.proposals'::regclass
            AND conname='proposals_t22_status_check'"""):
            return
        db.execute("ALTER TABLE retention.proposals DROP CONSTRAINT IF EXISTS proposals_status_check")
        db.execute(f"""ALTER TABLE retention.proposals ADD CONSTRAINT proposals_t22_status_check
            CHECK (status IN ({_values(PROPOSAL_STATUSES)}))""")
        return
    constraint = db.one("""SELECT constraint_text FROM duckdb_constraints()
        WHERE schema_name='retention' AND table_name='proposals' AND constraint_type='CHECK'
          AND constraint_text LIKE '%status%IN%'""")
    if constraint and all(f"'{status}'" in constraint["constraint_text"] for status in PROPOSAL_STATUSES):
        return
    columns = {row["column_name"] for row in db.rows(
        "SELECT column_name FROM information_schema.columns WHERE table_schema='retention' AND table_name='proposals'")}
    if not {"proposal_id", "status"} <= columns:
        return
    for index in db.rows("SELECT index_name FROM duckdb_indexes() WHERE schema_name='retention' AND table_name='proposals'"):
        name = index["index_name"].replace('"', '""')
        db.execute(f'DROP INDEX IF EXISTS retention."{name}"')
    db.execute("ALTER TABLE retention.proposals RENAME TO proposals_t21")
    db.execute(PROPOSAL_TABLE)
    common = [column for column in PROPOSAL_BASE_COLUMNS if column in columns]
    names = ", ".join(common)
    db.execute(f"INSERT INTO retention.proposals ({names}) SELECT {names} FROM retention.proposals_t21")
    db.execute("DROP TABLE retention.proposals_t21")


_schema_lock = threading.Lock()
_duckdb_connection_lock = threading.RLock()
_schema_ready: set[str] = set()


def ensure_schema(db: AppDatabase, target: str) -> None:
    """Création idempotente et migration d'une base T21 (une fois par base et par processus)."""
    with _schema_lock:
        if target in _schema_ready:
            return
        with db.transaction():
            if db.postgres:
                db.execute("SELECT pg_advisory_xact_lock(19221)")
            db.execute(DDL[0])
            db.execute(DDL[1])
            _upgrade_proposals(db)
            for statement in DDL[2:]:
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
            # Opening and closing a local file may race on Windows.
            with _duckdb_connection_lock:
                connection = duckdb.connect(settings.app_duckdb_path)
        except duckdb.Error as exc:
            raise AppUnavailable("app_unavailable") from exc
        try:
            db = AppDatabase(connection, False)
            ensure_schema(db, settings.app_duckdb_path)
            yield db
        finally:
            with _duckdb_connection_lock:
                connection.close()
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
