"""Import reproductible d'un lot Silver (MinIO) vers la zone de dépôt PostgreSQL (T06, DE-01).

Un lot est identifié par (source, identifiant de lot). Son empreinte d'entrée est calculée à partir
des SHA-256 des fichiers Parquet et de l'origine. Règles :

* même lot, même empreinte, déjà importé  -> rien n'est rechargé (répétition tracée) ;
* autre identifiant de lot, mêmes fichiers  -> rien n'est rechargé (doublon tracé) ;
* même identifiant de lot, contenu différent -> refus (conflit) ;
* tout le chargement d'un lot tient dans une seule transaction : un échec ne laisse aucune ligne.
"""

import hashlib
import io
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import psycopg
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pacsv
import pyarrow.parquet as pq
from dotenv import load_dotenv
from psycopg import sql
from psycopg.types.json import Jsonb
from psycopg.conninfo import make_conninfo

from contract import CONTRACTS_DIR, check_schema, customer_key, load_contract, row_violations, snake
from objectstore import BatchStoreError, select_batch_files, sha256

PROCESSING_VERSION = "ingest-0.1.0"
BATCH_ROWS = 100_000
TOKEN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")
SCHEMA_SQL = Path(__file__).with_name("schema.sql")
RESERVED = {"customer_key"}


class ImportBlocked(Exception):
    """Le lot est refusé avant ou pendant le chargement ; rien n'est publié."""


class ImportConflict(Exception):
    """L'identifiant du lot est déjà pris par un autre contenu, ou un import est en cours."""


@dataclass
class ImportResult:
    status: str  # loaded | skipped_duplicate
    source: str
    batch_id: str
    batch_pk: int | None
    rows_read: int = 0
    rows_loaded: int = 0
    rows_rejected: int = 0
    detail: str = ""


def dsn_from_environment():
    load_dotenv(Path(__file__).resolve().parents[2] / ".env", encoding="utf-8-sig")
    password = os.getenv("POSTGRES_PASSWORD")
    if not password or not os.getenv("POSTGRES_USER"):
        raise ValueError("Renseigner POSTGRES_USER et POSTGRES_PASSWORD dans .env.")
    return make_conninfo(
        host=os.getenv("POSTGRES_HOST", "localhost"), port=os.getenv("POSTGRES_PORT", "5432"),
        user=os.environ["POSTGRES_USER"], password=password,
        dbname=os.getenv("POSTGRES_DB", "customer_intelligence"),
    )


def apply_schema(conn):
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('t06:schema'))")
        conn.execute(SCHEMA_SQL.read_text(encoding="utf-8"))


def input_fingerprint(origin, files):
    """Empreinte des entrées : fichiers (table, nom, SHA-256) et origine, indépendante du code."""
    lines = sorted(f"{table}\t{f.name}\t{f.sha256}" for table, f in files.items())
    return hashlib.sha256("\n".join([*lines, f"origin={origin}"]).encode("utf-8")).hexdigest()


def pg_type(arrow_type):
    t = arrow_type
    if pa.types.is_boolean(t):
        return "boolean"
    if pa.types.is_int8(t) or pa.types.is_int16(t) or pa.types.is_uint8(t):
        return "smallint"
    if pa.types.is_int32(t) or pa.types.is_uint16(t):
        return "integer"
    if pa.types.is_int64(t) or pa.types.is_uint32(t):
        return "bigint"
    if pa.types.is_uint64(t):
        return "numeric(20,0)"
    if pa.types.is_float16(t) or pa.types.is_float32(t):
        return "real"
    if pa.types.is_float64(t):
        return "double precision"
    if pa.types.is_string(t) or pa.types.is_large_string(t):
        return "text"
    if pa.types.is_date(t):
        return "date"
    if pa.types.is_timestamp(t):
        return "timestamp with time zone" if t.tz else "timestamp without time zone"
    if pa.types.is_decimal(t):
        return f"numeric({t.precision},{t.scale})"
    raise ImportBlocked(f"Type Parquet non pris en charge : {t}")


def _staging(table):
    return sql.Identifier("staging", table.target)


def _data_fields(table, schema):
    """Colonnes du fichier copiées telles quelles ; la clé client fournie par le fichier va dans `customer_key`."""
    return [field for field in schema if field.name != table.customer_key_column]


