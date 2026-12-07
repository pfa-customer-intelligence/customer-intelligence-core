"""Dépose ou relit les fichiers versionnés des couches Bronze et Silver."""

import argparse
import hashlib
import os
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from dotenv import load_dotenv
from minio import Minio
from minio.error import S3Error
from pyarrow.parquet import read_metadata
from urllib3.exceptions import HTTPError

from handoff import SHA256, read_evidence


LAYERS = ("bronze", "silver")
SOURCES = ("telco", "kkbox", "amex", "bank")
ORIGINS = ("observed", "synthetic", "replayed")
ROLES = ("original", "data", "provenance")
TOKEN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class CheckedUpload:
    """Vérifie les octets lus avant que MinIO puisse finaliser l'objet."""

    def __init__(self, stream, size, expected_digest):
        self.stream = stream
        self.remaining = size
        self.expected_digest = expected_digest
        self.digest = hashlib.sha256()

    def read(self, size):
        chunk = self.stream.read(size)
        self.digest.update(chunk)
        self.remaining -= len(chunk)
        if self.remaining == 0 and self.digest.hexdigest() != self.expected_digest:
            raise ValueError("Le fichier a chang? entre le calcul du SHA-256 et son transfert.")
        return chunk


def key_parts(key):
    parts = key.split("/")
    if len(parts) != 6:
        raise ValueError("Clé attendue : source/lot/origine/rôle/sha256/fichier.")
    source, batch, origin, role, digest, name = parts
    if (
        source not in SOURCES or origin not in ORIGINS or role not in ROLES
        or not TOKEN.fullmatch(batch) or not TOKEN.fullmatch(name)
        or not SHA256.fullmatch(digest)
    ):
        raise ValueError("Clé de stockage invalide.")
    return parts


def client_from_environment():
    load_dotenv(Path(__file__).resolve().parents[1] / ".env", encoding="utf-8-sig")
    endpoint = urlsplit(os.getenv("MINIO_ENDPOINT", "http://127.0.0.1:9000"))
    access_key = os.getenv("MINIO_ACCESS_KEY")
    secret_key = os.getenv("MINIO_SECRET_KEY")
    if (
        endpoint.scheme not in ("http", "https") or not endpoint.hostname
        or endpoint.path not in ("", "/") or endpoint.query or endpoint.fragment
        or endpoint.username or endpoint.password
    ):
        raise ValueError("MINIO_ENDPOINT doit être une URL HTTP(S) sans chemin ni identifiants.")
    if not access_key or not secret_key:
        raise ValueError("Renseigner MINIO_ACCESS_KEY et MINIO_SECRET_KEY dans .env.")
    return Minio(endpoint.netloc, access_key, secret_key, secure=endpoint.scheme == "https")


def put_files(client, args):
    if args.role == "original" and args.layer != "bronze":
        raise ValueError("Les fichiers d'origine se déposent en Bronze.")
    evidence = None
    if args.manifest:
        try:
            evidence = read_evidence(args.manifest, args.source, args.layer, args.role)
        except (KeyError, TypeError, AttributeError) as exc:
            raise ValueError(f"Structure de rapport invalide : {args.manifest}") from exc

    files = {}
    for path in args.files:
        rows = None
        if args.role == "data":
            if path.suffix.lower() != ".parquet":
                raise ValueError(f"Un fichier Parquet est attendu : {path}")
            rows = read_metadata(path).num_rows
        size = path.stat().st_size
        digest = sha256(path)
        if evidence is not None:
            if path.name not in evidence:
                raise ValueError(f"{path.name} ne figure pas dans {args.manifest.name}.")
            expected_digest, expected_size, expected_rows = evidence[path.name]
            if expected_digest is not None and digest != expected_digest:
                raise ValueError(f"SHA-256 différent du rapport pour {path.name}.")
            if expected_size is not None and size != expected_size:
                raise ValueError(f"Taille différente du rapport pour {path.name}.")
            if expected_rows is not None and rows != expected_rows:
                raise ValueError(f"Nombre de lignes différent du rapport pour {path.name}.")
        key = f"{args.source}/{args.batch}/{args.origin}/{args.role}/{digest}/{path.name}"
        key_parts(key)
        files[key] = (path, digest, size)

    for key, (path, digest, size) in files.items():
        metadata = {
            "sha256": digest,
            "source": args.source,
            "batch": args.batch,
            "origin": args.origin,
            "role": args.role,
        }
        try:
            remote = client.stat_object(args.layer, key)
        except S3Error as exc:
            if exc.code not in ("NoSuchKey", "NoSuchObject"):
                raise
            with path.open("rb") as stream:
                if os.fstat(stream.fileno()).st_size != size:
                    raise ValueError(f"La taille du fichier a chang? avant le transfert : {path}")
                client.put_object(
                    args.layer,
                    key,
                    CheckedUpload(stream, size, digest),
                    size,
                    metadata=metadata,
                    num_parallel_uploads=1,
                )
        else:
            if remote.size != size or any(
                remote.metadata.get(f"x-amz-meta-{name}") != value
                for name, value in metadata.items()
            ):
                raise ValueError(f"Objet existant incohérent : {key}")
        print(f"s3://{args.layer}/{key}")


def get_file(client, args):
    digest = key_parts(args.key)[4]
    args.destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.destination.parent) as directory:
        temporary = Path(directory) / "download"
        client.fget_object(args.layer, args.key, str(temporary))
        if sha256(temporary) != digest:
            raise ValueError(f"Le SHA-256 de l'objet relu diffère de sa clé : {args.key}")
        temporary.replace(args.destination)
    print(f"{args.destination} (SHA-256 : {digest})")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    put = commands.add_parser("put", help="Déposer un ou plusieurs fichiers")
    put.add_argument("layer", choices=LAYERS)
    put.add_argument("source", choices=SOURCES)
    put.add_argument("batch")
    put.add_argument("origin", choices=ORIGINS)
    put.add_argument("role", choices=ROLES)
    put.add_argument("files", nargs="+", type=Path)
    put.add_argument("--manifest", type=Path, help="Vérifier les fichiers selon le rapport de remise")
    get = commands.add_parser("get", help="Relire et vérifier un fichier par sa clé")
    get.add_argument("layer", choices=LAYERS)
    get.add_argument("key")
    get.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        client = client_from_environment()
        if args.command == "put":
            put_files(client, args)
        else:
            get_file(client, args)
    except (OSError, ValueError, S3Error, HTTPError) as exc:
        print(f"Erreur de transfert : {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
