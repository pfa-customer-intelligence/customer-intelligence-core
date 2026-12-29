#!/bin/sh
# Exécuté une seule fois, à la création du volume PostgreSQL : comptes à droits limités.
set -eu
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" \
  -v app="$APP_DB_PASSWORD" -v gold="$GOLD_DB_PASSWORD" -v mon="$MONITOR_DB_PASSWORD" \
  -v air="$AIRFLOW_DB_PASSWORD" -v kc="$KEYCLOAK_DB_PASSWORD" -v db="$POSTGRES_DB" <<'SQL'
CREATE ROLE ci_app LOGIN PASSWORD :'app';
CREATE ROLE ci_gold_reader LOGIN PASSWORD :'gold';
ALTER ROLE ci_gold_reader SET default_transaction_read_only = on;
CREATE ROLE ci_monitor LOGIN PASSWORD :'mon';
ALTER ROLE ci_monitor SET default_transaction_read_only = on;
CREATE ROLE ci_airflow LOGIN PASSWORD :'air';
CREATE DATABASE airflow OWNER ci_airflow;
CREATE ROLE ci_keycloak LOGIN PASSWORD :'kc';
CREATE DATABASE keycloak OWNER ci_keycloak;

-- Base applicative : ci_app possède ses schémas (CREATE requis par CREATE SCHEMA IF NOT EXISTS).
GRANT CREATE ON DATABASE :"db" TO ci_app;
CREATE SCHEMA agents AUTHORIZATION ci_app;
CREATE SCHEMA retention AUTHORIZATION ci_app;
CREATE SCHEMA ops AUTHORIZATION ci_app;
-- Tables de checkpoints LangGraph (schéma agents).
ALTER ROLE ci_app SET search_path = agents, public;

-- Schémas remplis par les pipelines : lecture seule, y compris pour les objets créés plus tard.
CREATE SCHEMA gold;
CREATE SCHEMA publish;
CREATE SCHEMA ingestion;
CREATE SCHEMA app_read;
CREATE SCHEMA events;
GRANT USAGE ON SCHEMA gold, publish, ingestion, app_read TO ci_gold_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA gold, publish, ingestion, app_read GRANT SELECT ON TABLES TO ci_gold_reader;
GRANT USAGE ON SCHEMA publish, ingestion, events, agents TO ci_monitor;
ALTER DEFAULT PRIVILEGES IN SCHEMA publish, ingestion, events GRANT SELECT ON TABLES TO ci_monitor;
ALTER DEFAULT PRIVILEGES FOR ROLE ci_app IN SCHEMA agents GRANT SELECT ON TABLES TO ci_monitor;
SQL
