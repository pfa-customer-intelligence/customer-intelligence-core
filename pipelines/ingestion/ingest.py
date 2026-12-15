"""Import reproductible des lots Silver vers PostgreSQL (T06).

Depuis la racine du dépôt :
    python pipelines/ingestion/ingest.py import amex amex-r1
    python pipelines/ingestion/ingest.py status
    python pipelines/ingestion/ingest.py errors amex amex-r1
"""

import argparse
import sys
from pathlib import Path

import psycopg

from contract import CONTRACTS_DIR, SOURCES, load_contract
from importer import (ImportBlocked, ImportConflict, apply_schema, dsn_from_environment,
                      purge_batch, run_import)
from objectstore import LocalStore, MinioStore


def print_table(rows, headers):
    widths = [max(len(str(x)) for x in col) for col in zip(headers, *rows)] if rows else [len(h) for h in headers]
    for row in (headers, *rows):
        print("  ".join(str(value).ljust(width) for value, width in zip(row, widths)).rstrip())


def command_import(args):
    store = LocalStore(args.local_store) if args.local_store else MinioStore()
    result = run_import(
        store, dsn_from_environment(), args.source, args.batch, layer=args.layer,
        max_reject_ratio=args.max_reject_ratio, check_manifest=not args.no_manifest,
        reject_sample_limit=args.reject_sample_limit, work_dir=args.work_dir)
    label = "Importé" if result.status == "loaded" else "Ignoré (déjà importé)"
    print(f"{label} : {args.source}/{args.batch} — {result.detail}")


def command_status(args):
    with psycopg.connect(dsn_from_environment(), autocommit=True) as conn:
        apply_schema(conn)
        query = ("SELECT source, batch_id, origin, status, rows_read, rows_loaded, rows_rejected, "
                 "to_char(finished_at, 'YYYY-MM-DD HH24:MI') FROM ingestion.batches ")
        params = ()
        if args.source:
            query, params = query + "WHERE source = %s ", (args.source,)
        rows = conn.execute(query + "ORDER BY started_at", params).fetchall()
    print_table([["" if v is None else v for v in r] for r in rows],
                ["source", "lot", "origine", "statut", "lues", "chargées", "rejetées", "fin"])


def command_errors(args):
    with psycopg.connect(dsn_from_environment(), autocommit=True) as conn:
        apply_schema(conn)
        rows = conn.execute(
            "SELECT kind, COALESCE(table_name, ''), COALESCE(detail, '') FROM ingestion.v_errors "
            "WHERE source = %s AND batch_id = %s ORDER BY at", (args.source, args.batch)).fetchall()
        rejects = conn.execute(
            "SELECT r.table_name, r.reason, count(*), min(r.row_number) FROM ingestion.rejects r "
            "JOIN ingestion.batches b USING (batch_pk) WHERE b.source = %s AND b.batch_id = %s "
            "GROUP BY 1, 2 ORDER BY 1, 2", (args.source, args.batch)).fetchall()
    print("Erreurs et refus :")
    print_table(rows, ["type", "table", "détail"])
    print("\nRejets enregistrés (échantillon borné) :")
    print_table(rejects, ["table", "raison", "lignes", "première ligne"])


def command_purge(args):
    contract = load_contract(args.source, CONTRACTS_DIR)
    batch_pk = purge_batch(dsn_from_environment(), contract, args.source, args.batch)
    print(f"Lot {args.source}/{args.batch} purgé (lot interne {batch_pk}).")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    imp = commands.add_parser("import", help="Importer un lot Silver")
    imp.add_argument("source", choices=SOURCES)
    imp.add_argument("batch", help="Identifiant de lot utilisé au dépôt (T05)")
    imp.add_argument("--layer", default="silver", choices=("silver",))
    imp.add_argument("--max-reject-ratio", type=float, default=0.0,
                     help="Part maximale de lignes rejetées tolérée (défaut 0 : tout rejet bloque le lot)")
    imp.add_argument("--no-manifest", action="store_true", help="Ne pas vérifier le manifeste du producteur")
    imp.add_argument("--reject-sample-limit", type=int, default=1000, help="Rejets détaillés conservés par fichier")
    imp.add_argument("--work-dir", type=Path, help="Dossier temporaire pour les téléchargements")
    imp.add_argument("--local-store", type=Path, help="Lire un dossier <couche>/<clé> au lieu de MinIO (essais)")
    status = commands.add_parser("status", help="Lister les lots")
    status.add_argument("source", nargs="?", choices=SOURCES)
    errors = commands.add_parser("errors", help="Consulter les erreurs et rejets d'un lot")
    errors.add_argument("source", choices=SOURCES)
    errors.add_argument("batch")
    purge = commands.add_parser("purge", help="Supprimer les lignes d'un lot (le registre est conservé)")
    purge.add_argument("source", choices=SOURCES)
    purge.add_argument("batch")
    args = parser.parse_args()
    handlers = {"import": command_import, "status": command_status, "errors": command_errors, "purge": command_purge}
    try:
        handlers[args.command](args)
    except (ImportBlocked, ImportConflict) as exc:
        print(f"Import refusé : {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, psycopg.Error) as exc:
        print(f"Erreur d'import : {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
