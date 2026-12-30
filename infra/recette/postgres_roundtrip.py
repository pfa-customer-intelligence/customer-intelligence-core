"""Sauvegarde et restaure PostgreSQL dans une nouvelle base du serveur de recette."""

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path
import re
import subprocess
import tempfile
from time import perf_counter
from uuid import uuid4


def fingerprint(database: str, sql: Path) -> bytes:
    return subprocess.check_output([
        "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "--dbname", database, "--file", str(sql),
    ])


def roundtrip(source: str, check: Path) -> dict:
    # PGHOST/PGPORT/PGUSER et éventuellement PGPASSFILE sélectionnent le serveur.
    # Le nom de base seul empêche une chaîne de connexion de changer de serveur.
    if not re.fullmatch("[a-z][a-z0-9_]{0,62}", source):
        raise ValueError("indiquer un nom de base simple, sans URL ni options")
    check = check.resolve(strict=True)
    directory = Path(tempfile.mkdtemp(prefix="t28-pg-"))
    archive = directory / "database.dump"
    target = f"t28_restore_{uuid4().hex[:12]}"
    before = fingerprint(source, check)

    start = perf_counter()
    subprocess.run(["pg_dump", "--format=custom", "--file", str(archive), "--dbname", source], check=True)
    dump_seconds = perf_counter() - start
    with archive.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()

    start = perf_counter()
    subprocess.run(["createdb", "--template=template0", target], check=True)
    subprocess.run([
        "pg_restore", "--exit-on-error", "--single-transaction", "--dbname", target, str(archive),
    ], check=True)
    restore_seconds = perf_counter() - start
    after = fingerprint(target, check)
    if before != after:
        raise RuntimeError(f"agrégats différents après restauration dans {target}")

    return {
        "restored_database": target,
        "archive": str(archive),
        "archive_bytes": archive.stat().st_size,
        "archive_sha256": digest,
        "verification_sha256": sha256(after).hexdigest(),
        "backup_seconds": round(dump_seconds, 3),
        "restore_seconds": round(restore_seconds, 3),
        "matched": True,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="nom de la base sur le serveur de recette")
    parser.add_argument("--check", default=Path(__file__).with_name("restore_check.sql"), type=Path)
    args = parser.parse_args()
    print(json.dumps(roundtrip(args.source, args.check), indent=2))


if __name__ == "__main__":
    main()
