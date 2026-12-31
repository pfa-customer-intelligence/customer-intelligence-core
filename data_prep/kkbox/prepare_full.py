"""Préparer l'historique KKBox complet (fichiers d'origine et ``_v2``) avec les règles de T02.

Le notebook T02 ne lit que les fichiers ``_v2`` : les journaux s'arrêtent à un seul mois. Ce script
ajoute ``transactions.csv``, ``user_logs.csv`` et ``train.csv``, puis fusionne chaque original avec
son ``_v2``.

- Les archives ``.7z`` sont lues **en flux** vers DuckDB : aucun CSV n'est décompressé sur le disque.
  L'empreinte SHA-256, la taille et le nombre de lignes du CSV sont calculés au passage.
- Mêmes règles que T02 (README, §6) : ``msno`` obligatoire, dates valides, indicateurs 0 ou 1,
  montants et mesures présents et non négatifs, ``total_secs`` <= 86 400. Une expiration antérieure à
  la transaction est conservée et signalée.
- Doublons exacts supprimés après la fusion, sur toutes les colonnes d'origine (empreinte 64 bits,
  comme T02).
- ``user_logs`` ne garde que ``msno``, ``date`` et ``total_secs``, un Parquet par mois.

Les fichiers ``_v2`` et ``members_v3`` doivent correspondre à ``reports/manifeste_sources.csv`` :
sinon le script s'arrête. Les sorties contiennent des identifiants : hors du dépôt.
"""

import argparse
import csv
import hashlib
import json
import os
import shutil
import tempfile
import threading
from pathlib import Path

import duckdb

MEMORY_LIMIT = "4GB"
MAX_SECS_PER_DAY = 86_400
AGE_BOUNDS = (10, 100)
MANIFEST = Path(__file__).resolve().parent / "reports" / "manifeste_sources.csv"
COLUMNS = {
    "members": ["msno", "city", "bd", "gender", "registered_via", "registration_init_time"],
    "train": ["msno", "is_churn"],
    "transactions": ["msno", "payment_method_id", "payment_plan_days", "plan_list_price", "actual_amount_paid",
                     "is_auto_renew", "transaction_date", "membership_expire_date", "is_cancel"],
    "user_logs": ["msno", "date", "num_25", "num_50", "num_75", "num_985", "num_100", "num_unq", "total_secs"],
}
#: Fichiers par table, dans l'ordre de fusion.
SOURCES = {
    "members": ["members_v3"],
    "train": ["train"],
    "train_v2": ["train_v2"],
    "transactions": ["transactions", "transactions_v2"],
    "user_logs": ["user_logs", "user_logs_v2"],
}
#: Remise Silver de T02 : un fichier ``_v2`` ou ``_v3`` par table, sans l'historique.
SILVER_SOURCES = {"members": "members_v3", "train": "train_v2", "transactions": "transactions_v2",
                  "user_logs": "user_logs_v2"}
SILVER_MANIFEST = Path(__file__).resolve().parent / "reports" / "synthese_exports.csv"


def table_of(name: str) -> str:
    return name.rsplit("_v", 1)[0]


def _date(column: str) -> str:
    return f"TRY_CAST(TRY_STRPTIME(regexp_replace(trim({column}), '\\.0$', ''), '%Y%m%d') AS DATE)"


def _number(column: str) -> str:
    return f"TRY_CAST(trim({column}) AS DOUBLE)"


