"""Variables ``kkbox_behavior_v2`` calculées avec DuckDB sur l'historique KKBox en Parquet (T37).

**Règle unique : seules les lignes datées avant le jour de ``prediction_at`` sont lues.** Chaque jointure
impose ``jour < end_day`` (``end_day`` = jour UTC de la demande) ; aucune variable n'est calculée à partir
d'une autre source de temps. Une transaction ou une écoute datée du jour même ou d'après ne change rien.

- Les quatre variables v1 gardent leur définition exacte.
- **Abonnement en cours** : la transaction non annulée qui porte l'expiration la plus lointaine connue, comme
  dans la règle des labels. Son expiration n'est jamais une variable.
- **Départ passé** : expiration sans renouvellement dans les 30 jours, compté seulement si ces 30 jours sont
  entièrement observés avant ``end_day``.
- Une durée de formule à 0, ou un prix affiché à 0 pour un paiement positif, est une valeur absente de la
  source : elle reste absente. Une variable absente vaut NULL, jamais 0.
- Le fichier des membres est un état final sans date de mise à jour : une inscription datée du jour de la
  demande ou d'après est ignorée.

La sortie a la forme de l'extraction T10 (une ligne par demande, ``availability_basis = snapshot``).

    python -m pipelines.feast.kkbox_v2 --requests demandes.parquet --transactions transactions_clean.parquet \\
        --members members_clean.parquet --user-logs journaux/ --batch-id kkbox-historique --output variables.parquet
"""

import argparse
import tempfile
from pathlib import Path

import duckdb

from .feature_definitions import FEATURE_VERSION_V2, FEATURES_V2

#: Chaque fil garde ses propres agrégats par demande : peu de fils, pour tenir en mémoire.
MEMORY_LIMIT = "3GB"
#: Au-delà, les demandes sont traitées par groupes de membres : chaque membre se calcule seul.
MAX_REQUESTS = 850_000
KEY_PREFIX = "kkbox:"
RENEWAL_WINDOW_DAYS = 30
LOG_WINDOW_DAYS = 90
LOG_COUNTERS = ("num_25", "num_50", "num_75", "num_985", "num_100")

REQUESTS_SQL = f"""
CREATE TEMP TABLE requests AS
SELECT row_number() OVER () AS id, * FROM (
    SELECT DISTINCT customer_key, substr(customer_key, {len(KEY_PREFIX) + 1}) AS msno,
           (prediction_at AT TIME ZONE 'UTC')::DATE AS end_day
    FROM read_parquet($requests) WHERE hash(customer_key) % $parts = $part)
"""

#: Transactions de chaque demande, toutes antérieures à son jour.
PAST_SQL = """
CREATE TEMP TABLE past AS
SELECT r.id, r.end_day, t.transaction_date::DATE AS day, t.membership_expire_date::DATE AS expires,
       t.is_cancel = 1 AS cancelled, t.is_auto_renew, t.payment_method_id, t.actual_amount_paid AS paid,
       NULLIF(t.payment_plan_days, 0) AS plan_days,
       CASE WHEN t.plan_list_price = 0 AND t.actual_amount_paid > 0 THEN NULL ELSE t.plan_list_price END AS list_price
FROM read_parquet($transactions) AS t
JOIN requests AS r ON r.msno = t.msno AND t.transaction_date::DATE < r.end_day
WHERE t.transaction_date < (SELECT max(end_day) FROM requests)
"""

