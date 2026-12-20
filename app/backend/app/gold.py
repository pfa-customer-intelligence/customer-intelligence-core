"""Accès aux vues Gold T08 et publications T09, en lecture transactionnelle."""

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import duckdb
import psycopg
from fastapi import Depends, HTTPException
from psycopg.rows import dict_row

from app.core.config import Settings, get_settings
from app.core.security import UserContext, require_scope

CUSTOMER_TABLES = {
    "telco": "gold_telco_customers", "kkbox": "gold_kkbox_members",
    "amex": "gold_amex_labels", "bank": "gold_bank_customers",
}
SOURCES = tuple(CUSTOMER_TABLES)


def allowed_sources(user: UserContext, source: str | None = None) -> list[str]:
    if source is not None:
        require_scope(f"source:{source}")(user)
        return [source]
    allowed = [item for item in SOURCES if "*" in user.scopes or f"source:{item}" in user.scopes]
    if not allowed:
        raise HTTPException(403, detail={"code": "forbidden_scope", "message": "Aucun périmètre de données autorisé."})
    return allowed


class Database:
    def __init__(self, connection, postgres: bool):
        self.connection = connection
        self.postgres = postgres

    def execute(self, query: str, params=()):
        return self.connection.execute(query.replace("?", "%s") if self.postgres else query, params)

    def rows(self, query: str, params=()) -> list[dict]:
        cursor = self.execute(query, params)
        result = cursor.fetchall()
        if self.postgres:
            return result
        columns = [column[0] for column in cursor.description]
        return [dict(zip(columns, row)) for row in result]

    def one(self, query: str, params=()) -> dict | None:
        rows = self.rows(query, params)
        return rows[0] if rows else None

    def has_relation(self, schema: str, table: str) -> bool:
        return self.one("SELECT table_name FROM information_schema.tables WHERE table_schema=? AND table_name=?", (schema, table)) is not None


@contextmanager
def connect(settings: Settings, *, write=False):
    if settings.gold_database_url:
        with psycopg.connect(settings.gold_database_url, row_factory=dict_row, connect_timeout=5) as connection:
            if not write:
                connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            yield Database(connection, True)
    elif settings.gold_duckdb_path:
        with duckdb.connect(settings.gold_duckdb_path, read_only=not write) as connection:
            connection.execute("BEGIN TRANSACTION")
            try:
                yield Database(connection, False)
                connection.execute("COMMIT")
            except BaseException:
                connection.execute("ROLLBACK")
                raise
    else:
        raise HTTPException(503, detail={"code": "gold_unavailable", "message": "Connexion Gold non configurée."})


@contextmanager
def read_gold(settings: Settings):
    try:
        with connect(settings) as db:
            yield db
    except (duckdb.Error, psycopg.Error, OSError) as exc:
        raise HTTPException(503, detail={"code": "gold_unavailable", "message": "Données Gold indisponibles."}) from exc


def publications(db: Database, sources: list[str]) -> dict[str, dict]:
    placeholders = ",".join("?" for _ in sources)
    rows = db.rows(f"""SELECT p.source, p.batch_id, p.published_at, b.origin AS data_origin
        FROM publish.v_published_batches v
        JOIN publish.published_batch p ON p.source=v.source AND p.batch_id=v.batch_id AND p.batch_pk=v.batch_pk
        JOIN ingestion.batches b ON b.batch_pk=v.batch_pk AND b.source=v.source AND b.batch_id=v.batch_id
        WHERE p.source IN ({placeholders}) AND b.status='succeeded'""", sources)
    return {row["source"]: row for row in rows}


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def is_stale(value, settings: Settings) -> bool:
    return value is None or utc(value) < datetime.now(timezone.utc) - timedelta(days=settings.freshness_days)


def publication_status(row: dict, settings: Settings) -> dict:
    return {**row, "status": "stale" if is_stale(row["published_at"], settings) else "available"}


def get_gold_settings(settings: Settings = Depends(get_settings)) -> Settings:
    return settings