def parsed_sql(table: str, every_column: bool = False) -> str:
    """Colonnes typées, ``rejet`` (premier motif T02, sinon NULL) et ``h`` (empreinte de la ligne)."""
    msno = "NULLIF(trim(msno), '')"
    if table == "members":
        low, high = AGE_BOUNDS
        fields = (f"{msno} AS msno, {_number('city')}::BIGINT AS city, "
                  f"CASE WHEN {_number('bd')} BETWEEN {low} AND {high} THEN {_number('bd')} END AS bd, "
                  f"COALESCE({_number('bd')} NOT BETWEEN {low} AND {high}, false) AS bd_raw_invalid, "
                  "CASE WHEN trim(gender) NOT IN ('', 'nan', 'None') THEN trim(gender) END AS gender, "
                  f"{_number('registered_via')}::BIGINT AS registered_via, "
                  f"{_date('registration_init_time')} AS registration_init_time")
        reject = "CASE WHEN msno IS NULL THEN 'clé absente' END"
    elif table == "train":
        fields = f"{msno} AS msno, {_number('is_churn')} AS is_churn"
        reject = ("CASE WHEN msno IS NULL THEN 'clé absente' "
                  "WHEN is_churn IS NULL OR is_churn NOT IN (0, 1) THEN 'cible invalide' END")
    elif table == "transactions":
        numbers = ["payment_method_id", "payment_plan_days", "plan_list_price", "actual_amount_paid",
                   "is_auto_renew", "is_cancel"]
        fields = ", ".join([f"{msno} AS msno", *(f"{_number(n)} AS {n}" for n in numbers),
                            *(f"{_date(n)} AS {n}" for n in ("transaction_date", "membership_expire_date"))])
        reject = ("CASE WHEN msno IS NULL THEN 'clé absente' "
                  "WHEN is_cancel IS NULL OR is_cancel NOT IN (0, 1) OR is_auto_renew IS NULL "
                  "OR is_auto_renew NOT IN (0, 1) THEN 'indicateur invalide' "
                  "WHEN payment_plan_days < 0 OR plan_list_price < 0 OR actual_amount_paid < 0 THEN 'valeur négative' "
                  "WHEN transaction_date IS NULL OR membership_expire_date IS NULL THEN 'date invalide' END")
    else:
        numbers = COLUMNS["user_logs"][2:]
        fields = ", ".join([f"{msno} AS msno", f"{_date('date')} AS date", *(f"{_number(n)} AS {n}" for n in numbers)])
        reject = ("CASE WHEN msno IS NULL THEN 'clé absente' WHEN date IS NULL THEN 'date invalide' "
                  f"WHEN {' OR '.join(f'{n} IS NULL' for n in numbers)} THEN 'mesure manquante' "
                  f"WHEN {' OR '.join(f'{n} < 0' for n in numbers)} THEN 'valeur négative' "
                  f"WHEN total_secs > {MAX_SECS_PER_DAY} THEN 'total_secs impossible' END")
    kept = "msno, date, total_secs" if table == "user_logs" and not every_column else "*"
    hashed = ", ".join(COLUMNS[table])
    return f"SELECT {kept}, {reject} AS rejet, hash({hashed}) AS h FROM (SELECT {fields} FROM source)"


class _Tee:
    """Destination du décompresseur : écrit dans le tube et calcule l'empreinte."""

    def __init__(self, target):
        self.target, self.digest, self.length = target, hashlib.sha256(), 0

    def write(self, data) -> int:
        self.digest.update(data)
        self.length += len(data)
        self.target.write(data)
        return len(data)

    # Interface attendue par py7zr (Py7zIO).
    def read(self, size=None):
        return b""

    def seek(self, offset, whence=0):
        return offset

    def seekable(self):
        return False

    def flush(self):
        self.target.flush()

    def close(self):
        self.flush()

    def size(self):
        return self.length


def _decompress(archive: Path, target, state: dict) -> None:
    """Décompresse l'unique CSV de l'archive dans ``target``."""
    try:
        with open(target, "wb", buffering=1 << 20) as pipe:
            tee = _Tee(pipe)
            if archive.suffix == ".csv":
                with archive.open("rb") as handle:
                    shutil.copyfileobj(handle, tee, 1 << 20)
            else:
                import py7zr

                class Factory(py7zr.io.WriterFactory):
                    def create(self, filename):
                        return tee

                with py7zr.SevenZipFile(archive) as opened:
                    if len([entry for entry in opened.list() if not entry.is_directory]) != 1:
                        raise ValueError(f"{archive.name} : un seul CSV attendu.")
                    opened.extractall(factory=Factory())
        state.update(sha256=tee.digest.hexdigest(), taille_octets=tee.length)
    except BaseException as error:  # transmis au fil principal
        state["error"] = error


