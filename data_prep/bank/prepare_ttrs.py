"""Validate the pinned TTRS archive and build review-ready Silver tables."""
import argparse
import csv
import gzip
import hashlib
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb

REVISION = "654843adb3669a2fafba1be89703b403ddea85fb"
INPUT_SHA256 = "3bd97b192998e62a21aaa329af8e41dda2b1a355e92698012c455d3f8b0cca25"
SOURCE_RELEASE = f"https://huggingface.co/datasets/pytorch-lifestream/ttrs/resolve/{REVISION}"
INPUT_URL = f"{SOURCE_RELEASE}/ttrs.csv.gz"
LICENSE_URL = f"{SOURCE_RELEASE}/LICENSE.txt"
PUBLICATION_URL = "https://arxiv.org/abs/2110.05589"
SOURCE_AUTHORS = ["Sergey Kolesnikov", "Oleg Lashinin", "Michail Pechatov", "Alexander Kosov"]
SCHEMA_VERSION = "bank-ttrs-0.1"
HEADER = (
    "party_rk", "financial_account_type_cd", "transaction_type_desc", "merchant_type",
    "merchant_group_rk", "category", "transaction_dttm", "transaction_amt",
)
EXPECTED_COVERAGE = (14_287_287, 50_000, "2019-01-01", "2020-02-29")
TRANSACTIONS = "bank_transactions.parquet"
CUSTOMERS = "bank_customers.parquet"
PARQUET_SCHEMAS = {
    TRANSACTIONS: (
        ("source", "VARCHAR"), ("data_origin", "VARCHAR"), ("is_simulated", "BOOLEAN"),
        ("transaction_id", "VARCHAR"), ("source_row_number", "BIGINT"),
        ("customer_id", "VARCHAR"), ("transaction_date", "DATE"), ("amount_raw", "BIGINT"),
        ("currency", "VARCHAR"), ("account_type_code", "SMALLINT"),
        ("transaction_type_code", "SMALLINT"), ("merchant_type_code", "SMALLINT"),
        ("merchant_group_code", "INTEGER"), ("merchant_category_code", "SMALLINT"),
    ),
    CUSTOMERS: (
        ("source", "VARCHAR"), ("customer_id", "VARCHAR"), ("source_customer_id", "BIGINT"),
    ),
}