TRANSACTIONS_SQL = f"""
CREATE TEMP TABLE transaction_features AS
WITH totals AS (
    SELECT id, any_value(end_day) AS end_day,
           count(*) FILTER (day >= end_day - 30) AS transaction_count_30d,
           COALESCE(sum(paid) FILTER (day >= end_day - 30), 0) AS paid_amount_30d,
           count(*) FILTER (NOT cancelled) AS transaction_count_total,
           count(*) FILTER (cancelled) AS cancel_count_total,
           any_value(end_day) - max(day) FILTER (NOT cancelled) AS days_since_last_transaction,
           any_value(end_day) - max(day) FILTER (cancelled) AS days_since_last_cancel,
           COALESCE(max(day) FILTER (cancelled) >= max(day) FILTER (NOT cancelled), count(*) FILTER (cancelled) > 0)::INT
               AS cancelled_after_last_payment,
           avg(is_auto_renew) FILTER (NOT cancelled) AS auto_renew_share,
           any_value(end_day) - min(day) AS days_since_first_transaction
    FROM past GROUP BY id
), current_plan AS (
    SELECT id, c.* FROM (
        SELECT id, arg_max({{'plan_days': plan_days, 'plan_list_price': list_price, 'plan_paid_amount': paid,
                            'plan_discount': list_price - paid, 'plan_price_per_day': paid / plan_days,
                            'plan_auto_renew': is_auto_renew, 'payment_method_id': payment_method_id}},
                           (expires, day, paid, COALESCE(plan_days, 0), COALESCE(list_price, 0), is_auto_renew,
                            payment_method_id)) AS c
        FROM past WHERE NOT cancelled GROUP BY id)
), ordered AS (
    SELECT id, plan_days, list_price,
           lag(plan_days IGNORE NULLS) OVER w AS previous_days, lag(list_price IGNORE NULLS) OVER w AS previous_price
    FROM past WHERE NOT cancelled
    WINDOW w AS (PARTITION BY id ORDER BY day, expires, paid, plan_days, list_price)
), changes AS (
    SELECT id, count(*) FILTER (plan_days <> previous_days) AS plan_change_count,
           count(*) FILTER (list_price <> previous_price) AS price_change_count
    FROM ordered GROUP BY id
), daily AS (
    SELECT id, end_day, day, max(max(expires)) OVER (PARTITION BY id ORDER BY day) AS known_expiry
    FROM past WHERE NOT cancelled GROUP BY id, end_day, day
), steps AS (
    SELECT id, end_day, known_expiry, min(day) AS day FROM daily GROUP BY ALL
), followed AS (
    SELECT *, lead(day) OVER (PARTITION BY id ORDER BY day) AS next_day FROM steps
), departures AS (
    SELECT id, count(*) AS churn_count_total FROM followed
    WHERE day < known_expiry AND known_expiry + {RENEWAL_WINDOW_DAYS} < COALESCE(next_day, end_day)
    GROUP BY id
)
SELECT totals.* EXCLUDE (end_day), current_plan.* EXCLUDE (id), plan_change_count, price_change_count,
       COALESCE(churn_count_total, 0) AS churn_count_total
FROM totals LEFT JOIN current_plan USING (id) LEFT JOIN changes USING (id) LEFT JOIN departures USING (id)
"""


#: Jours écoutés, un bit par jour : le bit 0 est la veille de la demande. Compte des jours distincts sans les garder.
ACTIVE_DAYS = "bit_or(1::HUGEINT << (end_day - day - 1))"


def _days(first: int, last: int) -> str:
    """Jours écoutés entre ``first`` et ``last`` jours avant la demande, bornes comprises."""
    return f"bit_count(active & {((1 << (last - first + 1)) - 1) << (first - 1)}::HUGEINT)::BIGINT"


def _window(days: int) -> str:
    """Sommes sur les ``days`` jours qui précèdent la demande."""
    recent = f"FILTER (day >= end_day - {days})"
    return (f"sum(total_secs) {recent} AS listening_seconds_{days}d, "
            f"sum(num_unq) {recent} AS unique_tracks_{days}d, "
            f"sum(num_100) {recent} / NULLIF(sum(plays) {recent}, 0) AS completed_share_{days}d")


