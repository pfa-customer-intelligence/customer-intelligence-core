"""Enveloppe des événements (contrat events-0.1), tables rejouables et validation.

Voir docs/contracts/events-envelope.md. Ce module ne dépend ni de Kafka ni de PostgreSQL.
"""

import hashlib
import json
import math
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal

SCHEMA_VERSION = "events-0.1"
SUPPORTED_VERSIONS = (SCHEMA_VERSION,)
SOURCES = ("telco", "kkbox", "amex", "bank")
ORIGINS = ("replayed", "synthetic")
TOPIC_PREFIX = "customer-events"
NAMESPACE = uuid.uuid5(uuid.NAMESPACE_DNS, "customer-intelligence-core.events")
REQUIRED = ("event_id", "source", "customer_id", "event_type", "event_time", "ingested_at",
            "schema_version", "origin", "is_simulated", "payload")
OPTIONAL = ("batch_id",)
TIME_FORMAT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
TOKEN = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}")


def topic_for(source):
    """Un sujet par source : les périmètres restent séparés (DAT-01)."""
    return f"{TOPIC_PREFIX}.{source}"


@dataclass(frozen=True)
class EventSpec:
    """Comment une table Silver devient un flux d'événements."""

    source: str
    table: str
    file_name: str
    event_type: str
    time_column: str
    customer_column: str
    customer_prefix: str      # préfixe ajouté à l'identifiant pour obtenir la clé client DAT-01
    key: tuple                # colonnes qui identifient une ligne ; vide = identité par contenu
    exclude: tuple            # colonnes qui ne vont pas dans le contenu utile
    simulated_column: str = None


# Aucun événement Telco : l'export n'a ni historique ni date par ligne (cahier des charges §4).
EVENT_SPECS = {
    ("kkbox", "transactions"): EventSpec(
        "kkbox", "transactions", "transactions_clean.parquet", "payment", "transaction_date", "msno", "kkbox:",
        (), ("source_system", "is_simulated", "msno", "transaction_date"), "is_simulated"),
    ("kkbox", "user_logs"): EventSpec(
        "kkbox", "user_logs", "user_logs_clean.parquet", "activity", "date", "msno", "kkbox:",
        ("msno", "date"), ("source_system", "is_simulated", "msno", "date"), "is_simulated"),
    ("amex", "statements"): EventSpec(
        "amex", "statements", "statements.parquet", "statement", "S_2", "customer_ID", "amex:",
        ("customer_ID", "S_2"), ("source", "is_synthetic", "customer_ID", "S_2"), "is_synthetic"),
    ("bank", "transactions"): EventSpec(
        "bank", "transactions", "bank_transactions.parquet", "bank_transaction", "transaction_date", "customer_id",
        "", ("transaction_id",), ("source", "data_origin", "is_simulated", "customer_id", "transaction_date",
                                  "transaction_id"), "is_simulated"),
}


# ---------------------------------------------------------------- identité et sérialisation