def ingest(archive: Path, table: str, target: Path, connection, every_column: bool = False) -> dict:
    """Flux archive → DuckDB → Parquet typé avec motif de rejet. Renvoie empreinte, taille et lignes."""
    state: dict = {}
    with tempfile.TemporaryDirectory() as directory:
        fifo = os.path.join(directory, f"{table}.csv")
        os.mkfifo(fifo)
        thread = threading.Thread(target=_decompress, args=(archive, fifo, state), daemon=True)
        thread.start()
        names = "{" + ", ".join(f"'{name}': 'VARCHAR'" for name in COLUMNS[table]) + "}"
        source = (f"SELECT * FROM read_csv('{fifo}', header=true, delim=',', quote='\"', escape='\"', "
                  f"auto_detect=false, parallel=false, columns={names})")
        connection.execute(f"COPY (WITH source AS ({source}) {parsed_sql(table, every_column)}) TO '{target}' "
                           "(FORMAT parquet, COMPRESSION zstd)")
        thread.join()
    if "error" in state:
        raise state["error"]
    state["lignes"] = connection.execute(f"SELECT count(*) FROM '{target}'").fetchone()[0]
    return state


def check_manifest(name: str, state: dict, manifest: Path = MANIFEST) -> bool | None:
    """Vrai si le CSV est celui de T02 ; None si T02 ne l'avait pas lu ; erreur s'il est différent."""
    with Path(manifest).open(encoding="utf-8", newline="") as handle:
        known = {row["fichier"]: row for row in csv.DictReader(handle)}
    row = known.get(f"{name}.csv")
    if row is None:
        return None
    if row["sha256"] != state["sha256"] or int(row["taille_octets"]) != state["taille_octets"]:
        raise ValueError(f"{name}.csv : empreinte ou taille différente du manifeste T02.")
    return True


def finalize(table: str, stages: list[Path], output: Path, connection) -> dict:
    """Fusion, doublons exacts supprimés, exports. ``stages`` : Parquet d'``ingest``, original d'abord."""
    files = "[" + ", ".join(f"'{path}'" for path in stages) + "]"
    source = f"read_parquet({files})"
    rejected = dict(connection.execute(
        f"SELECT rejet, count(*) FROM {source} WHERE rejet IS NOT NULL GROUP BY 1 ORDER BY 1").fetchall())
    valid = connection.execute(f"SELECT count(*) FROM {source} WHERE rejet IS NULL").fetchone()[0]
    report = {"lignes_source": valid + sum(rejected.values()), "rejets": rejected}
    options = "(FORMAT parquet, COMPRESSION zstd)"
    if table == "user_logs":
        target = output / "user_logs"
        target.mkdir()
        months = [row[0] for row in connection.execute(
            f"SELECT DISTINCT strftime(date, '%Y-%m') FROM {source} WHERE rejet IS NULL ORDER BY 1").fetchall()]
        report["retenues"], report["cles_msno_date_en_double"] = 0, 0
        for month in months:
            path = target / f"{month}.parquet"
            connection.execute(
                f"COPY (SELECT msno, date, any_value(total_secs) AS total_secs FROM {source} "
                f"WHERE rejet IS NULL AND date >= DATE '{month}-01' AND date < DATE '{month}-01' + INTERVAL 1 MONTH "
                f"GROUP BY msno, date, h) TO '{path}' {options}")
            rows, keys = connection.execute(
                f"SELECT count(*), (SELECT count(*) FROM (SELECT 1 FROM '{path}' GROUP BY msno, date)) "
                f"FROM '{path}'").fetchone()
            report["retenues"] += rows
            report["cles_msno_date_en_double"] += rows - keys
    else:
        name = {"train": "train_clean", "train_v2": "train_v2_clean"}.get(table, f"{table}_clean")
        path = output / f"{name}.parquet"
        fields = [column for column in COLUMNS[table_of(table)]]
        if table == "members":
            select = "msno, city, bd, bd_raw_invalid, gender, registered_via, registration_init_time"
            query = f"SELECT DISTINCT ON (msno) {select} FROM {source} WHERE rejet IS NULL"
        elif table.startswith("train"):
            query = f"SELECT DISTINCT ON (msno) msno, is_churn::TINYINT AS is_churn FROM {source} WHERE rejet IS NULL"
        else:
            whole = {"payment_method_id", "payment_plan_days", "is_auto_renew", "is_cancel"}
            select = ", ".join(f"any_value({f})::BIGINT AS {f}" if f in whole else f"any_value({f}) AS {f}"
                               for f in fields if f != "msno")
            query = (f"SELECT msno, {select}, any_value(membership_expire_date < transaction_date)::TINYINT "
                     f"AS flag_expire_before_tx FROM {source} WHERE rejet IS NULL GROUP BY msno, h")
        connection.execute(f"COPY ({query}) TO '{path}' {options}")
        report["retenues"] = connection.execute(f"SELECT count(*) FROM '{path}'").fetchone()[0]
        if table == "transactions":
            report["expiration_avant_transaction_signalees"] = connection.execute(
                f"SELECT sum(flag_expire_before_tx)::BIGINT FROM '{path}'").fetchone()[0]
    report["doublons_supprimes"] = valid - report["retenues"]
    return report


