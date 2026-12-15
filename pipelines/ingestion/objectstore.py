"""Lecture des lots déposés par T05 : MinIO en production, dossier local pour les essais.

Les clés suivent la convention T05 : `<source>/<lot>/<origine>/<rôle>/<sha256>/<fichier>`.
Le SHA-256 est lu dans la clé : l'empreinte d'entrée d'un lot se calcule donc sans rien télécharger,
et chaque fichier téléchargé est revérifié contre cette empreinte.
"""

import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

STORAGE_DIR = Path(__file__).resolve().parents[2] / "storage"
if str(STORAGE_DIR) not in sys.path:  # réutilise key_parts, sha256 et la connexion de T05
    sys.path.insert(0, str(STORAGE_DIR))

from transfer import client_from_environment, key_parts, sha256  # noqa: E402


class BatchStoreError(ValueError):
    """Le contenu du lot dans le stockage est inutilisable (absent, ambigu, altéré)."""


@dataclass(frozen=True)
class StoredFile:
    layer: str
    key: str
    source: str
    batch: str
    origin: str
    role: str
    sha256: str
    name: str
    size: int


def _stored_file(layer, key, size):
    source, batch, origin, role, digest, name = key_parts(key)
    return StoredFile(layer, key, source, batch, origin, role, digest, name, size)


class MinioStore:
    def __init__(self, client=None):
        self.client = client or client_from_environment()

    def list_batch(self, layer, source, batch):
        prefix = f"{source}/{batch}/"
        files = []
        for item in self.client.list_objects(layer, prefix=prefix, recursive=True):
            try:
                files.append(_stored_file(layer, item.object_name, item.size))
            except ValueError:
                continue  # objet étranger à la convention T05 : ignoré, jamais importé
        return files

    def fetch(self, stored, destination):
        self.client.fget_object(stored.layer, stored.key, str(destination))


class LocalStore:
    """Même arborescence que MinIO dans un dossier : `<racine>/<couche>/<clé>`."""

    def __init__(self, root):
        self.root = Path(root)

    def list_batch(self, layer, source, batch):
        base = self.root / layer / source / batch
        files = []
        for path in sorted(base.rglob("*")) if base.exists() else ():
            if path.is_file():
                key = path.relative_to(self.root / layer).as_posix()
                try:
                    files.append(_stored_file(layer, key, path.stat().st_size))
                except ValueError:
                    continue
        return files

    def fetch(self, stored, destination):
        shutil.copyfile(self.root / stored.layer / stored.key, destination)


def select_batch_files(files, contract):
    """Sépare les Parquet à importer (rôle data) et le manifeste (rôle provenance).

    Refuse un lot ambigu : fichier attendu absent, deux versions du même fichier, origines mêlées.
    """
    wanted = {table.file: name for name, table in contract.tables.items()}
    data, manifests = {}, []
    for stored in files:
        if stored.role == "data" and stored.name in wanted:
            table = wanted[stored.name]
            if table in data:
                raise BatchStoreError(
                    f"Plusieurs versions de {stored.name} dans le lot : "
                    f"{data[table].sha256[:12]} et {stored.sha256[:12]}."
                )
            data[table] = stored
        elif stored.role == "provenance" and stored.name == contract.manifest:
            manifests.append(stored)
    missing = sorted(set(contract.tables) - set(data))
    if missing:
        raise BatchStoreError(
            "Fichier(s) Silver absent(s) du lot : " + ", ".join(contract.tables[m].file for m in missing)
        )
    origins = {stored.origin for stored in data.values()}
    if len(origins) != 1:
        raise BatchStoreError(f"Le lot mélange plusieurs origines : {', '.join(sorted(origins))}.")
    if len(manifests) > 1:
        raise BatchStoreError(f"Plusieurs versions du manifeste {contract.manifest} dans le lot.")
    return data, (manifests[0] if manifests else None), origins.pop()
