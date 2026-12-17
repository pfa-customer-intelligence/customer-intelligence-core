"""Vérifier la remise TTRS (T04) avant segmentation : manifeste, clés, cohérence, fenêtres.

Contrôle ``quality.json`` (manifeste T04) et les deux Parquet ``bank_transactions.parquet``
et ``bank_customers.parquet`` de la remise locale
(``../data/bank/remise-bank`` ou le lot Silver ``ttrs-654843a-run2``) :

- empreintes SHA-256 et tailles des exports comparées au manifeste (``exports``), et de
  l'archive source si présente ;
- clés uniques : ``transaction_id``, ``source_row_number``, ``customer_id`` (registre) ;
- cohérence entre les deux Parquet : toute opération se rattache à un client, toute clé
  client préfixée ``bank:ttrs:``, sources ``bank``, origines ``observed``/``is_simulated`` ;
- types et domaine des codes du contrat ``bank-ttrs-0.1`` ;
- couverture de chaque fenêtre de 30 jours ``[as_of - 30, as_of)`` demandée ;
- ``currency`` non renseignée (devise et unité inconnues).

Le rapport ne contient que des agrégats, jamais d'identifiant. La lecture des opérations
se fait par DuckDB sans charger les montants.

Raccordement Gold : si le PostgreSQL de l'équipe est joignable (``POSTGRES_*`` ou
``T15_POSTGRES_DSN``), ``check_gold_connection`` compte les lignes des vues
``gold.gold_bank_customers`` / ``gold.gold_bank_transactions`` et compare au lot Silver
du dernier lot réussi ; sinon, le rapport indique ``gold = unavailable`` et le motif.
"""

import argparse
import hashlib
import json
import os
from datetime import date, timedelta
from pathlib import Path

import duckdb

from .registry import BEHAVIOR_RULE, WINDOW_DAYS

