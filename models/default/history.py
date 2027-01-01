"""Variables AmEx v2 : tout l'historique des relevés d'un client, une ligne par client (T38).

Lecture de ``statements.parquet`` par groupes de clients (tranches de ``customer_ID``, colonne triée dans l'export) :
chaque groupe ne lit que ses relevés, le résultat ne dépend donc pas des autres clients. Ni ``target`` ni
``partition`` ne sont lus. Une valeur absente reste absente ; un client avec un seul relevé n'a ni écart type ni
évolution. Sorties hors du dépôt : ``groupe-*.parquet``, puis ``matrice.npy`` et ses clés, dans l'ordre du jeu v1.
"""

import argparse
import json
import time
from pathlib import Path

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from .contract import CATEGORICAL_FEATURES, KEY_PREFIX, NUMERIC_FEATURES
from .dataset import output_outside_repo

FEATURE_VERSION_V2 = "amex_default_features_v2"

#: Mesures d'une variable numérique. Le suffixe suit le nom d'origine : ``P_2_mean``.
LAST, MEAN, STD, MIN, MAX, FIRST, LAST_MINUS_MEAN, LAST_MINUS_FIRST = (
    "last", "mean", "std", "min", "max", "first", "last_minus_mean", "last_minus_first")
DISTINCT = "distinct"
HISTORY = ("n_statements", "days_covered", "mean_days_between", "last_days_between")

#: Familles ajoutées l'une après l'autre dans la comparaison. La première contient les variables de v1.
FAMILIES = {
    "dernier relevé": ("n_statements", *(f"{name}_{LAST}" for name in (*NUMERIC_FEATURES, *CATEGORICAL_FEATURES))),
    "moyennes et extrêmes": tuple(f"{name}_{part}" for part in (MEAN, STD, MIN, MAX) for name in NUMERIC_FEATURES),
    "évolutions": (*(f"{name}_{part}" for part in (FIRST, LAST_MINUS_MEAN, LAST_MINUS_FIRST) for name in NUMERIC_FEATURES),
                   *(f"{name}_{DISTINCT}" for name in CATEGORICAL_FEATURES), *HISTORY[1:]),
}
FEATURES_V2 = tuple(name for names in FAMILIES.values() for name in names)
#: Variables lues comme des catégories : la dernière valeur des onze variables catégorielles.
CATEGORICAL_V2 = tuple(f"{name}_{LAST}" for name in CATEGORICAL_FEATURES)

GROUPS, BLOCK = 12, 16
MEMORY_LIMIT, THREADS = "2500MB", 8


def history_sql() -> list[str]:
    """Nombre et rythme des relevés. ``back`` : 1 pour le dernier relevé du client, ``rank`` : 1 pour le premier."""
    return ["max(S_2) AS prediction_at", "count(*)::FLOAT AS n_statements",
            "(max(S_2) - min(S_2))::FLOAT AS days_covered",
            "(CASE WHEN count(*) > 1 THEN (max(S_2) - min(S_2)) / (count(*) - 1) END)::FLOAT AS mean_days_between",
            "(max(S_2) - max(S_2) FILTER (back = 2))::FLOAT AS last_days_between"]


def categorical_sql(name: str) -> list[str]:
    return [f'max("{name}") FILTER (back = 1) AS {name}_{LAST}', f'count(DISTINCT "{name}")::FLOAT AS {name}_{DISTINCT}']


def numeric_sql(name: str) -> tuple[list[str], list[str]]:
    """Agrégats d'une variable, puis mesures finales : écarts calculés en double, résultat en ``FLOAT``."""
    return ([f'max("{name}") FILTER (back = 1) AS l_{name}', f'max("{name}") FILTER (rank = 1) AS f_{name}',
             f'avg("{name}"::DOUBLE) AS a_{name}', f'stddev_samp("{name}"::DOUBLE) AS s_{name}',
             f'min("{name}") AS i_{name}', f'max("{name}") AS x_{name}'],
            [f"l_{name} AS {name}_{LAST}", f"f_{name} AS {name}_{FIRST}", f"a_{name}::FLOAT AS {name}_{MEAN}",
             f"s_{name}::FLOAT AS {name}_{STD}", f"i_{name} AS {name}_{MIN}", f"x_{name} AS {name}_{MAX}",
             f"(CASE WHEN n > 1 THEN l_{name}::DOUBLE - a_{name} END)::FLOAT AS {name}_{LAST_MINUS_MEAN}",
             f"(CASE WHEN n > 1 THEN l_{name}::DOUBLE - f_{name}::DOUBLE END)::FLOAT AS {name}_{LAST_MINUS_FIRST}"])