def export_silver(raw: Path, output: Path, manifest: Path = MANIFEST, silver_manifest: Path = SILVER_MANIFEST,
                  memory_limit: str = MEMORY_LIMIT) -> dict:
    """Écrit la remise Silver de T02 (``<table>_clean.parquet``) à déposer dans MinIO.

    Les empreintes des CSV et les nombres de lignes exportées doivent être ceux des rapports de T02.
    """
    output.mkdir(parents=True)
    with Path(silver_manifest).open(encoding="utf-8", newline="") as handle:
        expected = {row["table"]: int(row["lignes_exportees"]) for row in csv.DictReader(handle)}
    connection, report = connect(output, memory_limit), {}
    for table, name in SILVER_SOURCES.items():
        archive = next((path for path in (raw / f"{name}.csv.7z", raw / f"{name}.csv") if path.exists()), None)
        if archive is None:
            raise ValueError(f"Source absente : {name}.csv.7z")
        stage, target = output / f"_etape_{name}.parquet", output / f"{table}_clean.parquet"
        state = ingest(archive, table, stage, connection, every_column=True)
        check_manifest(name, state, manifest)
        # Types entiers de T02 ; les montants, les durées d'écoute et l'âge restent décimaux.
        decimals = {"plan_list_price", "actual_amount_paid", "total_secs", "bd"}
        whole = [c for c in COLUMNS[table] if c not in decimals | {"msno", "gender"} and "date" not in c and "time" not in c]
        casts = ", ".join(f"{column}::BIGINT AS {column}" for column in whole)
        days = [c for c in COLUMNS[table] if "date" in c or "time" in c]
        dates = "".join(f", {column}::TIMESTAMP AS {column}" for column in days)
        connection.execute(
            f"COPY (SELECT 'kkbox' AS source_system, false AS is_simulated, * EXCLUDE (rejet, h) REPLACE ({casts}{dates}) "
            f"FROM '{stage}' WHERE rejet IS NULL "
            f"QUALIFY row_number() OVER (PARTITION BY {'msno' if table in ('members', 'train') else 'msno, h'}) = 1) "
            f"TO '{target}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 100000)")
        stage.unlink()
        rows = connection.execute(f"SELECT count(*) FROM '{target}'").fetchone()[0]
        if rows != expected[table]:
            raise ValueError(f"{table} : {rows} lignes exportées, {expected[table]} dans la synthèse de T02.")
        report[table] = {"source": f"{name}.csv", "sha256_source": state["sha256"], "lignes": rows}
    connection.close()
    shutil.copyfile(silver_manifest, output / "synthese_exports.csv")
    return report