def file_sha256(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def validate_archive(path):
    if file_sha256(path) != INPUT_SHA256:
        raise ValueError("SHA-256 incorrect pour la version TTRS attendue.")
    with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as handle:
        header = tuple(next(csv.reader(handle), ()))
    if header != HEADER:
        raise ValueError(f"En-tête TTRS inattendu : {header!r}.")


def load_source(db, path):
    # The sequential CSV reader preserves physical record order before any sorting.
    columns = {name: "VARCHAR" for name in HEADER}
    db.execute(
        """
        CREATE TABLE transactions AS
        SELECT
            row_number() OVER () AS source_row_number,
            CASE WHEN regexp_full_match(party_rk, '[0-9]+')
                THEN try_cast(party_rk AS BIGINT) END AS source_customer_id,
            CASE WHEN regexp_full_match(financial_account_type_cd, '[0-9]+')
                THEN try_cast(financial_account_type_cd AS SMALLINT) END AS account_type_code,
            CASE WHEN regexp_full_match(transaction_type_desc, '[0-9]+')
                THEN try_cast(transaction_type_desc AS SMALLINT) END AS transaction_type_code,
            CASE WHEN regexp_full_match(merchant_type, '[0-9]+')
                THEN try_cast(merchant_type AS SMALLINT) END AS merchant_type_code,
            CASE WHEN regexp_full_match(merchant_group_rk, '[0-9]+')
                THEN try_cast(merchant_group_rk AS INTEGER) END AS merchant_group_code,
            CASE WHEN regexp_full_match(category, '[0-9]+')
                THEN try_cast(category AS SMALLINT) END AS merchant_category_code,
            CASE WHEN regexp_full_match(transaction_dttm, '[0-9]{4}-[0-9]{2}-[0-9]{2}')
                THEN try_cast(transaction_dttm AS DATE) END AS transaction_date,
            CASE WHEN regexp_full_match(transaction_amt, '-?[0-9]+')
                THEN try_cast(transaction_amt AS BIGINT) END AS amount_raw
        FROM read_csv(?, columns = ?, header = true, auto_detect = false,
                      delim = ',', compression = 'gzip', parallel = false, strict_mode = true)
        """,
        [str(path), columns],
    )


def profile_source(db):
    row = db.execute(
        """
        SELECT
            count(*) AS input_rows,
            count(DISTINCT source_customer_id) AS customers,
            min(transaction_date) AS first_date,
            max(transaction_date) AS last_date,
            count(DISTINCT transaction_date) AS active_dates,
            count(*) FILTER (WHERE source_customer_id IS NULL OR source_customer_id < 1
                OR account_type_code IS NULL OR account_type_code NOT IN (1, 2)
                OR transaction_type_code IS NULL OR transaction_type_code NOT BETWEEN 1 AND 4
                OR merchant_type_code IS NULL OR merchant_type_code < 0
                OR merchant_group_code IS NULL OR merchant_group_code < 0
                OR merchant_category_code IS NULL OR merchant_category_code NOT BETWEEN 1 AND 37
                OR transaction_date IS NULL OR amount_raw IS NULL OR amount_raw < 0) AS invalid_rows,
            count(*) FILTER (WHERE amount_raw = 0) AS zero_amounts,
            min(amount_raw) AS min_amount_raw,
            max(amount_raw) AS max_amount_raw,
            count(DISTINCT merchant_category_code) AS merchant_category_codes
        FROM transactions
        """
    )
    profile = dict(zip((column[0] for column in row.description), row.fetchone()))
    coverage = (
        profile["input_rows"], profile["customers"], str(profile["first_date"]), str(profile["last_date"]),
    )
    if profile["invalid_rows"] or coverage != EXPECTED_COVERAGE:
        raise ValueError(f"Les données source ne passent pas les contrôles : {profile!r}.")

    duplicate_groups, extra_rows = db.execute(
        """
        SELECT count(*), coalesce(sum(group_size - 1), 0)
        FROM (
            SELECT count(*) AS group_size
            FROM transactions
            GROUP BY source_customer_id, account_type_code, transaction_type_code,
                     merchant_type_code, merchant_group_code, merchant_category_code,
                     transaction_date, amount_raw
            HAVING count(*) > 1
        )
        """
    ).fetchone()
    profile["identical_value_groups"] = duplicate_groups
    profile["identical_value_rows_after_first"] = extra_rows
    profile["transaction_type_counts"] = dict(db.execute(
        "SELECT transaction_type_code, count(*) FROM transactions GROUP BY 1 ORDER BY 1"
    ).fetchall())
    profile["counts_by_month"] = dict(db.execute(
        "SELECT strftime(transaction_date, '%Y-%m'), count(*) FROM transactions GROUP BY 1 ORDER BY 1"
    ).fetchall())
    return profile


def export_tables(db, destination):
    db.execute(
        """
        CREATE VIEW customers AS
        SELECT DISTINCT 'bank' AS source,
            'bank:ttrs:' || source_customer_id AS customer_id, source_customer_id
        FROM transactions
        """
    )
    exports = {
        TRANSACTIONS: f"""
            SELECT 'bank' AS source, 'observed' AS data_origin, false AS is_simulated,
                'ttrs:{INPUT_SHA256}:' || source_row_number AS transaction_id,
                source_row_number, 'bank:ttrs:' || source_customer_id AS customer_id,
                transaction_date, amount_raw, CAST(NULL AS VARCHAR) AS currency,
                account_type_code, transaction_type_code, merchant_type_code,
                merchant_group_code, merchant_category_code
            FROM transactions
            ORDER BY transaction_date, source_row_number
        """,
        CUSTOMERS: "SELECT * FROM customers ORDER BY source_customer_id",
    }
    for filename, query in exports.items():
        sql_path = (destination / filename).as_posix().replace("'", "''")
        db.execute(f"COPY ({query}) TO '{sql_path}' (FORMAT PARQUET, COMPRESSION ZSTD)")


def verify_tables(db, destination, profile):
    for name, expected in PARQUET_SCHEMAS.items():
        fields = db.execute(
            "DESCRIBE SELECT * FROM read_parquet(?)", [str(destination / name)]
        ).fetchall()
        if tuple((field[0], field[1]) for field in fields) != expected:
            raise ValueError(f"Schéma Parquet inattendu : {name}.")

    tx_path = str(destination / TRANSACTIONS)
    customer_path = str(destination / CUSTOMERS)
    rows, unique_rows, first_row, last_row, unique_ids, invalid_rows = db.execute(
        """
        SELECT count(*), count(DISTINCT source_row_number),
            min(source_row_number), max(source_row_number), count(DISTINCT transaction_id),
            count(*) FILTER (WHERE transaction_id IS DISTINCT FROM (? || source_row_number)
                OR currency IS NOT NULL OR source IS DISTINCT FROM 'bank'
                OR data_origin IS DISTINCT FROM 'observed' OR is_simulated IS DISTINCT FROM false
                OR transaction_date IS NULL OR amount_raw IS NULL
                OR customer_id IS NULL OR NOT starts_with(customer_id, 'bank:ttrs:'))
        FROM read_parquet(?)
        """,
        [f"ttrs:{INPUT_SHA256}:", tx_path],
    ).fetchone()
    customers, unique_keys, invalid_customers = db.execute(
        """
        SELECT count(*), count(DISTINCT customer_id),
            count(*) FILTER (WHERE source IS DISTINCT FROM 'bank'
                OR source_customer_id IS NULL
                OR customer_id IS DISTINCT FROM ('bank:ttrs:' || source_customer_id))
        FROM read_parquet(?)
        """,
        [customer_path],
    ).fetchone()
    orphaned_keys = db.execute(
        """
        SELECT count(*) FROM (
            SELECT DISTINCT customer_id FROM read_parquet(?)
        ) AS transactions ANTI JOIN read_parquet(?) AS customers USING (customer_id)
        """,
        [tx_path, customer_path],
    ).fetchone()[0]
    if (rows != profile["input_rows"] or unique_rows != rows or first_row != 1
            or last_row != rows or unique_ids != rows or invalid_rows
            or customers != profile["customers"] or unique_keys != customers
            or invalid_customers or orphaned_keys):
        raise ValueError("Échec des contrôles de clés, de provenance ou de volume des Parquet.")
    mismatched_values = db.execute(
        """
        SELECT count(*)
        FROM read_parquet(?) AS exported JOIN transactions AS staged USING (source_row_number)
        WHERE exported.customer_id IS DISTINCT FROM ('bank:ttrs:' || staged.source_customer_id)
           OR exported.transaction_date IS DISTINCT FROM staged.transaction_date
           OR exported.amount_raw IS DISTINCT FROM staged.amount_raw
           OR exported.account_type_code IS DISTINCT FROM staged.account_type_code
           OR exported.transaction_type_code IS DISTINCT FROM staged.transaction_type_code
           OR exported.merchant_type_code IS DISTINCT FROM staged.merchant_type_code
           OR exported.merchant_group_code IS DISTINCT FROM staged.merchant_group_code
           OR exported.merchant_category_code IS DISTINCT FROM staged.merchant_category_code
        """,
        [tx_path],
    ).fetchone()[0]
    if mismatched_values:
        raise ValueError(f"{mismatched_values} opérations exportées diffèrent des valeurs source.")

    return {
        "parquet_schemas_valid": True,
        "transactions_with_value_mismatch": mismatched_values,
        "transaction_rows": rows,
        "unique_transaction_ids": unique_ids,
        "customer_rows": customers,
        "unique_customer_ids": unique_keys,
        "invalid_transaction_rows": invalid_rows,
        "invalid_customer_rows": invalid_customers,
        "orphaned_customer_keys": orphaned_keys,
        "currency_status": "unknown",
        "contracts_status": "pending_team_validation",
    }


def run(source, output, threads, memory):
    validate_archive(source)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".ttrs-", dir=output.parent) as directory:
        work = Path(directory)
        destination = work / "publish"
        destination.mkdir()
        with duckdb.connect(
            str(work / "staging.duckdb"),
            config={"threads": threads, "memory_limit": memory, "preserve_insertion_order": True},
        ) as db:
            print("Lecture du fichier TTRS et contrôle de la version.", flush=True)
            load_source(db, source)
            print("Profilage des lignes, des dates et des répétitions.", flush=True)
            profile = profile_source(db)
            print("Écriture des Parquet et contrôle des clés après lecture.", flush=True)
            export_tables(db, destination)
            validation = verify_tables(db, destination, profile)

        report = {
            "dataset": "TTRS", "source": "bank", "source_revision": REVISION, "source_url": INPUT_URL,
            "source_sha256": INPUT_SHA256, "source_bytes": source.stat().st_size,
            "source_publication": PUBLICATION_URL, "source_authors": SOURCE_AUTHORS,
            "license": "CC-BY-NC-SA-4.0", "license_url": LICENSE_URL,
            "transformations": [
                "Typed source columns and renamed fields",
                "Added source-scoped customer keys and stable transaction identifiers",
                "Sorted transactions by source date and record number",
            ],
            "schema_version": SCHEMA_VERSION,
            "duckdb_version": duckdb.__version__, "profile": profile, "validation": validation,
            "exports": {
                name: {"bytes": (destination / name).stat().st_size, "sha256": file_sha256(destination / name)}
                for name in (TRANSACTIONS, CUSTOMERS)
            },
        }
        (destination / "quality.json").write_text(
            json.dumps(report, default=str, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        destination.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Archive officielle ttrs.csv.gz")
    parser.add_argument("--output-dir", type=Path, required=True, help="Nouveau dossier de résultats hors dépôt")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--memory-limit", default="2GB")
    args = parser.parse_args()
    repo = Path(__file__).resolve().parents[2]
    source, output = args.input.resolve(), args.output_dir.resolve()
    if source.is_relative_to(repo) or output.is_relative_to(repo):
        parser.error("L'archive et les exports doivent être hors du dépôt Git.")
    if output.exists():
        parser.error(f"Le dossier existe déjà : {output}. Choisissez un nouveau dossier de lot.")
    if args.threads < 1:
        parser.error("--threads doit être supérieur ou égal à 1.")
    try:
        run(source, output, args.threads, args.memory_limit)
    except (OSError, ValueError, duckdb.Error) as error:
        print(f"Échec du traitement TTRS : {error}", file=sys.stderr)
        return 1
    print(f"Export candidat validé localement : {output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
