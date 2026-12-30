"""Régressions T28 : exports depuis le client web autorisé, sauvegarde et restauration de PostgreSQL.

La restauration s'exécute sur le serveur PostgreSQL jetable de ``T28_POSTGRES_ADMIN_URL`` (super-utilisateur) :
le test y crée puis supprime les rôles et les bases de T27, et refuse un serveur où ils existent déjà.
"""

import os
import subprocess
import tempfile
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from app.appdb import connect_app
from app.core.config import Settings
from infra.recette import postgres_roundtrip
from tests.conftest import auth_header

ROOT = Path(__file__).resolve().parents[3]
CHECK = ROOT / "infra/recette/restore_check.sql"
ADMIN_URL = os.environ.get("T28_POSTGRES_ADMIN_URL")
ROLES = ("ci_app", "ci_gold_reader", "ci_monitor", "ci_airflow", "ci_keycloak")


@pytest.mark.parametrize("origin,status", [
    ("http://localhost:5173", 200),
    ("http://untrusted.example", 400),
])
def test_export_cors_preflight(client, origin, status):
    response = client.options("/api/v1/exports", headers={
        "Origin": origin,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization, content-type, idempotency-key",
    })
    assert response.status_code == status
    if status == 200:
        assert response.headers["access-control-allow-origin"] == origin
        assert "idempotency-key" in response.headers["access-control-allow-headers"].lower()
    else:
        assert "access-control-allow-origin" not in response.headers


def test_jwks_outage_recovers_without_api_restart(client, token_factory, jwks_client, monkeypatch):
    headers = auth_header(token_factory(roles=["analyst"], scopes=["source:telco"]))
    url = "/api/v1/customers?source=telco"
    monkeypatch.setattr(jwks_client, "unavailable", True)
    outage = client.get(url, headers=headers)
    assert (outage.status_code, outage.json()["error"]["code"]) == (503, "auth_service_unavailable")

    monkeypatch.setattr(jwks_client, "unavailable", False)
    assert client.get(url, headers=headers).status_code == 200


@pytest.fixture()
def server(monkeypatch, tmp_path):
    """Serveur jetable avec les rôles de T27. Rend une base vide et la fonction ``url(base, rôle)``."""
    if not ADMIN_URL:
        pytest.skip("T28_POSTGRES_ADMIN_URL requis (serveur PostgreSQL jetable)")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    admin = conninfo_to_dict(ADMIN_URL)
    for option, variable in {"host": "PGHOST", "port": "PGPORT", "user": "PGUSER", "password": "PGPASSWORD"}.items():
        if admin.get(option):
            monkeypatch.setenv(variable, str(admin[option]))
    source, password = f"t28_test_{uuid4().hex[:12]}", uuid4().hex

    with psycopg.connect(ADMIN_URL, autocommit=True) as connection:
        if connection.execute("""SELECT rolname FROM pg_roles WHERE rolname = ANY(%s)
                UNION ALL SELECT datname FROM pg_database WHERE datname IN ('airflow', 'keycloak')""",
                              (list(ROLES),)).fetchone():
            pytest.fail("rôles ou bases de T27 déjà présents : utiliser un serveur jetable")
        existing = {name for name, in connection.execute("SELECT datname FROM pg_database")}
        connection.execute(f"CREATE DATABASE {source}")
        try:
            secrets = {f"{name}_DB_PASSWORD": password for name in ("APP", "GOLD", "MONITOR", "AIRFLOW", "KEYCLOAK")}
            subprocess.run(["sh", str(ROOT / "infra/postgres/init-roles.sh")], check=True, stdout=subprocess.DEVNULL,
                           env={**os.environ, **secrets, "POSTGRES_USER": admin["user"], "POSTGRES_DB": source})
            yield source, lambda database, role=None: make_conninfo(
                ADMIN_URL, dbname=database, **({"user": role, "password": password} if role else {}))
        finally:
            for name, in connection.execute("SELECT datname FROM pg_database").fetchall():
                if name not in existing and (name in (source, "airflow", "keycloak") or name.startswith("t28_restore_")):
                    connection.execute(f"DROP DATABASE {name} WITH (FORCE)")
            for role in ROLES:
                connection.execute(f"DROP ROLE IF EXISTS {role}")


@pytest.fixture()
def published(server):
    """Base T27 avec les tables des pipelines et de l'application, un lot staging et sa table gold."""
    source, url = server
    with psycopg.connect(url(source), autocommit=True) as connection:
        for script in ("pipelines/ingestion/schema.sql", "pipelines/airflow/schema.sql"):
            connection.execute((ROOT / script).read_text(encoding="utf-8"))
        connection.execute("""
            CREATE TABLE staging.stg_test (customer_key text, amount numeric);
            INSERT INTO staging.stg_test VALUES ('telco:1', 10), ('telco:2', 20), ('telco:2', 20);
            CREATE TABLE gold.gold_test AS SELECT * FROM staging.stg_test;
            CREATE VIEW gold.v_test AS SELECT customer_key FROM gold.gold_test WHERE amount > 10;
        """)
    open_app(url(source, "ci_app"))
    return source, url


