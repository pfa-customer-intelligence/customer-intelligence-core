"""Prepare dated AmEx statement features without reading the default labels."""

import argparse
from datetime import date
from pathlib import Path

import duckdb

FEATURE_VERSION = "amex_statements_v0"
NUMERIC_COLUMNS = ("P_2", "B_1", "D_39")


def collect_features(db, statements: Path, as_of: date):
    """Select the last statement and counts known on or before the cutoff."""
    db.read_parquet(str(statements)).create_view("amex_statements", replace=True)
    invalid = db.execute("""
        SELECT count(*) FROM amex_statements
        WHERE source IS DISTINCT FROM 'amex'
           OR customer_ID IS NULL OR trim(customer_ID) = ''
           OR S_2 IS NULL
    """).fetchone()[0]
    if invalid:
        raise ValueError(f"{invalid} relevés ont une source, une clé ou une date invalide.")

    duplicate = db.execute("""
        SELECT 1 FROM amex_statements WHERE S_2 <= ?
        GROUP BY customer_ID, S_2 HAVING count(*) > 1 LIMIT 1
    """, [as_of]).fetchone()
    if duplicate:
        raise ValueError("Plusieurs relevés partagent la même clé client et la même date.")

    measures = ", ".join(f'arg_max_null("{column}", S_2) AS {column.lower()}_last'
                         for column in NUMERIC_COLUMNS)
    return db.execute(f"""
        SELECT 'amex' AS source, 'amex:' || customer_ID AS customer_key,
               max(S_2) AS statement_date, ?::DATE AS as_of,
               ? AS feature_version, count(*) AS statement_count, {measures}
        FROM amex_statements
        WHERE S_2 <= ?
        GROUP BY customer_ID
        ORDER BY customer_key
    """, [as_of, FEATURE_VERSION, as_of]).fetch_arrow_table()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--statements", type=Path, required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if output.is_relative_to(Path(__file__).resolve().parents[2]) or output.exists():
        parser.error("Choisir un nouveau fichier de sortie hors du dépôt.")
    with duckdb.connect(config={"memory_limit": "2GB", "threads": 2}) as db:
        features = collect_features(db, args.statements, args.as_of)
        db.from_arrow(features).write_parquet(str(output))
    print(f"{features.num_rows} profils AmEx. Version {FEATURE_VERSION}.")


if __name__ == "__main__":
    main()
