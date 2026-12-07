"""Contrôles de remise à partir des rapports produits par T02, T03 et T04."""

import csv
import json
import re
from urllib.parse import urlsplit


SHA256 = re.compile(r"[0-9a-f]{64}")


def fingerprint(digest, size):
    size = int(size)
    if not isinstance(digest, str) or not SHA256.fullmatch(digest) or size < 0:
        raise ValueError("Le rapport contient une empreinte ou une taille invalide.")
    return digest, size, None


def read_evidence(path, source, layer, role):
    """Retourne les contrôles disponibles, indexés par nom de fichier."""
    with path.open(encoding="utf-8-sig", newline="") as stream:
        if source == "kkbox":
            rows = csv.DictReader(stream)
            if (layer, role) == ("bronze", "original"):
                return index_rows(rows, "fichier", "taille_octets")
            if (layer, role) == ("silver", "data"):
                return index_rows(rows, "table", rows_key="lignes_exportees")

        if source in ("amex", "bank") and (layer, role) in (
            ("bronze", "original"), ("silver", "data")
        ):
            report = json.load(stream)
            if report["source"] != source:
                raise ValueError(f"La source du rapport ne correspond pas à {source}.")
            if source == "amex":
                key = "entrees" if layer == "bronze" else "sorties"
                return index_rows(report[key], "fichier", "taille_octets")
            if layer == "silver":
                return {
                    name: fingerprint(item["sha256"], item["bytes"])
                    for name, item in report["exports"].items()
                }
            name = urlsplit(report["source_url"]).path.rsplit("/", 1)[-1]
            return {name: fingerprint(report["source_sha256"], report["source_bytes"])}
    raise ValueError(f"Aucun format de rapport reconnu pour {source}/{layer}/{role}.")


def index_rows(rows, name_key, size_key=None, rows_key=None):
    entries = {}
    for row in rows:
        name = row[name_key]
        if rows_key:
            name += "_clean.parquet"
            count = int(row[rows_key])
            if count < 0:
                raise ValueError("Le rapport contient un nombre de lignes négatif.")
            evidence = (None, None, count)
        else:
            evidence = fingerprint(row["sha256"], row[size_key])
        if name in entries:
            raise ValueError(f"Fichier présent plusieurs fois dans le rapport : {name}")
        entries[name] = evidence
    return entries