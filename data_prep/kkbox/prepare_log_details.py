"""Journaux d'écoute KKBox avec les compteurs de titres, un Parquet par mois (T37).

``prepare_full.py`` ne garde que ``total_secs``. Les variables ``kkbox_behavior_v2`` demandent aussi les
titres différents et les titres écoutés en entier. Mêmes règles que T02 : clé et date obligatoires, mesures
présentes et non négatives, ``total_secs`` <= 86 400, doublons exacts supprimés. Seuls les jours à partir de
``--from-date`` sont écrits ; les lignes sont toutes lues et comptées.

Le CSV arrive sur l'entrée standard (``-``), ce qui permet un décompresseur rapide, ou depuis un fichier.
L'empreinte SHA-256 du flux est calculée au passage. ``--reference`` compare le résultat, mois par mois, aux
journaux de ``prepare_full.py`` (lignes et secondes) et s'arrête à la première différence.

    7z x -so user_logs.csv.7z | python -m data_prep.kkbox.prepare_log_details --source user_logs=- \\
        --source user_logs_v2=user_logs_v2.csv --from-date 2015-12-01 --output journaux --reference user_logs
"""

import argparse
import hashlib
import json
import queue
import sys
import threading
from pathlib import Path

import duckdb
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

from .prepare_full import COLUMNS, MAX_SECS_PER_DAY, check_manifest

COUNTERS = ("num_25", "num_50", "num_75", "num_985", "num_100", "num_unq")
TYPES = {"msno": pa.string(), "date": pa.int32(), **{name: pa.int64() for name in COUNTERS}, "total_secs": pa.float64()}
BLOCK = 128 << 20


def blocks(stream, state: dict, size: int = BLOCK):
    """Blocs de lignes entières, lus dans un fil à part ; ``state`` reçoit empreinte et taille."""
    waiting: queue.Queue = queue.Queue(maxsize=3)

    def read():
        digest, length, rest = hashlib.sha256(), 0, b""
        try:
            while data := stream.read(size):
                digest.update(data)
                length += len(data)
                cut = data.rfind(b"\n") + 1
                if cut:
                    waiting.put(rest + data[:cut])
                    rest = data[cut:]
                else:
                    rest += data
            if rest:
                waiting.put(rest)
            state.update(sha256=digest.hexdigest(), taille_octets=length)
        except BaseException as error:  # transmis au fil principal
            state["error"] = error
        waiting.put(None)

    threading.Thread(target=read, daemon=True).start()
    while (block := waiting.get()) is not None:
        yield block
    if "error" in state:
        raise state["error"]


def parse(block: bytes) -> pa.Table:
    return pacsv.read_csv(
        pa.BufferReader(block), read_options=pacsv.ReadOptions(column_names=COLUMNS["user_logs"], block_size=8 << 20),
        convert_options=pacsv.ConvertOptions(column_types=TYPES, strings_can_be_null=True))


def clean(table: pa.Table, rejected: dict) -> pa.Table:
    """Lignes valides, date convertie ; ``rejected`` compte les rejets par premier motif, comme T02."""
    date = pc.cast(pc.strptime(pc.cast(table["date"], pa.string()), format="%Y%m%d", unit="s", error_is_null=True), pa.date32())
    table = table.set_column(1, "date", date)
    measures = [*COUNTERS, "total_secs"]
    anyof = lambda masks: pc.fill_null(pc.max_element_wise(*(pc.cast(pc.fill_null(m, False), pa.int8()) for m in masks)), 0)
    rules = (("clé absente", [pc.is_null(table["msno"])]), ("date invalide", [pc.is_null(date)]),
             ("mesure manquante", [pc.is_null(table[name]) for name in measures]),
             ("valeur négative", [pc.less(table[name], 0) for name in measures]),
             ("total_secs impossible", [pc.greater(table["total_secs"], MAX_SECS_PER_DAY)]))
    valid = None
    for reason, masks in rules:
        bad = pc.equal(anyof(masks), 1)
        first = bad if valid is None else pc.and_(bad, valid)
        count = pc.sum(first).as_py() or 0
        if count:
            rejected[reason] = rejected.get(reason, 0) + count
        valid = pc.invert(bad) if valid is None else pc.and_not(valid, bad)
    return table.filter(valid)


