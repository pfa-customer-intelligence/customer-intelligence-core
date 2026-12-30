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

# pg_dump sans --create ne reprend ni les droits, ni le propriétaire, ni les réglages de la base elle-même.
# Lue sur la base source, cette requête produit les ordres à exécuter pour la base :"target".
DATABASE_PROPERTIES = r"""
SELECT format('ALTER DATABASE %I OWNER TO %I;', :'target', pg_get_userbyid(datdba)),
       format('ALTER DATABASE %I CONNECTION LIMIT %s;', :'target', datconnlimit),
       format('REVOKE ALL ON DATABASE %I FROM PUBLIC, %I;', :'target', pg_get_userbyid(datdba))
FROM pg_database WHERE datname = current_database();

-- Droits dans leur ordre d'attribution ; un droit transmis par un autre rôle est rejoué par ce rôle.
SELECT CASE WHEN a.grantor <> d.datdba
            THEN format('SET SESSION AUTHORIZATION %I;', pg_get_userbyid(a.grantor)) END,
       format('GRANT %s ON DATABASE %I TO %s%s;', a.privilege_type, :'target',
              CASE a.grantee WHEN 0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(a.grantee)) END,
              CASE WHEN a.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END),
       CASE WHEN a.grantor <> d.datdba THEN 'RESET SESSION AUTHORIZATION;' END
FROM pg_database d,
     aclexplode(coalesce(d.datacl, acldefault('d', d.datdba))) WITH ORDINALITY
         AS a(grantor, grantee, privilege_type, is_grantable, rang)
WHERE d.datname = current_database() ORDER BY a.rang;

-- Réglages : une liste (search_path...) citée comme un seul texte changerait de sens, elle passe par FROM CURRENT.
SELECT CASE WHEN liste THEN format('SELECT set_config(%L, %L, false) \g /dev/null', nom, valeur) || E'\n' END,
       format('ALTER %s SET %s %s;', cible, parametre,
              CASE WHEN liste THEN 'FROM CURRENT' ELSE format('TO %L', valeur) END)
FROM pg_db_role_setting s
JOIN pg_database d ON d.oid = s.setdatabase AND d.datname = current_database(),
     unnest(s.setconfig) AS c,
     LATERAL (SELECT split_part(c, '=', 1) AS nom, substr(c, strpos(c, '=') + 1) AS valeur) AS v,
     LATERAL (SELECT nom IN ('search_path', 'temp_tablespaces', 'local_preload_libraries',
                             'session_preload_libraries') AS liste,
                     (SELECT string_agg(quote_ident(p), '.') FROM unnest(string_to_array(nom, '.')) p) AS parametre,
                     CASE s.setrole WHEN 0 THEN format('DATABASE %I', :'target')
                          ELSE format('ROLE %I IN DATABASE %I', pg_get_userbyid(s.setrole), :'target') END AS cible) AS x;
"""


def psql(database: str, *options: str, sql: str | None = None) -> bytes:
    return subprocess.run(
        ["psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "--dbname", database, *options],
        input=None if sql is None else sql.encode(), stdout=subprocess.PIPE, check=True,
    ).stdout


def fingerprint(database: str, sql: Path) -> bytes:
    return psql(database, "--file", str(sql))


def differences(before: bytes, after: bytes) -> list[str]:
    """Nom des objets ajoutés, perdus ou modifiés, sans leurs valeurs."""
    def index(output: bytes) -> dict:
        return {(kind, name): value for kind, name, value in map(json.loads, output.decode().strip().split("\n"))}

    left, right = index(before), index(after)
    return [f"{kind} : {name}" for kind, name in sorted(left.keys() | right.keys())
            if (kind, name) not in left or (kind, name) not in right
            or left[kind, name] != right[kind, name]]


def create_like(source: str, target: str) -> None:
    encoding, collate, ctype = json.loads(psql(source, sql=(
        "SELECT jsonb_build_array(pg_encoding_to_char(encoding), datcollate, datctype) "
        "FROM pg_database WHERE datname = current_database();")))
    subprocess.run(["createdb", "--template=template0", f"--encoding={encoding}",
                    f"--lc-collate={collate}", f"--lc-ctype={ctype}", target], check=True)


def restore_database_properties(source: str, target: str) -> None:
    statements = psql(source, "--field-separator= ", "-v", f"target={target}", sql=DATABASE_PROPERTIES)
    psql(target, sql=statements.decode())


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
    create_like(source, target)
    subprocess.run([
        "pg_restore", "--exit-on-error", "--single-transaction", "--dbname", target, str(archive),
    ], check=True)
    restore_database_properties(source, target)
    restore_seconds = perf_counter() - start
    after = fingerprint(target, check)
    if before != after:
        raise RuntimeError(f"écarts après restauration dans {target} :\n" + "\n".join(differences(before, after)))

    return {
        "restored_database": target,
        "archive": str(archive),
        "archive_bytes": archive.stat().st_size,
        "archive_sha256": digest,
        "verification_sha256": sha256(after).hexdigest(),
        "verified_objects": after.count(b"\n"),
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
