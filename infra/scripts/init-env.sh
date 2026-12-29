#!/bin/sh
# Crée .env avec des secrets aléatoires propres à la machine. N'écrase jamais un fichier existant.
set -eu
cd "$(dirname "$0")/../.."
[ ! -e .env ] || { echo ".env existe déjà : inchangé (voir infra/README.md)." >&2; exit 1; }
secret() { od -An -N16 -tx1 /dev/urandom | tr -d ' \n'; }
umask 077
{
  echo "POSTGRES_USER=ci_admin"
  echo "MINIO_ROOT_USER=ci_minio_admin"
  echo "MINIO_ACCESS_KEY=ci_transfer"
  echo "KEYCLOAK_ADMIN=admin"
  for name in POSTGRES_PASSWORD APP_DB_PASSWORD GOLD_DB_PASSWORD MONITOR_DB_PASSWORD AIRFLOW_DB_PASSWORD KEYCLOAK_DB_PASSWORD \
              MINIO_ROOT_PASSWORD MINIO_SECRET_KEY KEYCLOAK_ADMIN_PASSWORD GRAFANA_ADMIN_PASSWORD; do
    echo "$name=$(secret)"
  done
} > .env
echo ".env créé."