def ensure_target(conn, table, schema):
    """Crée la table de dépôt au premier lot ; ensuite, un schéma différent bloque (DAT-03)."""
    expected = {}
    for field in _data_fields(table, schema):
        name = snake(field.name)
        if name in RESERVED:
            raise ImportBlocked(f"{table.name} : la colonne {field.name} entre en conflit avec une colonne technique.")
        expected[name] = pg_type(field.type)
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"t06:ddl:{table.target}",))
    exists = conn.execute("SELECT to_regclass(%s)", (f"staging.{table.target}",)).fetchone()[0]
    if exists is None:
        columns = [
            sql.SQL("_batch_pk bigint NOT NULL"), sql.SQL("_source text NOT NULL"),
            sql.SQL("_origin text NOT NULL"), sql.SQL("_row_number bigint NOT NULL"),
            sql.SQL("customer_key text NOT NULL"),
            *(sql.SQL("{} {}").format(sql.Identifier(n), sql.SQL(t)) for n, t in expected.items()),
        ]
        conn.execute(sql.SQL("CREATE TABLE {} ({})").format(_staging(table), sql.SQL(", ").join(columns)))
        keys = [sql.Identifier(snake(k)) for k in table.key]
        index = sql.Identifier(f"{table.target}_batch_key")
        conn.execute(sql.SQL("CREATE {} INDEX {} ON {} (_batch_pk{})").format(
            sql.SQL("UNIQUE" if keys else ""), index, _staging(table),
            sql.SQL("".join(", " + k.as_string(conn) for k in keys)),
        ))
        return
    rows = conn.execute(
        """SELECT a.attname, format_type(a.atttypid, a.atttypmod)
           FROM pg_attribute a WHERE a.attrelid = to_regclass(%s) AND a.attnum > 0 AND NOT a.attisdropped
             AND a.attname NOT IN ('_batch_pk', '_source', '_origin', '_row_number', 'customer_key')""",
        (f"staging.{table.target}",),
    ).fetchall()
    actual = dict(rows)
    if actual != expected:
        diff = sorted(set(actual) ^ set(expected)) or [n for n in expected if actual[n] != expected[n]]
        raise ImportBlocked(
            f"Le schéma du fichier {table.file} diffère de staging.{table.target} "
            f"(colonnes ou types : {', '.join(diff)}). Une évolution de schéma exige une migration validée."
        )


def _temp_columns(table, schema):
    return [(snake(f.name), pg_type(f.type)) for f in _data_fields(table, schema)]


def load_table(loader, source, origin, batch_pk, table, path, reject_limit):
    """Charge un fichier dans la transaction `loader`. Retourne les compteurs et un échantillon de rejets."""
    with pq.ParquetFile(path) as parquet:
        return _load_parquet(loader, source, origin, batch_pk, table, parquet, reject_limit)