def open_app(url):
    with connect_app(Settings(environment="test", app_database_url=url)) as db:
        return db.one("SELECT count(*) AS n FROM retention.proposals")["n"]


def fingerprint(database):
    return postgres_roundtrip.fingerprint(database, CHECK)


def test_restored_database_accepts_the_application_account(published):
    source, url = published
    with psycopg.connect(url(source), autocommit=True) as connection:
        connection.execute(f"""
            REVOKE ALL ON DATABASE {source} FROM PUBLIC;
            GRANT CONNECT ON DATABASE {source} TO ci_app, ci_gold_reader WITH GRANT OPTION;
            ALTER DATABASE {source} SET search_path = "$user", public;
            ALTER DATABASE {source} SET work_mem = '8MB';
            ALTER ROLE ci_app IN DATABASE {source} SET statement_timeout = '30s';
            SET SESSION AUTHORIZATION ci_app;
            GRANT CONNECT ON DATABASE {source} TO ci_monitor;
        """)
    result = postgres_roundtrip.roundtrip(source, CHECK)
    restored = result["restored_database"]
    assert result["matched"] is True
    assert open_app(url(restored, "ci_app")) == 0
    with psycopg.connect(url(restored, "ci_monitor")) as connection:
        assert connection.execute("SHOW work_mem").fetchone() == ("8MB",)
        assert connection.execute("SHOW search_path").fetchone() == ('"$user", public',)
    with psycopg.connect(url(restored, "ci_app")) as connection:
        assert connection.execute("SHOW statement_timeout").fetchone() == ("30s",)
    with pytest.raises(psycopg.OperationalError, match="permission denied for database"):
        psycopg.connect(url(restored, "ci_keycloak"))


@pytest.mark.parametrize("change,expected", [
    ("DELETE FROM staging.stg_test WHERE amount = 10", ["contenu : staging.stg_test"]),
    ("UPDATE staging.stg_test SET amount = 11 WHERE amount = 10", ["contenu : staging.stg_test"]),
    ("DELETE FROM gold.gold_test WHERE amount = 10", ["contenu : gold.gold_test"]),
    ("UPDATE gold.gold_test SET amount = 11 WHERE amount = 10", ["contenu : gold.gold_test"]),
    ("REVOKE CREATE ON DATABASE {database} FROM ci_app", ["droit de la base : ci_app CREATE"]),
    ("ALTER DATABASE {database} SET work_mem = '8MB'", ["réglage de la base : tous work_mem"]),
    ("CREATE OR REPLACE VIEW gold.v_test AS SELECT customer_key FROM gold.gold_test",
     ["définition de vue : gold.v_test"]),
    ("SELECT nextval('ingestion.batches_batch_pk_seq')", ["séquence : ingestion.batches_batch_pk_seq"]),
    ("REVOKE SELECT ON gold.gold_test FROM ci_gold_reader", ["propriétaire et droits : gold.gold_test"]),
    ("REVOKE USAGE ON SCHEMA gold FROM ci_gold_reader", ["schéma : gold"]),
    ("ALTER DEFAULT PRIVILEGES IN SCHEMA events REVOKE SELECT ON TABLES FROM ci_monitor",
     ["droits par défaut : {admin} events r"]),
])
def test_check_names_the_object_that_differs(published, change, expected):
    source, url = published
    before = fingerprint(source)
    with psycopg.connect(url(source), autocommit=True) as connection:
        admin = connection.info.user
        connection.execute(change.format(database=source))
    after = fingerprint(source)
    assert after != before
    assert postgres_roundtrip.differences(before, after) == [item.format(admin=admin) for item in expected]


def test_check_ignores_physical_order(published):
    source, url = published
    before = fingerprint(source)
    with psycopg.connect(url(source), autocommit=True) as connection:
        connection.execute("""CREATE TEMP TABLE copie AS SELECT * FROM gold.gold_test;
            TRUNCATE gold.gold_test; INSERT INTO gold.gold_test SELECT * FROM copie ORDER BY amount DESC""")
    assert fingerprint(source) == before


def test_roundtrip_without_published_batch(server):
    source, url = server
    result = postgres_roundtrip.roundtrip(source, CHECK)
    assert result["matched"] is True
    assert open_app(url(result["restored_database"], "ci_app")) == 0