def jsonable(value):
    """Valeur Python vers valeur JSON ; NaN et infinis deviennent null."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.replace(tzinfo=None).isoformat() + "Z" if value.tzinfo is None else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raise TypeError(f"Valeur non sérialisable : {type(value).__name__}")


def dumps(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False, sort_keys=True)


def event_time_text(value):
    """Date ou horodatage de la source vers un instant UTC `YYYY-MM-DDTHH:MM:SSZ`.

    Les sources n'ont pas de fuseau : un horodatage sans fuseau est lu comme UTC (hypothèse du contrat).
    """
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc)
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, date):
        return f"{value.isoformat()}T00:00:00Z"
    raise TypeError(f"Date d'événement attendue, reçu {type(value).__name__}")


def stable_event_id(source, event_type, identity):
    """Identifiant déterministe : la même ligne donne le même `event_id` à chaque rejeu."""
    return str(uuid.uuid5(NAMESPACE, f"{source}|{event_type}|{identity}"))


def row_signature(row):
    """Empreinte du contenu complet d'une ligne (sert à distinguer les lignes d'une table sans clé)."""
    return hashlib.sha256(dumps({k: jsonable(v) for k, v in row.items()}).encode()).hexdigest()


def row_identity(spec, row, occurrence=0):
    if spec.key:
        return "|".join("" if row[c] is None else str(jsonable(row[c])) for c in spec.key)
    return f"{row_signature(row)}:{occurrence}"


def build_event(spec, row, occurrence, ingested_at, batch_id=None, payload_columns=None):
    """Enveloppe d'un événement à partir d'une ligne Silver (dict colonne -> valeur)."""
    cols = payload_columns if payload_columns is not None else [c for c in row if c not in spec.exclude]
    return {
        "event_id": stable_event_id(spec.source, spec.event_type, row_identity(spec, row, occurrence)),
        "source": spec.source,
        "customer_id": f"{spec.customer_prefix}{row[spec.customer_column]}",
        "event_type": spec.event_type,
        "event_time": event_time_text(row[spec.time_column]),
        "ingested_at": ingested_at,
        "schema_version": SCHEMA_VERSION,
        "origin": "replayed",
        "is_simulated": bool(row.get(spec.simulated_column)) if spec.simulated_column else False,
        "batch_id": batch_id,
        "payload": {c: jsonable(row[c]) for c in cols},
    }


# ---------------------------------------------------------------- validation du contrat

class InvalidEvent(ValueError):
    """Événement non conforme : `rule` identifie la règle violée, `args[0]` le détail."""

    def __init__(self, rule, detail):
        super().__init__(detail)
        self.rule = rule


def parse_event_time(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def validate(envelope, topic=None):
    """Retourne l'enveloppe si elle respecte le contrat, sinon lève InvalidEvent."""
    if not isinstance(envelope, dict):
        raise InvalidEvent("not_an_object", "Le message n'est pas un objet JSON.")
    missing = [f for f in REQUIRED if f not in envelope]
    if missing:
        raise InvalidEvent("missing_field", f"Champs absents : {', '.join(missing)}.")
    unknown = [f for f in envelope if f not in REQUIRED + OPTIONAL]
    if unknown:
        raise InvalidEvent("unknown_field", f"Champs inconnus : {', '.join(sorted(unknown))}.")
    if envelope["schema_version"] not in SUPPORTED_VERSIONS:
        raise InvalidEvent("schema_version", f"Version de schéma non prise en charge : {envelope['schema_version']!r}.")
    for name in ("event_id", "source", "customer_id", "event_type", "origin", "event_time", "ingested_at"):
        if not isinstance(envelope[name], str) or not envelope[name]:
            raise InvalidEvent("bad_type", f"{name} doit être un texte non vide.")
    try:
        uuid.UUID(envelope["event_id"])
    except ValueError:
        raise InvalidEvent("bad_event_id", "event_id doit être un UUID.") from None
    if envelope["source"] not in SOURCES:
        raise InvalidEvent("unknown_source", f"Source inconnue : {envelope['source']!r}.")
    if topic is not None and topic != topic_for(envelope["source"]):
        raise InvalidEvent("source_topic_mismatch",
                           f"L'événement {envelope['source']} ne doit pas circuler dans {topic}.")
    if not envelope["customer_id"].startswith(f"{envelope['source']}:") or \
            len(envelope["customer_id"]) == len(envelope["source"]) + 1:
        raise InvalidEvent("customer_scope", "customer_id doit être de la forme <source>:<identifiant> (DAT-01).")
    for name in ("event_time", "ingested_at"):
        if not TIME_FORMAT.fullmatch(envelope[name]):
            raise InvalidEvent("bad_time", f"{name} doit être au format YYYY-MM-DDTHH:MM:SSZ (UTC).")
        try:
            parse_event_time(envelope[name])
        except ValueError:
            raise InvalidEvent("bad_time", f"{name} n'est pas une date valide.") from None
    if envelope["origin"] not in ORIGINS:
        raise InvalidEvent("bad_origin", f"origin doit valoir {' ou '.join(ORIGINS)}.")
    if not isinstance(envelope["is_simulated"], bool):
        raise InvalidEvent("bad_type", "is_simulated doit être un booléen.")
    if envelope["origin"] == "synthetic" and not envelope["is_simulated"]:
        raise InvalidEvent("simulation_flag", "Un événement synthétique doit avoir is_simulated à vrai (DAT-02).")
    if not isinstance(envelope["payload"], dict):
        raise InvalidEvent("bad_type", "payload doit être un objet.")
    batch = envelope.get("batch_id")
    if batch is not None and not (isinstance(batch, str) and TOKEN.fullmatch(batch)):
        raise InvalidEvent("bad_batch_id", "batch_id invalide.")
    return envelope


def decode(raw):
    """Octets du message vers enveloppe validable ; InvalidEvent si ce n'est pas du JSON."""
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise InvalidEvent("not_json", "Le message n'est pas du JSON UTF-8 valide.") from None
