"""Convertit telco_clean.csv avec les types exportés par T01."""

import argparse
import csv
from pathlib import Path
from tempfile import TemporaryDirectory

import pyarrow as pa
from pyarrow import csv as arrow_csv
from pyarrow import parquet


TYPES = {"str": pa.string(), "int64": pa.int64(), "float64": pa.float64()}


def convert(source, dictionary, destination):
    if source.name != "telco_clean.csv" or destination.suffix.lower() != ".parquet":
        raise ValueError("Fournir telco_clean.csv et une destination .parquet.")
    with dictionary.open(encoding="utf-8-sig", newline="") as stream:
        fields = {row["colonne"]: TYPES[row["type"]] for row in csv.DictReader(stream)}
    if fields.get("Customer ID") != pa.string() or fields.get("Zip Code") != pa.string():
        raise ValueError("Le dictionnaire T01 doit typer Customer ID et Zip Code en texte.")
    with source.open(encoding="utf-8-sig", newline="") as stream:
        if next(csv.reader(stream), []) != list(fields):
            raise ValueError("Les colonnes de l'export diffèrent du dictionnaire T01.")
    data = arrow_csv.read_csv(
        source,
        convert_options=arrow_csv.ConvertOptions(
            column_types=fields,
            null_values=[""],
            strings_can_be_null=True,
            quoted_strings_can_be_null=False,
        ),
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as directory:
        temporary = Path(directory) / "telco.parquet"
        parquet.write_table(data, temporary)
        temporary.replace(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("dictionary", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        convert(args.source, args.dictionary, args.destination)
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, f"Erreur de conversion Telco : {exc}\n")