def _load_parquet(loader, source, origin, batch_pk, table, parquet, reject_limit):
    schema = parquet.schema_arrow
    ensure_target(loader, table, schema)
    columns = _temp_columns(table, schema)
    names = [name for name, _ in columns]
    fields = [field.name for field in _data_fields(table, schema)]
    temp = sql.Identifier(f"_load_{table.target}")
    loader.execute(sql.SQL("CREATE TEMP TABLE {} (_row_number bigint, customer_key text, {}) ON COMMIT DROP").format(
        temp, sql.SQL(", ").join(sql.SQL("{} {}").format(sql.Identifier(n), sql.SQL(t)) for n, t in columns)))

    read = rejected = copied = 0
    summary = Counter()
    samples = []
    copy_sql = sql.SQL("COPY {} (_row_number, customer_key, {}) FROM STDIN WITH (FORMAT csv, NULL '')").format(
        temp, sql.SQL(", ").join(sql.Identifier(n) for n in names))
    with loader.cursor() as cursor, cursor.copy(copy_sql) as copy:
        for batch in parquet.iter_batches(batch_size=BATCH_ROWS):
            count = batch.num_rows
            numbers = pa.array(range(read + 1, read + count + 1), pa.int64())
            bad = None
            for reason, (column, mask) in row_violations(batch, table, source).items():
                summary[reason] += pc.sum(mask.cast(pa.int64())).as_py()
                room = reject_limit - len(samples)
                if room > 0:
                    for index in pc.indices_nonzero(mask)[:room].to_pylist():
                        value = batch.column(column)[index].as_py()
                        samples.append((read + index + 1, reason, column, None if value is None else str(value)[:200]))
                bad = mask if bad is None else pc.or_(bad, mask)
            if bad is not None:
                keep = pc.invert(bad)
                rejected += count - pc.sum(keep.cast(pa.int64())).as_py()
                batch, numbers = batch.filter(keep), numbers.filter(keep)
            read += count
            if batch.num_rows == 0:
                continue
            if table.customer_key_column:  # valeur du fichier, contrôlée par row_violations
                key = batch.column(table.customer_key_column)
            else:
                key = customer_key(table, batch.column(table.customer_id_column), source)
            out = pa.Table.from_arrays([numbers, key, *(batch.column(f) for f in fields)],
                                       names=["_row_number", "customer_key", *names])
            buffer = io.BytesIO()
            pacsv.write_csv(out, buffer, pacsv.WriteOptions(include_header=False))
            copy.write(buffer.getvalue())
            copied += batch.num_rows

    insert_columns = sql.SQL(", ").join(sql.Identifier(n) for n in names)
    source_rows = sql.SQL("SELECT * FROM {}").format(temp)
    duplicates = 0
    if table.key and copied:
        keys = sql.SQL(", ").join(sql.Identifier(snake(k)) for k in table.key)
        # Détection sur les seules colonnes de clé : pas de tri des lignes entières quand il n'y a aucun doublon.
        duplicates = loader.execute(
            sql.SQL("SELECT {copied} - (SELECT count(*) FROM (SELECT 1 FROM {} GROUP BY {}) g)").format(
                temp, keys, copied=sql.Literal(copied))).fetchone()[0]
        if duplicates:
            ranked = sql.SQL("SELECT *, row_number() OVER (PARTITION BY {} ORDER BY _row_number) AS _rank FROM {}").format(keys, temp)
            source_rows = sql.SQL("SELECT * FROM ({}) ranked WHERE _rank = 1").format(ranked)
            summary["duplicate_key"] = duplicates
            rejected += duplicates
            room = reject_limit - len(samples)
            if room > 0:
                concat = sql.SQL(" || ',' || ").join(sql.SQL("{}::text").format(sql.Identifier(snake(k))) for k in table.key)
                found = loader.execute(
                    sql.SQL("SELECT _row_number, {} FROM ({}) r WHERE _rank > 1 ORDER BY _row_number LIMIT %s").format(concat, ranked),
                    (room,)).fetchall()
                samples += [(n, "duplicate_key", ",".join(table.key), v) for n, v in found]
    cursor = loader.execute(
        sql.SQL("INSERT INTO {} (_batch_pk, _source, _origin, _row_number, customer_key, {}) "
                "SELECT %s, %s, %s, _row_number, customer_key, {} FROM ({}) loaded").format(
            _staging(table), insert_columns, insert_columns, source_rows),
        (batch_pk, source, origin))
    return {"read": read, "loaded": cursor.rowcount, "rejected": rejected,
            "summary": dict(summary), "samples": samples}


def relation_violations(loader, contract, batch_pk):
    results = []
    for relation in contract.relations:
        child = _staging(contract.tables[relation.child_table])
        parent = _staging(contract.tables[relation.parent_table])
        c, p = sql.Identifier(snake(relation.child_column)), sql.Identifier(snake(relation.parent_column))
        count = loader.execute(
            sql.SQL("SELECT count(*) FROM {} c WHERE c._batch_pk = %s AND NOT EXISTS "
                    "(SELECT 1 FROM {} p WHERE p._batch_pk = %s AND p.{} = c.{})").format(child, parent, p, c),
            (batch_pk, batch_pk)).fetchone()[0]
        results.append((relation.name, relation.severity, count))
    return results


def verify_manifest(contract, manifest_path, downloaded):
    """Compare empreintes, tailles et nombres de lignes au rapport du producteur (réutilise T05)."""
    from handoff import read_evidence
    try:
        evidence = read_evidence(manifest_path, contract.source, "silver", "data")
    except (KeyError, TypeError, AttributeError, ValueError, OSError) as exc:
        raise ImportBlocked(f"Manifeste {contract.manifest} illisible ou invalide : {exc}") from exc
    for table, (path, stored, rows) in downloaded.items():
        if stored.name not in evidence:
            raise ImportBlocked(f"{stored.name} ne figure pas dans le manifeste {contract.manifest}.")
        digest, size, expected_rows = evidence[stored.name]
        if digest is not None and digest != stored.sha256:
            raise ImportBlocked(f"SHA-256 différent du manifeste pour {stored.name}.")
        if size is not None and size != stored.size:
            raise ImportBlocked(f"Taille différente du manifeste pour {stored.name}.")
        if expected_rows is not None and rows != expected_rows:
            raise ImportBlocked(f"Nombre de lignes différent du manifeste pour {stored.name} ({rows} lus).")