LOGS_SQL = f"""
CREATE TEMP TABLE log_features AS
WITH logs AS (
    SELECT r.id, r.end_day, l.date::DATE AS day, total_secs, num_unq::DOUBLE AS num_unq, num_100::DOUBLE AS num_100,
           ({' + '.join(LOG_COUNTERS)})::DOUBLE AS plays
    FROM read_parquet($logs) AS l
    JOIN requests AS r ON r.msno = l.msno AND l.date::DATE < r.end_day AND l.date::DATE >= r.end_day - {LOG_WINDOW_DAYS}
    WHERE l.date >= (SELECT min(end_day) - {LOG_WINDOW_DAYS} FROM requests) AND l.date < (SELECT max(end_day) FROM requests)
), totals AS (
    SELECT id, {', '.join(_window(days) for days in (7, 30, 90))},
           any_value(end_day) - max(day) AS days_since_last_listening,
           {ACTIVE_DAYS} AS active,
           sum(total_secs) FILTER (day < end_day - 30 AND day >= end_day - 60) AS previous_seconds
    FROM logs GROUP BY id
)
SELECT * EXCLUDE (active, previous_seconds),
       {', '.join(f'{_days(1, days)} AS listening_days_{days}d' for days in (7, 30, 90))},
       {_days(1, 30)} - {_days(31, 60)} AS listening_days_change,
       (COALESCE(listening_seconds_30d, 0) - COALESCE(previous_seconds, 0))
           / NULLIF(COALESCE(listening_seconds_30d, 0) + COALESCE(previous_seconds, 0), 0) AS listening_seconds_change
FROM totals
"""

MEMBERS_SQL = """
CREATE TEMP TABLE member_features AS
SELECT r.id, r.end_day - m.registration_init_time::DATE AS days_since_registration, m.registered_via
FROM requests AS r JOIN read_parquet($members) AS m ON m.msno = r.msno AND m.registration_init_time::DATE < r.end_day
"""

#: Présence, comme en v1 : au moins une ligne dans les transactions ou les journaux.
#: Ici seules les lignes antérieures à la demande comptent.
ZERO_IF_PRESENT = {
    "transaction_count_30d", "paid_amount_30d", "transaction_count_total", "cancel_count_total", "churn_count_total",
    "plan_change_count", "price_change_count", "cancelled_after_last_payment", "listening_days_change",
    *(f"{name}_{days}d" for name in ("listening_days", "listening_seconds", "unique_tracks") for days in (7, 30, 90)),
}


def output_sql() -> str:
    present = "(t.id IS NOT NULL OR l.id IS NOT NULL)"
    values = ", ".join(
        (f"CASE WHEN {present} THEN COALESCE({name}, 0) END::DOUBLE AS {name}" if name in ZERO_IF_PRESENT
         else f"{name}::DOUBLE AS {name}") for name in FEATURES_V2)
    return f"""
SELECT q.customer_key, q.prediction_at, {values},
       CASE WHEN {present} THEN timezone('UTC', r.end_day::TIMESTAMP) END AS observed_through,
       CASE WHEN {present} THEN timezone('UTC', r.end_day::TIMESTAMP) END AS available_at,
       CASE WHEN {present} THEN $batch::VARCHAR END AS batch_id, '{FEATURE_VERSION_V2}' AS feature_version,
       CASE WHEN {present} THEN 'snapshot' END AS availability_basis,
       CASE WHEN NOT {present} THEN 'no_snapshot_before_prediction' END AS unavailable_reason
FROM read_parquet($requests) AS q
JOIN requests AS r ON r.customer_key = q.customer_key AND r.end_day = (q.prediction_at AT TIME ZONE 'UTC')::DATE
LEFT JOIN transaction_features AS t ON t.id = r.id
LEFT JOIN log_features AS l ON l.id = r.id
LEFT JOIN member_features AS m ON m.id = r.id
ORDER BY q.customer_key, q.prediction_at"""