def connect() -> duckdb.DuckDBPyConnection:
    connection = duckdb.connect()
    connection.execute(f"SET memory_limit='{MEMORY_LIMIT}'; SET threads={THREADS}; SET preserve_insertion_order=false")
    return connection


def bounds(connection, statements: Path, groups: int) -> list[str]:
    """Premier ``customer_ID`` de chaque groupe ; groupes de même nombre de clients."""
    return [row[0] for row in connection.execute(
        f"SELECT min(customer_ID) FROM (SELECT customer_ID, ntile({int(groups)}) OVER (ORDER BY customer_ID) AS part "
        f"FROM (SELECT DISTINCT customer_ID FROM '{statements}')) GROUP BY part ORDER BY part").fetchall()]


def compute_group(connection, statements: Path, low: str, high: str | None, output: Path) -> int:
    """Une ligne par client de la tranche ``low`` (incluse) à ``high`` (exclue).

    Les variables sont agrégées par paquets : une seule requête de 1 400 agrégats est bien plus lente.
    """
    upper = "AND customer_ID < ?" if high is not None else ""
    names = ", ".join(f'"{name}"' for name in (*NUMERIC_FEATURES, *CATEGORICAL_FEATURES))
    connection.execute(f"""CREATE OR REPLACE TEMP TABLE rangs AS
        SELECT customer_ID, S_2, (row_number() OVER client)::INTEGER AS rank,
               (count(*) OVER (PARTITION BY customer_ID) - row_number() OVER client + 1)::INTEGER AS back
        FROM '{statements}' WHERE customer_ID >= ? {upper} WINDOW client AS (PARTITION BY customer_ID ORDER BY S_2)""",
                       [low, *([high] if high is not None else [])])
    connection.execute(f"""CREATE OR REPLACE TEMP TABLE releves AS
        SELECT r.*, {names} FROM rangs r JOIN '{statements}' USING (customer_ID, S_2) WHERE customer_ID >= ? {upper}""",
                       [low, *([high] if high is not None else [])])
    general = [*history_sql(), *(line for name in CATEGORICAL_FEATURES for line in categorical_sql(name))]
    tables = [connection.execute(f"SELECT '{KEY_PREFIX}' || customer_ID AS customer_key, {', '.join(general)} "
                                 "FROM releves GROUP BY customer_ID ORDER BY customer_ID").fetch_arrow_table()]
    for start in range(0, len(NUMERIC_FEATURES), BLOCK):
        steps = [numeric_sql(name) for name in NUMERIC_FEATURES[start:start + BLOCK]]
        inner, final = (", ".join(line for step in steps for line in step[side]) for side in (0, 1))
        tables.append(connection.execute(f"SELECT {final} FROM (SELECT customer_ID, count(*) AS n, {inner} FROM releves GROUP BY customer_ID) "
                                         "ORDER BY customer_ID").fetch_arrow_table())
    connection.execute("DROP TABLE releves; DROP TABLE rangs")
    columns = {name: table[name] for table in tables for name in table.column_names}
    pq.write_table(pa.table(columns), output, compression="zstd")
    return len(tables[0])