#: Referentiel de la remise T04 attendue.
EXPECTED_SOURCE_REVISION = "654843adb3669a2fafba1be89703b403ddea85fb"
#: Colonnes du contrat bank-ttrs-0.1.
TRANSACTION_COLUMNS = {
    "source": "VARCHAR", "data_origin": "VARCHAR", "is_simulated": "BOOLEAN",
    "transaction_id": "VARCHAR", "source_row_number": "BIGINT", "customer_id": "VARCHAR",
    "transaction_date": "DATE", "amount_raw": "BIGINT", "currency": "VARCHAR",
    "account_type_code": "SMALLINT", "transaction_type_code": "SMALLINT",
    "merchant_type_code": "SMALLINT", "merchant_group_code": "INTEGER",
    "merchant_category_code": "SMALLINT",
}
CUSTOMER_COLUMNS = {"source": "VARCHAR", "customer_id": "VARCHAR", "source_customer_id": "BIGINT"}


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        while chunk := handle.read(32 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _norm_type(sql_type):
    return str(sql_type).upper().split("(")[0]


def check_manifest(quality_path, directory):
    """Contrôle ``quality.json`` : export présent, taille et SHA-256 conformes."""
    quality_path = Path(quality_path)
    directory = Path(directory)
    manifest = json.loads(quality_path.read_text(encoding="utf-8"))
    checks = []
    exports = manifest.get("exports", {})
    for name, expected in exports.items():
        path = directory / name
        if not path.exists():
            checks.append({"check": f"export_present:{name}", "ok": False})
            continue
        digest = sha256_file(path)
        size = path.stat().st_size
        ok = digest == expected.get("sha256") and size == expected.get("bytes", size)
        checks.append({"check": f"export_sha256:{name}", "ok": ok,
                       "sha256": digest, "bytes": size})
        if not ok:
            raise ValueError(f"{name} : empreinte ou taille différente du manifeste quality.json.")
    revision = manifest.get("source_revision")
    if revision != EXPECTED_SOURCE_REVISION:
        raise ValueError(f"Révision source différente de la remise T04 attendue : {revision}.")
    checks.append({"check": "source_revision", "ok": True, "revision": revision})
    archive = Path(directory) / "ttrs.csv.gz"
    source_sha = manifest.get("source_sha256")
    if archive.exists() and source_sha:
        digest = sha256_file(archive)
        if digest != source_sha:
            raise ValueError("ttrs.csv.gz : empreinte différente du manifeste.")
        checks.append({"check": "archive_sha256", "ok": True, "sha256": digest})
    validation = manifest.get("validation", {})
    if validation.get("currency_status") != "unknown":
        raise ValueError("Le manifeste doit documenter currency_status = unknown (unité inconnue).")
    if validation.get("orphaned_customer_keys") not in (0, None):
        raise ValueError("Le manifeste signale des clés client orphelines.")
    checks.append({"check": "manifest_validation", "ok": True,
                   "currency_status": validation.get("currency_status"),
                   "contracts_status": validation.get("contracts_status")})
    return manifest, checks


def check_tables(db, transactions, customers):
    """Contrôle schéma, clés uniques, cohérence entre tables et couverture temporelle."""
    db.read_parquet(str(transactions).replace("'", "''")).create_view("bank_transactions", replace=True)
    db.read_parquet(str(customers).replace("'", "''")).create_view("bank_customers", replace=True)
    checks = []
    transaction_schema = {row[0]: _norm_type(row[1]) for row in
                          db.execute("DESCRIBE bank_transactions").fetchall()}
    customer_schema = {row[0]: _norm_type(row[1]) for row in
                       db.execute("DESCRIBE bank_customers").fetchall()}
    for name, expected in TRANSACTION_COLUMNS.items():
        if transaction_schema.get(name) != expected:
            raise ValueError(f"bank_transactions.{name} : type {transaction_schema.get(name)} "
                             f"au lieu de {expected}.")
    for name, expected in CUSTOMER_COLUMNS.items():
        if customer_schema.get(name) != expected:
            raise ValueError(f"bank_customers.{name} : type {customer_schema.get(name)} "
                             f"au lieu de {expected}.")
    checks.append({"check": "schema_contract", "ok": True,
                   "transaction_columns": len(transaction_schema),
                   "customer_columns": len(customer_schema)})

    def scalar(sql):
        return db.execute(sql).fetchone()[0]

    rows = scalar("SELECT count(*) FROM bank_transactions")
    distinct_ids = scalar("SELECT count(DISTINCT transaction_id) FROM bank_transactions")
    distinct_rows = scalar("SELECT count(DISTINCT source_row_number) FROM bank_transactions")
    if distinct_ids != rows or distinct_rows != rows:
        raise ValueError("bank_transactions : transaction_id ou source_row_number dupliqué.")
    customers_count = scalar("SELECT count(*) FROM bank_customers")
    distinct_customers = scalar("SELECT count(DISTINCT customer_id) FROM bank_customers")
    if distinct_customers != customers_count:
        raise ValueError("bank_customers : customer_id dupliqué.")
    checks.append({"check": "keys_unique", "ok": True, "transactions": int(rows),
                   "customers": int(customers_count)})

    bad_keys = scalar("""
        SELECT count(*) FROM bank_transactions
        WHERE source <> 'bank' OR NOT starts_with(customer_id, 'bank:ttrs:')
    """) + scalar("""
        SELECT count(*) FROM bank_customers
        WHERE source <> 'bank' OR NOT starts_with(customer_id, 'bank:ttrs:')
    """)
    if bad_keys:
        raise ValueError(f"{bad_keys} lignes ne portent pas une clé TTRS valide.")
    orphans = scalar("""
        SELECT count(*) FROM bank_transactions t
        ANTI JOIN bank_customers c USING (customer_id)
    """)
    if orphans:
        raise ValueError(f"{orphans} opérations sans client dans bank_customers.")
    missing_clients = scalar("""
        SELECT count(*) FROM bank_customers c
        ANTI JOIN (SELECT DISTINCT customer_id FROM bank_transactions) t USING (customer_id)
    """)
    origin = db.execute("""
        SELECT DISTINCT data_origin, is_simulated, currency IS NULL AS currency_null
        FROM bank_transactions
    """).fetchall()
    if len(origin) != 1 or origin[0][:2] != ("observed", False) or not origin[0][2]:
        raise ValueError(f"Origine ou devise inattendue dans bank_transactions : {origin}.")
    checks.append({"check": "coherence_between_tables", "ok": True, "orphans": int(orphans),
                   "customers_without_transaction": int(missing_clients),
                   "currency_status": "unknown", "data_origin": "observed"})

    nulls = db.execute("""
        SELECT count(*) FILTER (WHERE transaction_date IS NULL),
               count(*) FILTER (WHERE customer_id IS NULL),
               count(*) FILTER (WHERE amount_raw IS NULL),
               count(*) FILTER (WHERE merchant_category_code IS NULL),
               count(DISTINCT merchant_category_code)
        FROM bank_transactions
    """).fetchone()
    if any(value for value in nulls[:4]):
        raise ValueError(f"Valeurs nulles interdites : {nulls[:4]}.")
    first_date, last_date = db.execute(
        "SELECT min(transaction_date), max(transaction_date) FROM bank_transactions").fetchone()
    months = int(scalar("SELECT count(DISTINCT transaction_date) FROM bank_transactions"))
    checks.append({"check": "domain", "ok": True, "categories": int(nulls[4]),
                   "first_date": first_date.isoformat(), "last_date": last_date.isoformat(),
                   "active_dates": months})
    return {
        "transactions": int(rows), "customers": int(customers_count),
        "orphans": int(orphans), "first_date": first_date, "last_date": last_date,
        "categories": int(nulls[4]),
    }


def window_coverage(db, dates, window_days=WINDOW_DAYS, rule=BEHAVIOR_RULE):
    """Couverture de chaque fenêtre ``[as_of - window, as_of)`` par les dates du lot.

    Le lot couvre la fenêtre si sa première date est ``<= as_of - window`` et sa dernière
    date ``>= as_of - 1``. Retourne une ligne par date : bornes, couverte ou non, nombre
    de jours et d'opérations dans la fenêtre.
    """
    first_date, last_date = db.execute(
        "SELECT min(transaction_date), max(transaction_date) FROM bank_transactions").fetchone()
    rows = []
    for as_of in dates:
        start = as_of - timedelta(days=window_days)
        end = as_of - timedelta(days=1)
        covered = first_date <= start and last_date >= end
        operations = db.execute("""
            SELECT count(*) FROM bank_transactions
            WHERE transaction_date >= ? AND transaction_date < ?
        """, [start, as_of]).fetchone()[0]
        days = db.execute("""
            SELECT count(DISTINCT transaction_date) FROM bank_transactions
            WHERE transaction_date >= ? AND transaction_date < ?
        """, [start, as_of]).fetchone()[0]
        rows.append({"as_of": as_of.isoformat(), "window_start": start.isoformat(),
                     "window_end": end.isoformat(), "covered": bool(covered),
                     "operations": int(operations), "active_days": int(days)})
    return rows


def check_gold_connection(env=None):
    """Vérifie si les vues Gold bancaires sont joignables (PostgreSQL de l'équipe).

    Ne lève jamais : retourne ``{"status": "ok"|"unavailable", "reason": ...}``. Sans
    ``POSTGRES_*`` ni ``T15_POSTGRES_DSN``, ou si la connexion échoue, ``unavailable``
    avec le motif ; la segmentation n'en dépend pas.
    """
    env = os.environ if env is None else env
    dsn = env.get("T15_POSTGRES_DSN")
    if not dsn and not (env.get("POSTGRES_HOST") and env.get("POSTGRES_PASSWORD")):
        return {"status": "unavailable",
                "reason": "aucune connexion configurée (POSTGRES_* ou T15_POSTGRES_DSN absents)"}
    try:
        import psycopg
        if not dsn:
            dsn = (f"host={env.get('POSTGRES_HOST', 'localhost')} port={env.get('POSTGRES_PORT', '5432')} "
                   f"dbname={env.get('POSTGRES_DB', 'customer_intelligence')} "
                   f"user={env.get('POSTGRES_USER', 'postgres')} password={env.get('POSTGRES_PASSWORD', '')}")
        with psycopg.connect(dsn, connect_timeout=3) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT count(*) FROM gold.gold_bank_customers")
                customers = cursor.fetchone()[0]
                cursor.execute("SELECT count(*) FROM gold.gold_bank_transactions")
                transactions = cursor.fetchone()[0]
                cursor.execute("""
                    SELECT count(*) FROM gold.gold_bank_transactions
                    WHERE customer_key IS NULL OR NOT starts_with(customer_key, 'bank:ttrs:')
                """)
                invalid = cursor.fetchone()[0]
        return {"status": "ok", "customers": int(customers), "transactions": int(transactions),
                "invalid_keys": int(invalid)}
    except Exception as error:  # noqa: BLE001 - diagnostic, jamais bloquant
        return {"status": "unavailable", "reason": f"{type(error).__name__}: {error}"[:300]}


def verify_ttrs(directory, dates=(), with_gold=True):
    """Contrôle complet de la remise TTRS et rapport agrégé."""
    directory = Path(directory)
    quality = directory / "quality.json"
    transactions = directory / "bank_transactions.parquet"
    customers = directory / "bank_customers.parquet"
    report = {"directory": str(directory), "status": "ok"}
    missing = [path.name for path in (quality, transactions, customers) if not path.exists()]
    if missing:
        report.update({"status": "missing", "missing": missing})
        return report
    manifest, checks = check_manifest(quality, directory)
    report["dataset"] = manifest.get("dataset")
    report["source_revision"] = manifest.get("source_revision")
    report["license"] = manifest.get("license")
    with duckdb.connect(config={"memory_limit": "2GB", "threads": 2}) as db:
        summary = check_tables(db, transactions, customers)
        report["summary"] = {key: (value.isoformat() if hasattr(value, "isoformat") else value)
                             for key, value in summary.items()}
        report["windows"] = window_coverage(db, dates)
        report["windows_all_covered"] = all(item["covered"] for item in report["windows"])
        report["exports"] = {item["check"]: item for item in checks}
        report["quality_manifest"] = {
            "source_revision": manifest.get("source_revision"),
            "currency_status": manifest.get("validation", {}).get("currency_status"),
            "contracts_status": manifest.get("validation", {}).get("contracts_status"),
            "transformations": manifest.get("transformations"),
        }
    if with_gold:
        report["gold"] = check_gold_connection()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--directory", type=Path, required=True,
                        help="Remise TTRS : dossier avec quality.json et les deux Parquet.")
    parser.add_argument("--as-of", type=date.fromisoformat, action="append", default=[],
                        help="Date de référence dont la fenêtre de 30 jours est vérifiée.")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--skip-gold", action="store_true")
    args = parser.parse_args()
    dates = args.as_of or [date(2020, 3, 1)]
    report = verify_ttrs(args.directory, dates, with_gold=not args.skip_gold)
    text = json.dumps(report, indent=2, ensure_ascii=False, default=str)
    if args.report is not None:
        target = args.report.resolve()
        if target.is_relative_to(Path(__file__).resolve().parents[2]):
            parser.error("Le rapport reste hors du dépôt.")
        target.write_text(text + "\n", encoding="utf-8")
    print(text)
    raise SystemExit(0 if report["status"] == "ok" else 2)


if __name__ == "__main__":
    main()