def stage(stream, name: str, first_day, folder: Path, writers: dict) -> dict:
    """Lit un CSV et ajoute ses lignes valides aux fichiers mensuels d'étape."""
    state, rejected, rows = {}, {}, 0
    for index, block in enumerate(blocks(stream, state)):
        if index == 0:
            header, _, block = block.partition(b"\n")
            if header.decode("utf-8-sig").strip().split(",") != COLUMNS["user_logs"]:
                raise ValueError(f"{name}.csv : en-tête inattendu.")
        if not block:
            continue
        table = parse(block)
        rows += table.num_rows
        table = clean(table, rejected)
        table = table.filter(pc.greater_equal(table["date"], pa.scalar(first_day, pa.date32())))
        months = pc.strftime(table["date"], format="%Y-%m")
        for month in pc.unique(months).to_pylist():
            part = table.filter(pc.equal(months, month))
            if month not in writers:
                writers[month] = pq.ParquetWriter(folder / f"_etape_{month}.parquet", part.schema, compression="lz4")
            writers[month].write_table(part)
    return {**{key: state[key] for key in ("sha256", "taille_octets")}, "lignes": rows, "rejets": rejected,
            "conforme_t02": check_manifest(name, state)}


def compare(path: Path, reference: Path, connection) -> None:
    """Mêmes lignes et mêmes secondes que les journaux de ``prepare_full.py``."""
    sql = "SELECT count(*), sum(total_secs::DECIMAL(18,3)), sum(hash(msno, date) % 1000003) FROM read_parquet(?)"
    found, expected = (connection.execute(sql, [str(p)]).fetchone() for p in (path, reference))
    if found != expected:
        raise ValueError(f"{path.name} diffère des journaux de référence : {found} contre {expected}.")


def run(sources, first_day, output: Path, reference: Path | None = None, memory_limit: str = "3GB") -> dict:
    output.mkdir(parents=True)
    report, writers = {"from_date": first_day.isoformat(), "sources": {}, "mois": {}}, {}
    for name, source in sources:
        stream = sys.stdin.buffer if source == "-" else open(source, "rb")
        report["sources"][f"{name}.csv"] = stage(stream, name, first_day, output, writers)
    for writer in writers.values():
        writer.close()
    connection = duckdb.connect()
    connection.execute(f"SET memory_limit='{memory_limit}'; SET threads=6; SET preserve_insertion_order=false; "
                       f"SET temp_directory='{output / 'duckdb_tmp'}'")
    for month in sorted(writers):
        staged, path = output / f"_etape_{month}.parquet", output / f"{month}.parquet"
        before = pq.ParquetFile(staged).metadata.num_rows
        connection.execute(f"COPY (SELECT DISTINCT * FROM '{staged}') TO '{path}' (FORMAT parquet, COMPRESSION zstd)")
        staged.unlink()
        rows = pq.ParquetFile(path).metadata.num_rows
        report["mois"][month] = {"lignes": rows, "doublons_supprimes": before - rows}
        if reference is not None:
            compare(path, reference / path.name, connection)
            report["mois"][month]["conforme_reference"] = True
    connection.close()
    (output / "rapport.json").write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", action="append", required=True, help="nom=chemin du CSV, ou nom=- pour l'entrée standard.")
    parser.add_argument("--from-date", type=pd.Timestamp, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--reference", type=Path, help="Dossier user_logs de prepare_full.py.")
    args = parser.parse_args()
    output = args.output.resolve()
    if output.is_relative_to(Path(__file__).resolve().parents[2]):
        parser.error("Les journaux contiennent des identifiants : sortie hors du dépôt.")
    sources = [tuple(item.split("=", 1)) for item in args.source]
    if any(len(item) != 2 for item in sources) or sum(path == "-" for _, path in sources) > 1:
        parser.error("Écrire --source nom=chemin ; une seule source sur l'entrée standard.")
    try:
        print(json.dumps(run(sources, args.from_date.date(), output, args.reference), indent=2, ensure_ascii=False))
    except (ValueError, FileExistsError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
