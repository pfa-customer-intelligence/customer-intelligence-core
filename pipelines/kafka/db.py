"""Connexion PostgreSQL et schéma `events` (T07)."""

import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.conninfo import make_conninfo

SCHEMA_FILE = Path(__file__).with_name("schema.sql")


def connect(dsn=None):
    """Connexion en autocommit. Sans DSN : POSTGRES_DSN, sinon POSTGRES_* (environnement ou .env racine)."""
    load_dotenv(Path(__file__).resolve().parents[2] / ".env", encoding="utf-8-sig")
    dsn = dsn or os.getenv("POSTGRES_DSN")
    if dsn is None:
        user, password = os.getenv("POSTGRES_USER"), os.getenv("POSTGRES_PASSWORD")
        if not user or not password:
            raise ValueError("Renseigner POSTGRES_USER et POSTGRES_PASSWORD dans .env.")
        dsn = make_conninfo(
            host=os.getenv("POSTGRES_HOST", "localhost"),
            port=os.getenv("POSTGRES_PORT", "5432"),
            dbname=os.getenv("POSTGRES_DB", "customer_intelligence"),
            user=user,
            password=password,
        )
    return psycopg.connect(dsn, autocommit=True, client_encoding="utf8")


def apply_schema(conn):
    conn.execute(SCHEMA_FILE.read_text(encoding="utf-8"))
