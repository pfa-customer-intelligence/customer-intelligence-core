"""Assign interpretable activity segments within the TTRS banking population."""

import argparse
from datetime import date
from pathlib import Path

import duckdb

RULE_VERSION = "bank_activity_v0"
WINDOW_DAYS = 30
FREQUENT_COUNT = 5


def segment_bank(db, transactions: Path, customers: Path, as_of: date):
    db.read_parquet(str(transactions)).create_view("bank_transactions", replace=True)
    db.read_parquet(str(customers)).create_view("bank_customers", replace=True)
    valid_window = db.execute("""
        SELECT (?::DATE - ?) >= min(transaction_date)
           AND (?::DATE - 1) <= max(transaction_date)
        FROM bank_transactions
    """, [as_of, WINDOW_DAYS, as_of]).fetchone()[0]
    if not valid_window:
        raise ValueError("La fenêtre de 30 jours doit être couverte par le lot TTRS.")
    return db.execute("""
        WITH config AS (
            SELECT ?::DATE AS as_of, ?::INTEGER AS window_days, ? AS rule_version,
                   ?::INTEGER AS frequent_count
        ), activity AS (
            SELECT t.customer_id, max(t.transaction_date) AS last_transaction_date,
                   count(*) FILTER (WHERE t.transaction_date >= p.as_of - p.window_days) AS operations_30d,
                   count(DISTINCT t.transaction_date)
                       FILTER (WHERE t.transaction_date >= p.as_of - p.window_days) AS active_days_30d,
                   count(DISTINCT t.merchant_category_code)
                       FILTER (WHERE t.transaction_date >= p.as_of - p.window_days) AS categories_30d
            FROM bank_transactions t CROSS JOIN config p
            WHERE t.source = 'bank' AND starts_with(t.customer_id, 'bank:ttrs:')
              AND t.transaction_date < p.as_of
            GROUP BY t.customer_id
        )
        SELECT c.source, c.customer_id AS customer_key, p.as_of, p.rule_version,
               a.last_transaction_date, (p.as_of - a.last_transaction_date) AS recency_days,
               a.operations_30d, a.active_days_30d, a.categories_30d,
               CASE
                   WHEN a.last_transaction_date IS NULL THEN 'no_history'
                   WHEN a.operations_30d = 0 THEN 'no_recent_activity'
                   WHEN a.operations_30d >= p.frequent_count THEN 'frequent'
                   ELSE 'occasional'
               END AS segment
        FROM bank_customers c CROSS JOIN config p LEFT JOIN activity a USING (customer_id)
        WHERE c.source = 'bank' AND starts_with(c.customer_id, 'bank:ttrs:')
        ORDER BY customer_key
    """, [as_of, WINDOW_DAYS, RULE_VERSION, FREQUENT_COUNT]).fetch_arrow_table()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--transactions", type=Path, required=True)
    parser.add_argument("--customers", type=Path, required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if output.is_relative_to(Path(__file__).resolve().parents[2]) or output.exists():
        parser.error("Choisir un nouveau fichier de sortie hors du dépôt.")
    with duckdb.connect(config={"memory_limit": "2GB", "threads": 2}) as db:
        result = segment_bank(db, args.transactions, args.customers, args.as_of)
        assignments = db.from_arrow(result)
        assignments.write_parquet(str(output))
        for segment, count in assignments.aggregate("segment, count(*) AS clients", "segment").order("segment").fetchall():
            print(f"{segment} {count}")
    print(f"{result.num_rows} clients. Version {RULE_VERSION}.")


if __name__ == "__main__":
    main()