def monthly_coverage(output: Path, connection) -> list[dict]:
    """Par mois : transactions, lignes, membres et jours couverts par les journaux."""
    rows = connection.execute(f"""
        WITH t AS (SELECT strftime(transaction_date, '%Y-%m') AS mois, count(*) AS transactions
                   FROM '{output / 'transactions_clean.parquet'}' GROUP BY 1),
             l AS (SELECT strftime(date, '%Y-%m') AS mois, count(*) AS journaux,
                          approx_count_distinct(msno) AS membres, count(DISTINCT date) AS jours,
                          extract(day FROM last_day(min(date))) AS jours_du_mois
                   FROM read_parquet('{output / 'user_logs'}/*.parquet') GROUP BY 1)
        SELECT mois, COALESCE(transactions, 0), COALESCE(journaux, 0), COALESCE(membres, 0),
               COALESCE(jours, 0), jours_du_mois
        FROM t FULL JOIN l USING (mois) ORDER BY mois""").fetchall()
    names = ("mois", "transactions", "journaux", "membres_avec_journaux_approx", "jours_avec_journaux", "jours_du_mois")
    return [dict(zip(names, row, strict=True)) for row in rows]


def connect(work: Path, memory_limit: str = MEMORY_LIMIT, threads: int = 6):
    connection = duckdb.connect()
    connection.execute(f"SET memory_limit='{memory_limit}'; SET threads={threads}; "
                       f"SET temp_directory='{work / 'duckdb_tmp'}'; SET preserve_insertion_order=false")
    return connection


def run(raw: Path, output: Path, tables, manifest: Path = MANIFEST, memory_limit: str = MEMORY_LIMIT) -> dict:
    """Prépare ``tables`` ; le rapport est complété à chaque appel (``rapport_historique.json``)."""
    output.mkdir(parents=True, exist_ok=True)
    report_path = output / "rapport_historique.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {
        "sources": {}, "tables": {}}
    connection = connect(output, memory_limit)
    for table in tables:
        stages = []
        for name in SOURCES[table]:
            archive = next((path for path in (raw / f"{name}.csv.7z", raw / f"{name}.csv") if path.exists()), None)
            if archive is None:
                raise ValueError(f"Source absente : {name}.csv.7z")
            stage = output / f"_etape_{name}.parquet"
            state = ingest(archive, table_of(table), stage, connection)
            state["conforme_t02"] = check_manifest(name, state, manifest)
            report["sources"][f"{name}.csv"] = state
            stages.append(stage)
        report["tables"][table] = finalize(table, stages, output, connection)
        for stage in stages:
            stage.unlink()
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if (output / "transactions_clean.parquet").exists() and (output / "user_logs").exists():
        report["couverture_mensuelle"] = monthly_coverage(output, connection)
        report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    connection.close()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, required=True, help="Dossier des archives Kaggle (.csv.7z).")
    parser.add_argument("--output", type=Path, required=True, help="Dossier de sortie, hors du dépôt.")
    parser.add_argument("--table", action="append", choices=SOURCES, dest="tables", help="Défaut : toutes.")
    parser.add_argument("--silver", action="store_true",
                        help="Écrire la remise Silver de T02 (fichiers _v2 et _v3 seulement) dans un nouveau dossier.")
    args = parser.parse_args()
    if args.silver and args.tables:
        parser.error("--silver écrit toujours les quatre tables.")
    output = args.output.resolve()
    if output.is_relative_to(Path(__file__).resolve().parents[2]):
        parser.error("Les tables contiennent des identifiants : sortie hors du dépôt.")
    try:
        report = (export_silver(args.raw.resolve(), output) if args.silver
                  else run(args.raw.resolve(), output, args.tables or list(SOURCES)))
    except (ValueError, FileExistsError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
