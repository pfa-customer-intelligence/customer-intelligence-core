#!/bin/sh
# À lancer après la première publication Gold (les vues du Copilot exigent les tables) et les métriques des modèles.
set -eu
cd "$(dirname "$0")/../.."
val() { sed -n "s/^$1=//p" .env | tail -1; }
db=$(val POSTGRES_DB); db=${db:-customer_intelligence}
password=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n')
run() { docker compose exec -T postgres psql -q -v ON_ERROR_STOP=1 -U "$(val POSTGRES_USER)" -d "$db" "$@"; }
run < infra/sql/copilot_reader.sql
run <<SQL
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='copilot_app') THEN CREATE ROLE copilot_app LOGIN; END IF;
END \$\$;
ALTER ROLE copilot_app PASSWORD '$password';
GRANT copilot_reader TO copilot_app;
ALTER ROLE copilot_app SET default_transaction_read_only = on;
SQL
sed -i.bak '/^COPILOT_DATABASE_URL=/d' .env && rm .env.bak
echo "COPILOT_DATABASE_URL=postgresql://copilot_app:$password@postgres:5432/$db" >> .env
echo "Copilot activé. Relancer : docker compose ... up -d api"