def _attempt(ledger, source, batch_id, fingerprint, outcome, batch_pk=None, detail=None):
    ledger.execute(
        "INSERT INTO ingestion.attempts (source, batch_id, input_fingerprint, outcome, batch_pk, detail) "
        "VALUES (%s, %s, %s, %s, %s, %s)", (source, batch_id, fingerprint, outcome, batch_pk, detail))


def _connect(dsn, **options):
    """Connexion d'import. PostgreSQL surveille le client : si le processus est tué, sa requête et son verrou
    tombent en quelques secondes, et le lot resté ``running`` peut être relancé."""
    conn = psycopg.connect(dsn, **options)
    for name, value in (("client_connection_check_interval", "5s"), ("tcp_keepalives_idle", "30"),
                        ("tcp_keepalives_interval", "10"), ("tcp_keepalives_count", "3")):
        conn.execute("SELECT set_config(%s, %s, false)", (name, value))
    if not conn.autocommit:
        conn.commit()  # réglages de session, hors de la transaction du lot
    return conn


def run_import(store, dsn, source, batch_id, *, layer="silver", max_reject_ratio=0.0,
               check_manifest=True, reject_sample_limit=1000, work_dir=None, contracts_dir=CONTRACTS_DIR):
    """Importe le lot. Retourne un ImportResult ; lève ImportBlocked ou ImportConflict en cas de refus."""
    if not TOKEN.fullmatch(batch_id):
        raise ValueError("Identifiant de lot invalide : lettres ASCII, chiffres, points, tirets et tirets bas.")
    if not 0 <= max_reject_ratio <= 1:
        raise ValueError("max_reject_ratio doit être compris entre 0 et 1.")
    contract = load_contract(source, contracts_dir)
    with _connect(dsn, autocommit=True) as ledger:
        apply_schema(ledger)
        lock_name = f"t06:{source}:{batch_id}"
        if not ledger.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (lock_name,)).fetchone()[0]:
            message = "Un import de ce lot est déjà en cours."
            _attempt(ledger, source, batch_id, None, "conflict", detail=message)
            raise ImportConflict(message)
        try:
            return _import_locked(store, dsn, ledger, contract, source, batch_id, layer,
                                  max_reject_ratio, check_manifest, reject_sample_limit, work_dir)
        finally:
            ledger.execute("SELECT pg_advisory_unlock(hashtext(%s))", (lock_name,))


