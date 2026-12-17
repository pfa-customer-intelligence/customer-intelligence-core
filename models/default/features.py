"""Préparer les variables AmEx datées, une ligne par client, sans lire les labels.

La vue ``amex_statements`` (Parquet T03 ou vue Gold ``gold_amex_statements``) est lue
avec DuckDB. La date de référence ``as_of`` filtre les relevés : seuls les relevés datés
au plus tard à ``as_of`` comptent. Les relevés postérieurs sont ignorés ; un client qui
n'a qu'un relevé postérieur à ``as_of`` n'a pas de ligne (motif ``future_statement_only``
dans le rapport de couverture).

La sortie est écrite par client : clé ``amex:<identifiant>``, dernier relevé connu
(``statement_date``), ``as_of``, version des variables (``amex_statements_v0``), nombre de
relevés, et pour chaque variable du relevé la valeur du dernier relevé (``<col>_last``,
dont les trois variables historiques ``p_2_last``, ``b_1_last``, ``d_39_last``). Une valeur
nulle au dernier relevé reste nulle. Les colonnes ``<col>_last`` sont écrites dans
l'ordre de la source : les trois variables historiques d'abord, puis les autres colonnes
``B_*``, ``D_*``, ``P_*``, ``R_*``, ``S_*``.

``feature_columns`` donne la liste ordonnée, indépendante des données : elle est
construite depuis le schéma des relevés et vérifiée à la lecture.
"""

import argparse
import json
from datetime import date
from pathlib import Path

import duckdb

from .contract import (
    DATE_COLUMN, FAMILIES, FEATURE_VERSION, ID_COLUMN, NON_FEATURE_COLUMNS, SOURCE,
)

#: Les trois variables historiques de ``amex_statements_v0`` (ordre de la sortie).
HISTORIC_COLUMNS = ("P_2", "B_1", "D_39")
#: Nombre de relevés distincts ; une ligne par client à la date de référence.
OUTPUT_KEY_COLUMNS = ("source", "customer_key", "statement_date", "as_of", "feature_version")
OUTPUT_COUNT_COLUMNS = ("statement_count",)


NUMERIC_TYPES = ("TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "FLOAT", "DOUBLE",
                 "REAL", "DECIMAL")


def statement_columns(db, statements):
    """Colonnes et types du schéma des relevés (``DESCRIBE`` ne lit pas les données)."""
    return [(row[0], row[1]) for row in db.execute(
        f"DESCRIBE SELECT * FROM read_parquet('{_escape(statements)}')").fetchall()]


def is_numeric_type(sql_type):
    """Vrai si un type DuckDB est numérique (les catégorielles texte restent hors v0)."""
    return str(sql_type).upper().split("(")[0] in NUMERIC_TYPES


def _escape(path):
    """Échappe une apostrophe dans un chemin Parquet pour une requête DuckDB."""
    return str(path).replace("'", "''")


def feature_columns(columns):
    """Colonnes de variables numériques de la source, sans identifiants ni dates.

    ``columns`` : couples ``(nom, type)`` du schéma (ou simples noms, tous retenus).
    Les catégorielles texte (``VARCHAR``) sont documentées mais restent hors des variables
    du modèle v0. Les trois variables historiques restent en tête, dans leur ordre, puis
    les autres colonnes ``B_*``, ``D_*``, ``P_*``, ``R_*``, ``S_*`` dans l'ordre du schéma.
    """
    if columns and isinstance(columns[0], (tuple, list)):
        pairs = [(name, sql_type) for name, sql_type in columns]
    else:
        pairs = [(name, None) for name in columns]
    known = [name for name, sql_type in pairs
             if name not in NON_FEATURE_COLUMNS and (sql_type is None or is_numeric_type(sql_type))]
    historic = [name for name in HISTORIC_COLUMNS if name in known]
    rest = [name for name in known if name not in historic]
    return historic + rest


def text_columns(columns):
    """Colonnes catégorielles texte de la source, hors identifiants (non utilisées en v0)."""
    if not columns or not isinstance(columns[0], (tuple, list)):
        return []
    return [name for name, sql_type in columns
            if name not in NON_FEATURE_COLUMNS and not is_numeric_type(sql_type)]


def load_statements(db, statements, view="amex_statements"):
    """Crée la vue DuckDB des relevés à partir d'un Parquet T03 ou d'une vue Gold.

    ``statements`` est un chemin Parquet (T03) ou une référence Gold ``gold.gold_amex_statements``.
    """
    source = str(statements)
    if source.startswith("postgres://") or source.startswith("postgresql://"):
        raise ValueError("Passer un fichier Parquet ou une table DuckDB, pas une URL PostgreSQL.")
    db.read_parquet(source).create_view(view, replace=True)
    return view


