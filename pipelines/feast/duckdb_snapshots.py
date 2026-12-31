"""Snapshots ``kkbox_behavior_v1`` calculés avec DuckDB sur les fichiers Parquet de l'historique.

Même calcul que ``gold.py`` en mode ``replay`` : fenêtre des 30 jours UTC qui précèdent le jour de
``prediction_at``, ``available_at = observed_through``, variables à 0 pour un client présent sans
activité, aucun snapshot pour un client absent des tables. PostgreSQL n'est pas utilisé : l'historique
complet des journaux (plusieurs centaines de millions de lignes) n'y est pas chargé.
``test_duckdb_snapshots.py`` compare les deux calculs.

La sortie se lit avec ``extract.py --snapshots``, qui applique la politique de fraîcheur.

    python -m pipelines.feast.duckdb_snapshots --requests demandes.parquet \\
        --transactions transactions_clean.parquet --user-logs user_logs/ \\
        --batch-id kkbox-historique --output snapshots.parquet

``--transactions`` : ``msno``, ``transaction_date``, ``actual_amount_paid``. ``--user-logs`` : fichier ou
dossier Parquet avec ``msno``, ``date``, ``total_secs``.
"""

import argparse
import tempfile
from pathlib import Path

import duckdb

from .feature_definitions import FEATURE_VERSION
from .gold import OBSERVATION_WINDOW_DAYS

MEMORY_LIMIT = "4GB"
KEY_PREFIX = "kkbox:"

#: Une ligne par client et par jour de demande : deux demandes du même jour ont le même snapshot.
SNAPSHOT_SQL = f"""
WITH requests AS (
    SELECT DISTINCT customer_key, substr(customer_key, {len(KEY_PREFIX) + 1}) AS msno,
           (prediction_at AT TIME ZONE 'UTC')::DATE AS end_day
    FROM read_parquet($requests)
), bounds AS (
    SELECT min(end_day) - {OBSERVATION_WINDOW_DAYS} AS low, max(end_day) AS high FROM requests
), window_transactions AS (
    SELECT r.customer_key, r.end_day, count(*)::DOUBLE AS transaction_count_30d,
           sum(t.actual_amount_paid)::DOUBLE AS paid_amount_30d
    FROM requests AS r
    JOIN (SELECT msno, transaction_date::DATE AS day, actual_amount_paid FROM read_parquet($transactions)
          WHERE transaction_date >= (SELECT low FROM bounds) AND transaction_date < (SELECT high FROM bounds)) AS t
      ON t.msno = r.msno AND t.day >= r.end_day - {OBSERVATION_WINDOW_DAYS} AND t.day < r.end_day
    GROUP BY ALL
), window_logs AS (
    SELECT r.customer_key, r.end_day, count(DISTINCT l.day)::DOUBLE AS listening_days_30d,
           sum(l.total_secs)::DOUBLE AS listening_seconds_30d
    FROM requests AS r
    JOIN (SELECT msno, date::DATE AS day, total_secs FROM read_parquet($logs)
          WHERE date >= (SELECT low FROM bounds) AND date < (SELECT high FROM bounds)) AS l
      ON l.msno = r.msno AND l.day >= r.end_day - {OBSERVATION_WINDOW_DAYS} AND l.day < r.end_day
    GROUP BY ALL
), paying AS (
    SELECT DISTINCT msno FROM requests SEMI JOIN read_parquet($transactions) AS t USING (msno)
), present AS (
    SELECT msno FROM paying
    UNION
    SELECT msno FROM (SELECT DISTINCT msno FROM requests ANTI JOIN paying USING (msno)) AS silent
    SEMI JOIN read_parquet($logs) AS l USING (msno)
)
SELECT r.customer_key,
       timezone('UTC', r.end_day::TIMESTAMP) AS observed_through,
       timezone('UTC', r.end_day::TIMESTAMP) AS available_at,
       $batch::VARCHAR AS batch_id,
       '{FEATURE_VERSION}' AS feature_version,
       COALESCE(t.transaction_count_30d, 0) AS transaction_count_30d,
       COALESCE(t.paid_amount_30d, 0) AS paid_amount_30d,
       COALESCE(l.listening_days_30d, 0) AS listening_days_30d,
       COALESCE(l.listening_seconds_30d, 0) AS listening_seconds_30d
FROM requests AS r
SEMI JOIN present USING (msno)
LEFT JOIN window_transactions AS t ON t.customer_key = r.customer_key AND t.end_day = r.end_day
LEFT JOIN window_logs AS l ON l.customer_key = r.customer_key AND l.end_day = r.end_day
"""


def compute_snapshots(requests: Path, transactions: Path, user_logs: Path, batch_id: str, output: Path,
                      memory_limit: str = MEMORY_LIMIT, threads: int = 6) -> int:
    """Écrit les snapshots des demandes et renvoie leur nombre."""
    if not batch_id.strip():
        raise ValueError("Chaque snapshot doit référencer un lot.")
    logs = str(Path(user_logs) / "*.parquet") if Path(user_logs).is_dir() else str(user_logs)
    with tempfile.TemporaryDirectory(prefix="duckdb-", dir=Path(output).parent) as temporary:
        connection = duckdb.connect()
        connection.execute(f"SET memory_limit='{memory_limit}'; SET threads={threads}; SET TimeZone='UTC'; "
                           f"SET temp_directory='{temporary}'; SET preserve_insertion_order=false")
        invalid = connection.execute(
            "SELECT count(*) FROM read_parquet($requests) WHERE customer_key IS NULL OR prediction_at IS NULL "
            f"OR NOT starts_with(customer_key, '{KEY_PREFIX}')", {"requests": str(requests)}).fetchone()[0]
        if invalid:
            raise ValueError(f"{invalid} demande(s) sans clé KKBox ou sans date.")
        connection.execute(f"COPY ({SNAPSHOT_SQL}) TO '{output}' (FORMAT parquet)",
                           {"requests": str(requests), "transactions": str(transactions), "logs": logs,
                            "batch": batch_id})
        rows = connection.execute(f"SELECT count(*) FROM '{output}'").fetchone()[0]
        connection.close()
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("requests", "transactions", "user-logs", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--batch-id", required=True, help="Nom du lot d'historique, porté par chaque snapshot.")
    args = parser.parse_args()
    output = args.output.resolve()
    if output.is_relative_to(Path(__file__).resolve().parents[2]):
        parser.error("La sortie contenant des clés clients doit être hors du dépôt.")
    if output.exists():
        parser.error("Utiliser un nouveau fichier de sortie.")
    try:
        rows = compute_snapshots(args.requests, args.transactions, args.user_logs, args.batch_id, output)
    except ValueError as error:
        parser.error(str(error))
    print(f"Snapshots : {rows}")


if __name__ == "__main__":
    main()
