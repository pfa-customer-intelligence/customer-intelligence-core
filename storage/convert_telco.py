"""Convertit telco_clean.csv avec les types exportés par T01."""

import argparse
import csv
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa
from pyarrow import csv as arrow_csv
from pyarrow import parquet


# Chaînes de type écrites par T01 avec pandas 3 (pandas 2 écrirait « object »).
TYPES = {"str": pa.string(), "int64": pa.int64(), "float64": pa.float64()}


def convert(source, dictionary, destination, expected_rows=None):
    """Écrit le Parquet et retourne (nombre de lignes, SHA-256 du CSV lu)."""
    if source.name != "telco_clean.csv" or destination.suffix.lower() != ".parquet":
        raise ValueError("Fournir telco_clean.csv et une destination .parquet.")
    with dictionary.open(encoding="utf-8-sig", newline="") as stream:
        fields = {}
        for row in csv.DictReader(stream):
            if row["type"] not in TYPES:
                raise ValueError(f"Type T01 non pris en charge pour {row['colonne']} : {row['type']}")
            fields[row["colonne"]] = TYPES[row["type"]]
    if fields.get("Customer ID") != pa.string() or fields.get("Zip Code") != pa.string():
        raise ValueError("Le dictionnaire T01 doit typer Customer ID et Zip Code en texte.")
    with source.open(encoding="utf-8-sig", newline="") as stream:
        if next(csv.reader(stream), []) != list(fields):
            raise ValueError("Les colonnes de l'export diffèrent du dictionnaire T01.")
    with source.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    data = arrow_csv.read_csv(
        source,
        convert_options=arrow_csv.ConvertOptions(
            column_types=fields,
            null_values=[""],
            strings_can_be_null=True,
            quoted_strings_can_be_null=False,
        ),
    )
    if expected_rows is not None and data.num_rows != expected_rows:
        raise ValueError(f"{data.num_rows} lignes lues, {expected_rows} attendues selon T01.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as directory:
        temporary = Path(directory) / "telco.parquet"
        parquet.write_table(data, temporary)
        temporary.replace(destination)
    return data.num_rows, digest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("dictionary", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--lignes-attendues", type=int,
                        help="Nombre de lignes annoncé par le rapport T01 (7043 pour l'export complet)")
    args = parser.parse_args()
    try:
        rows, digest = convert(args.source, args.dictionary, args.destination, args.lignes_attendues)
        print(f"{args.destination} : {rows} lignes, SHA-256 du CSV source {digest}")
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"Erreur de conversion Telco : {exc}\n")