def compute(statements: Path, folder: Path, groups: int = GROUPS) -> int:
    """Calcule tous les groupes ; un groupe déjà écrit est gardé (reprise)."""
    folder.mkdir(parents=True, exist_ok=True)
    with connect() as connection:
        starts, rows = bounds(connection, statements, groups), 0
        for number, low in enumerate(starts):
            path, started = folder / f"groupe-{number:02d}.parquet", time.time()
            if not path.exists():
                partial = path.with_suffix(".partiel")
                compute_group(connection, statements, low, starts[number + 1] if number + 1 < len(starts) else None, partial)
                partial.rename(path)
            rows += connection.execute(f"SELECT count(*) FROM '{path}'").fetchone()[0]
            print(json.dumps({"groupe": number, "clients": rows, "secondes": round(time.time() - started, 1)}), flush=True)
    return rows


def fit_categories(values: dict, training) -> dict:
    """Modalités observées dans l'apprentissage, triées ; leur rang sert de code."""
    return {name: sorted({value for value in values[name][training] if value is not None}) for name in CATEGORICAL_V2}


def encode(values, categories: list[str]) -> np.ndarray:
    """Code d'une modalité ; absente ou jamais vue dans l'apprentissage : NaN."""
    codes = {value: float(code) for code, value in enumerate(categories)}
    return np.array([codes.get(value, np.nan) for value in values], dtype="float32")


def build_matrix(folder: Path, clients: Path, output: Path) -> dict:
    """Matrice ``float32`` (clients × FEATURES_V2) dans l'ordre de ``customer_key``, avec partition et cible de v1.

    Les modalités sont apprises sur la partition d'apprentissage. Écriture par groupe dans un fichier projeté en mémoire.
    """
    output.mkdir(parents=True)
    with connect() as connection:
        base = connection.execute(f"SELECT customer_key, partition, target::TINYINT AS target FROM '{clients}' ORDER BY customer_key").fetchnumpy()
        keys, partition, target = (np.ma.getdata(base[name]) for name in ("customer_key", "partition", "target"))
        files = sorted(folder.glob("groupe-*.parquet"))
        numeric = [name for name in FEATURES_V2 if name not in CATEGORICAL_V2]
        names = ", ".join(CATEGORICAL_V2)
        found = connection.execute(f"SELECT customer_key, {names} FROM read_parquet({[str(f) for f in files]}) ORDER BY customer_key").fetch_arrow_table()
        if len(found) != len(keys) or found["customer_key"].to_pylist() != keys.tolist():
            raise ValueError("Les clients des variables v2 et du jeu v1 diffèrent.")
        values = {name: np.array(found[name].to_pylist(), dtype=object) for name in CATEGORICAL_V2}
        categories = fit_categories(values, partition == "train")
        matrix = np.lib.format.open_memmap(output / "matrice.npy", mode="w+", dtype="float32", shape=(len(keys), len(FEATURES_V2)))
        position = {name: index for index, name in enumerate(FEATURES_V2)}
        start = 0
        for path in files:
            part = connection.execute(f"SELECT {', '.join(numeric)} FROM '{path}' ORDER BY customer_key").fetchnumpy()
            rows = len(part[numeric[0]])
            block = np.empty((rows, len(FEATURES_V2)), dtype="float32")
            for name in numeric:
                block[:, position[name]] = np.ma.filled(part.pop(name), np.nan)
            for name in CATEGORICAL_V2:
                block[:, position[name]] = encode(values[name][start:start + rows], categories[name])
            matrix[start:start + rows] = block
            start += rows
        matrix.flush()
    np.savez_compressed(output / "clients.npz", key=keys.astype(str), partition=partition.astype(str), target=target.astype("int8"))
    description = {"feature_version": FEATURE_VERSION_V2, "rows": len(keys), "features": list(FEATURES_V2), "categories": categories}
    (output / "description.json").write_text(json.dumps(description, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return description


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--statements", type=Path, required=True, help="Export Silver T03.")
    parser.add_argument("--clients", type=Path, required=True, help="Jeu client v1 : ordre, partition et cible.")
    parser.add_argument("--output-dir", type=Path, required=True, help="Dossier hors du dépôt.")
    args = parser.parse_args()
    output = output_outside_repo(args.output_dir)
    rows = compute(args.statements, output / "groupes")
    description = build_matrix(output / "groupes", args.clients, output / "matrice")
    print(json.dumps({"clients": rows, "variables": len(description["features"])}))


if __name__ == "__main__":
    main()