def validate_statement_keys(db):
    """Vérifie la provenance et les clés dans la vue des relevés."""
    invalid = db.execute("""
        SELECT count(*) FROM amex_statements
        WHERE source IS DISTINCT FROM ?
           OR customer_ID IS NULL OR trim(customer_ID) = ''
           OR S_2 IS NULL
    """, [SOURCE]).fetchone()[0]
    if invalid:
        raise ValueError(f"{invalid} relevés ont une source, une clé ou une date invalide.")


def collect_features(db, statements, as_of: date):
    """Dernier relevé connu au plus tard à ``as_of``, une ligne par client, et variables.

    Les contrôles bloquants portent sur les relevés connus à ``as_of`` : clé et date
    présentes, source ``amex``, clé unique par client et date. Un relevé postérieur à
    ``as_of`` n'est pas lisible par cette extraction (il n'entre ni dans le dernier relevé
    ni dans le compteur) et ne bloque pas la date de référence.
    """
    columns = statement_columns(db, statements)
    required = {"source", ID_COLUMN, DATE_COLUMN}
    missing = required - {name for name, _ in columns}
    if missing:
        raise ValueError(f"relevés : colonnes manquantes {sorted(missing)}.")
    features = feature_columns(columns)
    if not features:
        raise ValueError("Aucune colonne de variable AmEx dans les relevés.")
    load_statements(db, statements)

    validate_statement_keys(db)

    duplicate = db.execute("""
        SELECT 1 FROM amex_statements WHERE S_2 <= ?
        GROUP BY customer_ID, S_2 HAVING count(*) > 1 LIMIT 1
    """, [as_of]).fetchone()
    if duplicate:
        raise ValueError("Plusieurs relevés partagent la même clé client et la même date.")

    measures = ", ".join(
        's."{}" AS "{}_last"'.format(
            column.replace('"', '""'), column.lower().replace('"', '""'))
        for column in features
    )
    return db.execute(f"""
        WITH latest AS (
            SELECT customer_ID, max(S_2) AS statement_date, count(*) AS statement_count
            FROM amex_statements
            WHERE S_2 <= ?
            GROUP BY customer_ID
        )
        SELECT 'amex' AS source, 'amex:' || latest.customer_ID AS customer_key,
               latest.statement_date, ?::DATE AS as_of, ? AS feature_version,
               latest.statement_count, {measures}
        FROM amex_statements s
        JOIN latest ON s.customer_ID = latest.customer_ID AND s.S_2 = latest.statement_date
        ORDER BY customer_key
    """, [as_of, as_of, FEATURE_VERSION]).fetch_arrow_table()


def coverage(db, statements, as_of: date):
    """Rapport agrégé de couverture à ``as_of`` (sans identifiants).

    ``customers_total`` : clients distincts présents dans les relevés (toutes dates) ;
    ``customers_known`` : clients avec au moins un relevé au plus tard à ``as_of`` ;
    ``customers_future_only`` : clients qui n'ont que des relevés postérieurs à ``as_of`` ;
    ``statements_future`` : nombre de relevés postérieurs écartés.
    """
    load_statements(db, statements)
    row = db.execute("""
        SELECT count(DISTINCT customer_ID) AS customers_total,
               count(DISTINCT customer_ID) FILTER (WHERE S_2 <= ?) AS customers_known,
               count(*) FILTER (WHERE S_2 > ?) AS statements_future,
               min(S_2) AS first_statement_date, max(S_2) AS last_statement_date
        FROM amex_statements
    """, [as_of, as_of]).fetchone()
    total, known, future_statements, first_date, last_date = row
    return {
        "customers_total": int(total),
        "customers_known": int(known),
        "customers_future_only": int(total - known),
        "statements_future": int(future_statements),
        "first_statement_date": first_date.isoformat() if first_date else None,
        "last_statement_date": last_date.isoformat() if last_date else None,
        "as_of": as_of.isoformat(),
        "feature_version": FEATURE_VERSION,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--statements", type=Path, required=True,
                        help="statements.parquet de T03 ou vue Parquet de gold_amex_statements.")
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--coverage", type=Path,
                        help="Rapport de couverture JSON (hors dépôt), sans identifiant.")
    args = parser.parse_args()
    output = args.output.resolve()
    if output.is_relative_to(Path(__file__).resolve().parents[2]) or output.exists():
        parser.error("Choisir un nouveau fichier de sortie hors du dépôt.")
    if args.coverage is not None:
        report = args.coverage.resolve()
        if report.is_relative_to(Path(__file__).resolve().parents[2]) or report.exists():
            parser.error("Choisir un nouveau fichier de couverture hors du dépôt.")
    with duckdb.connect(config={"memory_limit": "2GB", "threads": 2}) as db:
        features = collect_features(db, args.statements, args.as_of)
        db.from_arrow(features).write_parquet(str(output))
        if args.coverage is not None:
            report.write_text(json.dumps(coverage(db, args.statements, args.as_of), indent=2) + "\n",
                              encoding="utf-8")
    print(f"{features.num_rows} profils AmEx. Version {FEATURE_VERSION}.")


if __name__ == "__main__":
    main()