def _import_locked(store, dsn, ledger, contract, source, batch_id, layer,
                   max_reject_ratio, check_manifest, reject_sample_limit, work_dir):
    try:
        files, manifest, origin = select_batch_files(store.list_batch(layer, source, batch_id), contract)
    except BatchStoreError as exc:
        _attempt(ledger, source, batch_id, None, "blocked", detail=str(exc))
        raise ImportBlocked(str(exc)) from exc
    fingerprint = input_fingerprint(origin, files)

    existing = ledger.execute(
        "SELECT batch_pk, status, input_fingerprint FROM ingestion.batches WHERE source = %s AND batch_id = %s",
        (source, batch_id)).fetchone()
    if existing and existing[1] == "succeeded":
        if existing[2] == fingerprint:
            detail = f"Lot déjà importé (lot interne {existing[0]}) : aucune ligne rechargée."
            _attempt(ledger, source, batch_id, fingerprint, "skipped_duplicate", existing[0], detail)
            return ImportResult("skipped_duplicate", source, batch_id, existing[0], detail=detail)
        message = f"Le lot {batch_id} existe déjà avec un contenu différent ; utiliser un nouvel identifiant de lot."
        _attempt(ledger, source, batch_id, fingerprint, "conflict", existing[0], message)
        raise ImportConflict(message)
    twin = ledger.execute(
        "SELECT batch_pk, batch_id FROM ingestion.batches "
        "WHERE source = %s AND input_fingerprint = %s AND status = 'succeeded'", (source, fingerprint)).fetchone()
    if twin:
        detail = f"Mêmes fichiers que le lot {twin[1]} déjà importé : aucune ligne rechargée."
        _attempt(ledger, source, batch_id, fingerprint, "skipped_duplicate", twin[0], detail)
        return ImportResult("skipped_duplicate", source, batch_id, twin[0], detail=detail)

    batch_pk = ledger.execute(
        """INSERT INTO ingestion.batches (source, batch_id, origin, input_fingerprint, contract_version,
               processing_version, status, max_reject_ratio, files_total)
           VALUES (%s, %s, %s, %s, %s, %s, 'running', %s, %s)
           ON CONFLICT (source, batch_id) DO UPDATE SET origin = EXCLUDED.origin,
               input_fingerprint = EXCLUDED.input_fingerprint, contract_version = EXCLUDED.contract_version,
               processing_version = EXCLUDED.processing_version, status = 'running',
               max_reject_ratio = EXCLUDED.max_reject_ratio, files_total = EXCLUDED.files_total,
               rows_read = NULL, rows_loaded = NULL, rows_rejected = NULL, error = NULL,
               started_at = now(), finished_at = NULL
           RETURNING batch_pk""",
        (source, batch_id, origin, fingerprint, contract.version, PROCESSING_VERSION, max_reject_ratio, len(files)),
    ).fetchone()[0]
    for table in ("batch_files", "rejects", "batch_checks"):  # reprise d'un lot en échec : repartir propre
        ledger.execute(f"DELETE FROM ingestion.{table} WHERE batch_pk = %s", (batch_pk,))

    loader = None
    try:
        with tempfile.TemporaryDirectory(dir=work_dir) as directory:
            downloaded = _download(store, files, directory)
            for table, (path, stored, rows) in downloaded.items():
                ledger.execute(
                    "INSERT INTO ingestion.batch_files (batch_pk, table_name, file_name, object_key, sha256, "
                    "size_bytes, rows_expected, status) VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending')",
                    (batch_pk, table, stored.name, stored.key, stored.sha256, stored.size, rows))
            _check_schemas(ledger, batch_pk, contract, downloaded)
            if check_manifest and contract.manifest:
                if manifest is None:
                    raise ImportBlocked(f"Manifeste {contract.manifest} absent du lot (rôle provenance).")
                manifest_path = Path(directory) / "manifest"
                store.fetch(manifest, manifest_path)
                if sha256(manifest_path) != manifest.sha256:
                    raise ImportBlocked(f"Le manifeste {contract.manifest} ne correspond pas à son SHA-256.")
                manifest_path = manifest_path.rename(Path(directory) / manifest.name)
                verify_manifest(contract, manifest_path, downloaded)

            loader = _connect(dsn)
            totals = Counter()
            per_table = {}
            for name, table in contract.tables.items():
                path, stored, rows = downloaded[name]
                counts = load_table(loader, source, origin, batch_pk, table, path, reject_sample_limit)
                per_table[name] = counts
                for field in ("read", "loaded", "rejected"):
                    totals[field] += counts[field]
                if counts["samples"]:
                    with ledger.cursor() as cursor:
                        cursor.executemany(
                            "INSERT INTO ingestion.rejects (batch_pk, table_name, row_number, reason, column_name, value) "
                            "VALUES (%s, %s, %s, %s, %s, %s)", [(batch_pk, name, *s) for s in counts["samples"]])
            for table in contract.tables.values():
                # Sans statistiques, les contrôles et le tableau de bord d'un gros lot partent sur un plan sans fin.
                loader.execute(sql.SQL("ANALYZE {}").format(_staging(table)))
            checks = relation_violations(loader, contract, batch_pk)
            for check_name, severity, violations in checks:
                ledger.execute("INSERT INTO ingestion.batch_checks VALUES (%s, %s, %s, %s)",
                               (batch_pk, check_name, severity, violations))
            blocking = [f"{n} ({v})" for n, s, v in checks if s == "block" and v]
            if blocking:
                raise ImportBlocked("Contrôle de relation bloquant : " + ", ".join(blocking) + ".")
            if totals["read"] and totals["rejected"] / totals["read"] > max_reject_ratio:
                raise ImportBlocked(
                    f"{totals['rejected']} ligne(s) rejetée(s) sur {totals['read']} : au-dessus du seuil "
                    f"{max_reject_ratio:.2%} (voir ingestion.rejects).")
            for name, counts in per_table.items():
                loader.execute(
                    "UPDATE ingestion.batch_files SET rows_read = %s, rows_loaded = %s, rows_rejected = %s, "
                    "reject_summary = %s::jsonb, status = 'loaded' WHERE batch_pk = %s AND table_name = %s",
                    (counts["read"], counts["loaded"], counts["rejected"],
                     Jsonb(counts["summary"]), batch_pk, name))
            loader.execute(
                "UPDATE ingestion.batches SET status = 'succeeded', rows_read = %s, rows_loaded = %s, "
                "rows_rejected = %s, finished_at = now() WHERE batch_pk = %s",
                (totals["read"], totals["loaded"], totals["rejected"], batch_pk))
            loader.commit()
    except Exception as exc:
        if loader is not None:
            loader.rollback()
        blocked = isinstance(exc, (ImportBlocked, psycopg.errors.UniqueViolation))
        message = str(exc)
        if isinstance(exc, psycopg.errors.UniqueViolation):
            message = "Ces fichiers ont été importés avec succès par un autre lot pendant l'import."
        ledger.execute("UPDATE ingestion.batches SET status = 'failed', error = %s, finished_at = now() "
                       "WHERE batch_pk = %s", (message, batch_pk))
        ledger.execute("UPDATE ingestion.batch_files SET status = 'failed', error = COALESCE(error, %s) "
                       "WHERE batch_pk = %s AND status = 'pending'", (message, batch_pk))
        _attempt(ledger, source, batch_id, fingerprint, "blocked" if blocked else "failed", batch_pk, message)
        if isinstance(exc, ImportBlocked):
            raise
        if isinstance(exc, psycopg.errors.UniqueViolation):
            raise ImportBlocked(message) from exc
        raise
    finally:
        if loader is not None:
            loader.close()

    detail = f"{totals['loaded']} ligne(s) chargée(s), {totals['rejected']} rejetée(s) sur {totals['read']} lue(s)."
    _attempt(ledger, source, batch_id, fingerprint, "loaded", batch_pk, detail)
    return ImportResult("loaded", source, batch_id, batch_pk, totals["read"], totals["loaded"],
                        totals["rejected"], detail)


