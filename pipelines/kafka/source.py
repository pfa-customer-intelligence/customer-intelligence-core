"""Lecture chronologique d'une table Silver sous forme d'événements.

L'ordre est total et ne dépend pas de l'ordre des lignes dans le fichier : par fenêtres de dates, puis tri
sur (date, clé) ou, sans clé, sur toutes les colonnes. Deux lectures donnent donc la même suite d'événements.
"""

from datetime import date, datetime, timedelta, timezone

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.dataset as ds

from events import EVENT_SPECS, build_event, row_signature

SLICE = 5_000  # lignes converties en objets Python à la fois


def event_spec(source, table):
    try:
        return EVENT_SPECS[(source, table)]
    except KeyError:
        known = ", ".join(f"{s}/{t}" for s, t in EVENT_SPECS)
        raise ValueError(f"Pas de rejeu pour {source}/{table} (disponibles : {known}). "
                         "Telco n'a pas d'historique daté.") from None


def _as_date(value):
    return value.date() if isinstance(value, datetime) else value


def time_bounds(dataset, column):
    """Premier et dernier jour d'événement du fichier."""
    result = pc.min_max(dataset.to_table(columns=[column])[column]).as_py()
    if result["min"] is None:
        return None
    return _as_date(result["min"]), _as_date(result["max"])


def _bound(value, arrow_type):
    if pa.types.is_timestamp(arrow_type):
        return pa.scalar(datetime(value.year, value.month, value.day), arrow_type)
    return pa.scalar(value, arrow_type)


def windows(first, last, days):
    """Fenêtres [début, fin[ de `days` jours couvrant first..last inclus."""
    start = first
    while start <= last:
        yield start, start + timedelta(days=days)
        start += timedelta(days=days)


def iter_events(path, spec, date_from=None, date_to=None, window_days=7, ingested_at=None, batch_id=None,
                payload_columns=None, resume_window=None, skip_in_window=0):
    """Génère (début de fenêtre, rang dans la fenêtre, enveloppe) dans l'ordre chronologique.

    `date_from` et `date_to` sont inclus. `resume_window` et `skip_in_window` reprennent un rejeu interrompu.
    """
    if window_days < 1:
        raise ValueError("La fenêtre doit durer au moins un jour.")
    dataset = ds.dataset(path)
    schema = dataset.schema
    needed = {spec.time_column, spec.customer_column, *spec.key}
    missing = [c for c in needed if c not in schema.names]
    if missing:
        raise ValueError(f"{path} : colonnes absentes : {', '.join(missing)}.")
    if payload_columns is not None:
        unknown = [c for c in payload_columns if c not in schema.names]
        if unknown:
            raise ValueError(f"Colonnes de contenu inconnues : {', '.join(unknown)}.")
    bounds = time_bounds(dataset, spec.time_column)
    if bounds is None:
        return
    first, last = max(bounds[0], date_from or bounds[0]), min(bounds[1], date_to or bounds[1])
    if resume_window:
        first = max(first, resume_window)
    time_type = schema.field(spec.time_column).type
    sort_keys = [(spec.time_column, "ascending")] + [(c, "ascending") for c in spec.key if c != spec.time_column]
    if not spec.key:
        sort_keys = [(spec.time_column, "ascending")] + [
            (c, "ascending") for c in schema.names if c != spec.time_column]
    ingested_at = ingested_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    column = ds.field(spec.time_column)
    for start, end in windows(first, last, window_days):
        end = min(end, last + timedelta(days=1))
        table = dataset.to_table(filter=(column >= _bound(start, time_type)) & (column < _bound(end, time_type)))
        if table.num_rows == 0:
            continue
        table = table.sort_by(sort_keys)
        rank, previous, occurrence = 0, None, 0
        for offset in range(0, table.num_rows, SLICE):
            for row in table.slice(offset, SLICE).to_pylist():
                if not spec.key:  # lignes identiques adjacentes après tri complet : numéro d'occurrence
                    signature = row_signature(row)
                    occurrence = occurrence + 1 if signature == previous else 0
                    previous = signature
                rank += 1
                if start == resume_window and rank <= skip_in_window:
                    continue
                yield start, rank, build_event(spec, row, occurrence, ingested_at, batch_id, payload_columns)
