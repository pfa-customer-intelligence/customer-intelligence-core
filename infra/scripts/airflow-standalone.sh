#!/bin/bash
# `airflow standalone` reste actif quand son ordonnanceur s'arrête (coupure de PostgreSQL par exemple).
# Ce script sort alors en erreur, et Docker relance le conteneur (restart: unless-stopped).
# Le fichier PID laissé par l'exécution précédente empêcherait le serveur web de redémarrer.
rm -f "${AIRFLOW_HOME:-/opt/airflow}/airflow-webserver.pid"
airflow standalone &
pid=$!
vu=
while kill -0 "$pid" 2>/dev/null; do
  sleep "${AIRFLOW_WATCH_SECONDS:-10}"
  if for enfant in $(cat /proc/"$pid"/task/*/children 2>/dev/null); do
       tr '\0' ' ' < "/proc/$enfant/cmdline"
     done 2>/dev/null | grep -q 'airflow scheduler'; then
    vu=1
  elif [ -n "$vu" ]; then
    echo "Ordonnanceur Airflow arrêté : sortie pour redémarrage du conteneur" >&2
    exit 1
  fi
done
exit 1