def _download(store, files, directory):
    downloaded = {}
    for table, stored in files.items():
        path = Path(directory) / f"{table}.parquet"
        store.fetch(stored, path)
        if sha256(path) != stored.sha256:
            raise ImportBlocked(f"Le SHA-256 de {stored.name} diffère de sa clé de stockage : fichier altéré.")
        try:
            with pq.ParquetFile(path) as parquet:
                rows = parquet.metadata.num_rows
        except (pa.ArrowInvalid, OSError) as exc:
            raise ImportBlocked(f"{stored.name} n'est pas un fichier Parquet lisible.") from exc
        downloaded[table] = (path, stored, rows)
    return downloaded


def _check_schemas(ledger, batch_pk, contract, downloaded):
    problems = []
    for table, (path, stored, rows) in downloaded.items():
        with pq.ParquetFile(path) as parquet:
            errors = check_schema(parquet.schema_arrow, contract.tables[table])
        if errors:
            ledger.execute("UPDATE ingestion.batch_files SET status = 'failed', error = %s "
                           "WHERE batch_pk = %s AND table_name = %s", ("; ".join(errors), batch_pk, table))
            problems.append(f"{stored.name} : " + "; ".join(errors))
    if problems:
        raise ImportBlocked("Schéma non conforme au contrat — " + " | ".join(problems))


def purge_batch(dsn, contract, source, batch_id):
    """Supprime les lignes d'un lot et le marque `purged` (le registre est conservé)."""
    with psycopg.connect(dsn) as conn:
        apply_schema(conn)
        row = conn.execute("SELECT batch_pk FROM ingestion.batches WHERE source = %s AND batch_id = %s",
                           (source, batch_id)).fetchone()
        if row is None:
            raise ValueError(f"Lot inconnu : {source}/{batch_id}")
        for table in contract.tables.values():
            if conn.execute("SELECT to_regclass(%s)", (f"staging.{table.target}",)).fetchone()[0]:
                conn.execute(sql.SQL("DELETE FROM {} WHERE _batch_pk = %s").format(_staging(table)), (row[0],))
        conn.execute("UPDATE ingestion.batches SET status = 'purged', finished_at = now() WHERE batch_pk = %s", (row[0],))
        return row[0]