def log_files(folder: Path, first, last) -> list[str]:
    """Fichiers mensuels utiles ; un mois absent est une erreur, jamais une écoute nulle."""
    months, day = [], first.replace(day=1)
    while day <= last:
        months.append(f"{day:%Y-%m}")
        day = day.replace(year=day.year + day.month // 12, month=day.month % 12 + 1)
    paths = [Path(folder) / f"{month}.parquet" for month in months]
    missing = [path.name for path in paths if not path.exists()]
    if missing:
        raise ValueError(f"Journaux d'écoute absents : {', '.join(missing)}.")
    return [str(path) for path in paths]


def compute_features(requests: Path, transactions: Path, members: Path, user_logs: Path, batch_id: str, output: Path,
                     memory_limit: str = MEMORY_LIMIT, threads: int = 3, max_requests: int = MAX_REQUESTS) -> int:
    """Écrit les variables v2 des demandes et renvoie leur nombre. ``user_logs`` : fichier, ou dossier mensuel."""
    if not batch_id.strip():
        raise ValueError("Les variables doivent référencer un lot.")
    import datetime as dt

    with tempfile.TemporaryDirectory(prefix="duckdb-", dir=Path(output).parent) as temporary:
        connection = duckdb.connect()
        connection.execute(f"SET memory_limit='{memory_limit}'; SET threads={threads}; SET TimeZone='UTC'; "
                           f"SET temp_directory='{temporary}'; SET preserve_insertion_order=false")
        total, distinct, invalid = connection.execute(
            "SELECT count(*), count(DISTINCT (customer_key, prediction_at)), count(*) FILTER (customer_key IS NULL "
            f"OR prediction_at IS NULL OR NOT starts_with(customer_key, '{KEY_PREFIX}')) FROM read_parquet($requests)",
            {"requests": str(requests)}).fetchone()
        if invalid or not total:
            raise ValueError(f"{invalid} demande(s) sans clé KKBox ou sans date, sur {total}.")
        if distinct != total:
            raise ValueError("Une seule ligne par demande.")
        first, last = connection.execute("SELECT min((prediction_at AT TIME ZONE 'UTC')::DATE), max((prediction_at AT TIME ZONE 'UTC')::DATE) "
                                         "FROM read_parquet($requests)", {"requests": str(requests)}).fetchone()
        logs = ([str(user_logs)] if Path(user_logs).is_file() else
                log_files(user_logs, first - dt.timedelta(days=LOG_WINDOW_DAYS), last - dt.timedelta(days=1)))
        parts = -(-total // max_requests)
        for part in range(parts):
            connection.execute(REQUESTS_SQL, {"requests": str(requests), "parts": parts, "part": part})
            connection.execute(PAST_SQL, {"transactions": str(transactions)})
            connection.execute(TRANSACTIONS_SQL)
            connection.execute("DROP TABLE past")
            connection.execute(LOGS_SQL, {"logs": logs})
            connection.execute(MEMBERS_SQL, {"members": str(members)})
            connection.execute(f"COPY ({output_sql()}) TO '{temporary}/part-{part}.parquet' (FORMAT parquet, COMPRESSION zstd)",
                               {"requests": str(requests), "batch": batch_id})
            for table in ("requests", "transaction_features", "log_features", "member_features"):
                connection.execute(f"DROP TABLE {table}")
        connection.execute(f"COPY (SELECT * FROM '{temporary}/part-*.parquet' ORDER BY customer_key, prediction_at) "
                           f"TO '{output}' (FORMAT parquet, COMPRESSION zstd)")
        rows = connection.execute(f"SELECT count(*) FROM '{output}'").fetchone()[0]
        connection.close()
    if rows != total:
        raise ValueError(f"{rows} lignes écrites pour {total} demandes.")
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    for name in ("requests", "transactions", "members", "user-logs", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--batch-id", required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if output.is_relative_to(Path(__file__).resolve().parents[2]):
        parser.error("La sortie contenant des clés clients doit être hors du dépôt.")
    if output.exists():
        parser.error("Utiliser un nouveau fichier de sortie.")
    try:
        rows = compute_features(args.requests, args.transactions, args.members, args.user_logs, args.batch_id, output)
    except ValueError as error:
        parser.error(str(error))
    print(f"Variables v2 : {rows} demandes")


if __name__ == "__main__":
    main()
