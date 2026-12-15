"""Contrats de dépôt (DAT-03) : lecture des fichiers YAML, contrôle de schéma et règles de lignes.

Le schéma est bloquant : une colonne obligatoire absente ou un type invalide empêchent tout
chargement du lot. Les règles de lignes (valeurs nulles interdites, valeurs autorisées, bornes,
périmètre source) produisent des rejets comptés et consultables.
"""

import re
from dataclasses import dataclass
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import yaml


CONTRACTS_DIR = Path(__file__).resolve().parent / "contracts"
SOURCES = ("telco", "kkbox", "amex", "bank")
LOGICAL_TYPES = ("string", "integer", "number", "boolean", "datetime")
PYARROW_CHECKS = {
    "string": lambda t: pa.types.is_string(t) or pa.types.is_large_string(t),
    "integer": pa.types.is_integer,
    "number": lambda t: pa.types.is_integer(t) or pa.types.is_floating(t),
    "boolean": pa.types.is_boolean,
    "datetime": lambda t: pa.types.is_timestamp(t) or pa.types.is_date(t),
}


def snake(name):
    """Nom de colonne PostgreSQL : minuscules, séparateurs en `_` (« Customer ID » -> customer_id)."""
    return re.sub(r"[^0-9a-z]+", "_", name.lower()).strip("_")


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    nullable: bool = True
    allowed: tuple = ()
    min: float | None = None
    max: float | None = None


@dataclass(frozen=True)
class Table:
    name: str
    file: str
    target: str
    customer_id_column: str
    columns: dict
    key: tuple = ()
    source_column: str | None = None
    customer_id_prefixed: bool = False
    extra_columns: str = "forbid"
    customer_key_column: str | None = None


@dataclass(frozen=True)
class Relation:
    name: str
    child_table: str
    child_column: str
    parent_table: str
    parent_column: str
    severity: str


@dataclass(frozen=True)
class Contract:
    source: str
    version: str
    tables: dict
    relations: tuple = ()
    manifest: str | None = None


def load_contract(source, directory=CONTRACTS_DIR):
    if source not in SOURCES:
        raise ValueError(f"Source inconnue : {source}")
    raw = yaml.safe_load((Path(directory) / f"{source}.yaml").read_text(encoding="utf-8"))
    if raw["source"] != source:
        raise ValueError(f"Le contrat {source}.yaml déclare la source {raw['source']}.")
    tables = {}
    for name, spec in raw["tables"].items():
        columns = {}
        for column_name, column in spec["columns"].items():
            if column["type"] not in LOGICAL_TYPES:
                raise ValueError(f"{source}.{name}.{column_name} : type inconnu {column['type']}")
            columns[column_name] = Column(
                name=column_name, type=column["type"],
                nullable=column.get("nullable", True),
                allowed=tuple(column.get("allowed", ())),
                min=column.get("min"), max=column.get("max"),
            )
        names = [snake(c) for c in columns]
        if len(set(names)) != len(names):
            raise ValueError(f"{source}.{name} : deux colonnes donnent le même nom PostgreSQL.")
        for needed in (*spec.get("key", ()), spec["customer_id_column"]):
            if needed not in columns:
                raise ValueError(f"{source}.{name} : {needed} doit être une colonne déclarée.")
            if columns[needed].nullable:
                raise ValueError(f"{source}.{name} : {needed} (clé) doit être déclarée nullable: false.")
        key_column = spec.get("customer_key_column")
        if key_column is not None and (key_column not in columns or columns[key_column].type != "string"
                                       or columns[key_column].nullable):
            raise ValueError(f"{source}.{name} : {key_column} (clé client fournie) doit être une colonne "
                             "déclarée de type string, nullable: false.")
        tables[name] = Table(
            name=name, file=spec["file"], target=spec["target"],
            customer_id_column=spec["customer_id_column"], columns=columns,
            key=tuple(spec.get("key", ())), source_column=spec.get("source_column"),
            customer_id_prefixed=spec.get("customer_id_prefixed", False),
            extra_columns=spec.get("extra_columns", "forbid"),
            customer_key_column=key_column,
        )
    relations = []
    for item in raw.get("relations", ()):
        child_table, child_column = item["child"].split(".", 1)
        parent_table, parent_column = item["parent"].split(".", 1)
        if item["severity"] not in ("block", "warn"):
            raise ValueError(f"Gravité inconnue dans la relation {item['name']}.")
        relations.append(Relation(item["name"], child_table, child_column,
                                  parent_table, parent_column, item["severity"]))
    return Contract(source, raw["contract_version"], tables, tuple(relations), raw.get("manifest"))


def check_schema(schema, table):
    """Erreurs bloquantes du schéma Parquet par rapport au contrat (liste vide si conforme)."""
    errors = []
    present = {field.name: field.type for field in schema}
    for name, column in table.columns.items():
        if name not in present:
            errors.append(f"colonne obligatoire absente : {name}")
        elif not PYARROW_CHECKS[column.type](present[name]):
            errors.append(f"type invalide pour {name} : {present[name]} (attendu : {column.type})")
    extras = [name for name in present if name not in table.columns]
    if extras and table.extra_columns == "forbid":
        errors.append(f"colonnes non prévues par le contrat : {', '.join(extras)}")
    names = [snake(name) for name in present]
    if len(set(names)) != len(names):
        errors.append("deux colonnes du fichier donnent le même nom PostgreSQL")
    return errors


def customer_key(table, column, source):
    """Clé client `<source>:<identifiant>` (DAT-01), calculée sur un tableau Arrow."""
    if table.customer_id_prefixed:
        return column
    return pc.binary_join_element_wise(pa.scalar(f"{source}:"), column, pa.scalar(""))


def _scalar(value, arrow_type):
    return pa.scalar(value).cast(arrow_type) if not pa.types.is_floating(arrow_type) \
        else pa.scalar(float(value), arrow_type)


def row_violations(batch, table, source):
    """Retourne {raison: masque booléen des lignes fautives, colonne}. Un masque absent = aucune faute."""
    found = {}

    def add(reason, column, mask):
        mask = pc.fill_null(mask, False)
        if pc.any(mask).as_py():
            found[reason] = (column, mask)

    for name, column in table.columns.items():
        values = batch.column(name)
        if not column.nullable:
            add(f"null_in_required_column:{name}", name, pc.is_null(values))
        if column.allowed:
            allowed = pa.array(column.allowed).cast(values.type) \
                if not pa.types.is_string(values.type) else pa.array(column.allowed, values.type)
            add(f"value_not_allowed:{name}", name, pc.invert(pc.is_in(values, value_set=allowed)))
        if column.min is not None and column.type in ("integer", "number"):
            add(f"below_minimum:{name}", name, pc.less(values, _scalar(column.min, values.type)))
        if column.max is not None and column.type in ("integer", "number"):
            add(f"above_maximum:{name}", name, pc.greater(values, _scalar(column.max, values.type)))
    if table.source_column:
        values = batch.column(table.source_column)
        add(f"source_mismatch:{table.source_column}", table.source_column,
            pc.not_equal(values, pa.scalar(source, values.type)))
    if table.customer_id_prefixed:
        values = batch.column(table.customer_id_column)
        add(f"customer_key_not_prefixed:{table.customer_id_column}", table.customer_id_column,
            pc.invert(pc.starts_with(values, f"{source}:")))
    if table.customer_key_column:
        values = batch.column(table.customer_key_column)
        expected = customer_key(table, batch.column(table.customer_id_column), source)
        add("customer_key_mismatch", table.customer_key_column, pc.not_equal(values, expected))
    return found
