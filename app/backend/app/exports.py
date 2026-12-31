"""T24 - Exports filtres (clients, propositions, indicateurs), audit et idempotence.

Un export est calcule a partir des memes lectures que les ecrans T18/T19/T21 et filtre
par les sources autorisees par le jeton. Le contenu est fige dans la base applicative
(schema ``ops``) pour qu'un rejeu avec la meme cle d'idempotence renvoie exactement le
meme fichier, sans nouvelle ecriture ni nouvelle ligne d'audit.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import time
import uuid
from datetime import date, datetime, timezone
from typing import Any

from app.agents.retention import store as proposal_store
from app.appdb import CONFLICT_ERRORS, PROPOSAL_STATUSES, now, read_app
from app.core.security import UserContext
from app.customer_read import all_customers
from app.dashboard_read import PERIOD_UNAVAILABLE, report
from app.gold import SOURCES, allowed_sources, read_gold, utc

RESOURCES = ("customers", "proposals", "indicators")
FORMATS = ("csv", "json")
CONFLICT_WAIT_SECONDS = 2.0
ORIGINS = ("observed", "synthetic", "replayed")
KEY_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")

CUSTOMER_COLUMNS = ("customer_key", "source", "batch_id", "data_origin", "published_at", "status")
PROPOSAL_COLUMNS = (
    "proposal_id", "proposal_version", "status", "status_reason", "customer_key", "source",
    "offer_id", "offer_label", "cost", "amount_unit", "rank_score", "is_simulated", "run_id",
    "created_at", "updated_at",
)
INDICATOR_COLUMNS = (
    "source", "batch_id", "data_origin", "published_at", "publication_status", "indicator_id",
    "title", "definition", "unit", "grain", "value", "denominator", "basis", "status",
    "reference_start", "reference_end", "horizon", "previous_value", "previous_denominator",
    "delta", "reason",
)
COLUMNS = {"customers": CUSTOMER_COLUMNS, "proposals": PROPOSAL_COLUMNS, "indicators": INDICATOR_COLUMNS}


class ExportError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _iso(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, datetime):
        return utc(value).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def normalize_key(value: Any) -> str:
    if not isinstance(value, str) or not KEY_PATTERN.fullmatch(value):
        raise ExportError(422, "invalid_idempotency_key",
                          "En-tête Idempotency-Key requis : 8 à 128 caractères parmi A-Z, a-z, 0-9, . _ : -.")
    return value


def _normalize_date(value: Any, field: str) -> date:
    if not isinstance(value, str) or not value:
        raise ExportError(422, "invalid_filters", f"Le filtre {field} doit être une date ISO.")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ExportError(422, "invalid_filters", f"Le filtre {field} doit être une date ISO.") from exc
    if parsed.year < 1900 or parsed.year > 2200:
        raise ExportError(422, "invalid_filters", f"Le filtre {field} est hors plage (1900–2200).")
    return parsed


def normalize_filters(resource: str, filters: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(filters, dict):
        raise ExportError(422, "invalid_filters", "filters doit être un objet JSON.")
    if resource == "customers":
        unknown = set(filters) - {"source", "q", "origin"}
        if unknown:
            raise ExportError(422, "invalid_filters", "Filtre inconnu pour l'export clients.")
        normalized: dict[str, Any] = {}
        if filters.get("source") is not None:
            if filters["source"] not in SOURCES:
                raise ExportError(422, "invalid_filters", "Source inconnue.")
            normalized["source"] = filters["source"]
        if filters.get("origin") is not None:
            if filters["origin"] not in ORIGINS:
                raise ExportError(422, "invalid_filters", "Origine inconnue.")
            normalized["origin"] = filters["origin"]
        if filters.get("q") is not None:
            if not isinstance(filters["q"], str) or len(filters["q"]) > 200:
                raise ExportError(422, "invalid_filters", "La recherche q doit être un texte de 200 caractères au plus.")
            search = filters["q"].strip()
            if search:
                normalized["q"] = search
        return normalized
    if resource == "proposals":
        unknown = set(filters) - {"source", "status"}
        if unknown:
            raise ExportError(422, "invalid_filters", "Filtre inconnu pour l'export propositions.")
        normalized = {}
        if filters.get("source") is not None:
            if filters["source"] not in SOURCES:
                raise ExportError(422, "invalid_filters", "Source inconnue.")
            normalized["source"] = filters["source"]
        if filters.get("status") is not None:
            if filters["status"] not in PROPOSAL_STATUSES:
                raise ExportError(422, "invalid_filters", "Statut de proposition inconnu.")
            normalized["status"] = filters["status"]
        return normalized
    if resource == "indicators":
        unknown = set(filters) - {"source", "start", "end"}
        if unknown:
            raise ExportError(422, "invalid_filters", "Filtre inconnu pour l'export indicateurs.")
        normalized = {}
        if filters.get("source") is not None:
            if filters["source"] not in SOURCES:
                raise ExportError(422, "invalid_filters", "Source inconnue.")
            normalized["source"] = filters["source"]
        start, end = filters.get("start"), filters.get("end")
        if (start is None) != (end is None):
            raise ExportError(422, "invalid_filters", "Les filtres start et end doivent être fournis ensemble.")
        if start is not None:
            start_day, end_day = _normalize_date(start, "start"), _normalize_date(end, "end")
            if start_day > end_day:
                raise ExportError(422, "invalid_filters", "La date de début doit précéder la date de fin.")
            normalized["start"], normalized["end"] = start_day.isoformat(), end_day.isoformat()
        return normalized
    raise ExportError(422, "invalid_resource", "Ressource d'export inconnue.")


def _customer_rows(settings, sources: list[str], filters: dict[str, Any]) -> list[dict[str, Any]]:
    with read_gold(settings) as db:
        rows = all_customers(db, sources, settings, search=filters.get("q"), origin=filters.get("origin"))
    return [{column: row.get(column) for column in CUSTOMER_COLUMNS} for row in rows]


def _proposal_rows(db, sources: list[str], filters: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    page = 1
    while True:
        result = proposal_store.list_proposals(db, sources, status=filters.get("status"),
                                               page=page, page_size=200)
        rows.extend(result["items"])
        if not result["items"] or len(rows) >= result["meta"]["total"]:
            break
        page += 1
    return [{column: row.get(column) for column in PROPOSAL_COLUMNS} for row in rows]


def _indicator_rows(settings, sources: list[str], filters: dict[str, Any]) -> list[dict[str, Any]]:
    period = None
    if "start" in filters:
        period = (date.fromisoformat(filters["start"]), date.fromisoformat(filters["end"]))
    with read_gold(settings) as db:
        dashboard = report(db, sources, settings, period)
    if any(item.get("reason") == PERIOD_UNAVAILABLE for item in dashboard["sources"]):
        # Sans cette source, le fichier semblerait complet.
        raise ExportError(422, PERIOD_UNAVAILABLE, "Période non disponible pour ce volume : exporter KKBox sans dates.")
    rows: list[dict[str, Any]] = []
    for source_report in dashboard["sources"]:
        for indicator in source_report["indicators"]:
            rows.append({
                "source": source_report["source"],
                "batch_id": source_report["batch_id"],
                "data_origin": source_report["data_origin"],
                "published_at": source_report["published_at"],
                "publication_status": source_report["status"],
                "indicator_id": indicator["indicator_id"],
                "title": indicator["title"],
                "definition": indicator["definition"],
                "unit": indicator["unit"],
                "grain": indicator["grain"],
                "value": indicator["value"],
                "denominator": indicator["denominator"],
                "basis": indicator["basis"],
                "status": indicator["status"],
                "reference_start": indicator["reference_start"],
                "reference_end": indicator["reference_end"],
                "horizon": indicator["horizon"],
                "previous_value": indicator["previous_value"],
                "previous_denominator": indicator["previous_denominator"],
                "delta": indicator["delta"],
                "reason": indicator["reason"],
            })
    return rows


def render(rows: list[dict[str, Any]], columns: tuple[str, ...], fmt: str) -> str:
    normalized = [{column: _iso(row.get(column)) for column in columns} for row in rows]
    if fmt == "json":
        return json.dumps(normalized, ensure_ascii=False, indent=2) + "\n"
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(columns), lineterminator="\n")
    writer.writeheader()
    for row in normalized:
        writer.writerow({
            key: "" if value is None else ("true" if value is True else "false" if value is False
                                           else json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict))
                                           else str(value))
            for key, value in row.items()
        })
    return buffer.getvalue()


def _metadata(row: dict[str, Any], *, replayed: bool) -> dict[str, Any]:
    created = row["created_at"]
    created_at = utc(created).isoformat() if isinstance(created, datetime) else str(created)
    return {
        "export_id": row["export_id"],
        "resource": row["resource"],
        "format": row["format"],
        "filters": json.loads(row["filters"]),
        "sources": json.loads(row["source_scope"]),
        "columns": json.loads(row["columns"]),
        "row_count": int(row["row_count"]),
        "sha256": row["sha256"],
        "created_at": created_at,
        "replayed": replayed,
        "download_url": f"/api/v1/exports/{row['export_id']}/download",
    }


def _same_request(row: dict[str, Any], *, actor: str, resource: str, fmt: str,
                  filters: dict[str, Any], sources: list[str]) -> bool:
    return (row["actor"] == actor and row["resource"] == resource and row["format"] == fmt
            and json.loads(row["filters"]) == filters
            and json.loads(row["source_scope"]) == sources)


def _audit(db, *, export_id: str | None, event_type: str, actor: str,
           source_scope: list[str], detail: dict[str, Any]) -> None:
    db.execute("""INSERT INTO ops.audit_events (event_id, export_id, event_type, actor,
        source_scope, detail, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (str(uuid.uuid4()), export_id, event_type, actor, json.dumps(source_scope),
         json.dumps(detail, ensure_ascii=False), now()))


def _existing_by_key(db, key: str) -> dict[str, Any] | None:
    return db.one("SELECT * FROM ops.exports WHERE idempotency_key=?", (key,))


def _committed_by_other(db, key: str) -> dict[str, Any] | None:
    """Export du gagnant après un conflit de clé.

    DuckDB refuse le doublon un court instant avant que la ligne validée par l'autre connexion soit
    visible : la relecture attend donc cette ligne. PostgreSQL fait déjà attendre l'insertion perdante.
    """
    deadline = time.monotonic() + CONFLICT_WAIT_SECONDS
    while (existing := _existing_by_key(db, key)) is None and time.monotonic() < deadline:
        time.sleep(0.01)
    return existing


def _conflict_or_replay(existing: dict[str, Any], *, actor: str, resource: str, fmt: str,
                        filters: dict[str, Any], sources: list[str]) -> dict[str, Any]:
    if not _same_request(existing, actor=actor, resource=resource, fmt=fmt, filters=filters,
                         sources=sources):
        raise ExportError(409, "idempotency_conflict",
                          "Clé d'idempotence déjà utilisée avec un autre acteur, une autre ressource, un autre format, d'autres filtres ou un autre périmètre.")
    return _metadata(existing, replayed=True)


def create_export(settings, *, user: UserContext, resource: str, fmt: str,
                  filters: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
    idempotency_key = normalize_key(idempotency_key)
    if resource not in RESOURCES:
        raise ExportError(422, "invalid_resource", "Ressource d'export inconnue.")
    if fmt not in FORMATS:
        raise ExportError(422, "invalid_format", "Format d'export inconnu.")
    normalized = normalize_filters(resource, filters)
    sources = allowed_sources(user, normalized.get("source"))

    with read_app(settings) as db:
        existing = _existing_by_key(db, idempotency_key)
        if existing is not None:
            return _conflict_or_replay(existing, actor=user.subject, resource=resource, fmt=fmt,
                                       filters=normalized, sources=sources)

    columns = COLUMNS[resource]
    if resource == "customers":
        rows = _customer_rows(settings, sources, normalized)
    elif resource == "indicators":
        rows = _indicator_rows(settings, sources, normalized)
    else:
        with read_app(settings) as db:
            rows = _proposal_rows(db, sources, normalized)
    content = render(rows, columns, fmt)
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    export_id = str(uuid.uuid4())
    created = now()

    with read_app(settings) as db:
        # Conflit intercepté ici : hors du bloc, read_app l'aurait déjà converti en 503.
        try:
            with db.transaction():
                existing = _existing_by_key(db, idempotency_key)
                if existing is not None:
                    return _conflict_or_replay(existing, actor=user.subject, resource=resource,
                                               fmt=fmt, filters=normalized, sources=sources)
                db.execute("""INSERT INTO ops.exports (export_id, idempotency_key, actor, resource,
                    format, filters, source_scope, columns, row_count, sha256, content, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (export_id, idempotency_key, user.subject, resource, fmt,
                     _canonical(normalized), json.dumps(sources), json.dumps(list(columns)),
                     len(rows), digest, content, created))
                _audit(db, export_id=export_id, event_type="export_created", actor=user.subject,
                       source_scope=sources, detail={
                           "resource": resource, "format": fmt, "filters": normalized,
                           "sources": sources, "row_count": len(rows), "sha256": digest,
                       })
        except CONFLICT_ERRORS:
            existing = _committed_by_other(db, idempotency_key)
            if existing is None:
                raise
            return _conflict_or_replay(existing, actor=user.subject, resource=resource, fmt=fmt,
                                       filters=normalized, sources=sources)

    return {
        "export_id": export_id, "resource": resource, "format": fmt, "filters": normalized,
        "sources": sources, "columns": list(columns), "row_count": len(rows),
        "sha256": digest, "created_at": utc(created).isoformat(), "replayed": False,
        "download_url": f"/api/v1/exports/{export_id}/download",
    }


def list_exports(settings, *, user: UserContext, page: int, page_size: int) -> dict[str, Any]:
    with read_app(settings) as db:
        total = db.one("SELECT count(*) AS n FROM ops.exports WHERE actor=?", (user.subject,))["n"]
        rows = db.rows("""SELECT export_id, resource, format, filters, source_scope, columns,
            row_count, sha256, created_at FROM ops.exports WHERE actor=?
            ORDER BY created_at DESC, export_id LIMIT ? OFFSET ?""",
            (user.subject, page_size, (page - 1) * page_size))
    return {"items": [{**_metadata(row, replayed=False), "actor": user.subject} for row in rows],
            "meta": {"page": page, "page_size": page_size, "total": total}}


def export_for_download(settings, *, user: UserContext, export_id: str) -> dict[str, Any]:
    with read_app(settings) as db:
        row = db.one("SELECT * FROM ops.exports WHERE export_id=?", (export_id,))
        if row is None or row["actor"] != user.subject:
            raise ExportError(404, "not_found", "Export introuvable.")
        sources = json.loads(row["source_scope"])
        if not all("*" in user.scopes or f"source:{source}" in user.scopes for source in sources):
            raise ExportError(404, "not_found", "Export introuvable.")
        _audit(db, export_id=export_id, event_type="export_downloaded", actor=user.subject,
               source_scope=sources, detail={
                   "resource": row["resource"], "format": row["format"],
                   "row_count": int(row["row_count"]), "sha256": row["sha256"],
               })
    return row


def list_audit(settings, *, page: int, page_size: int, export_id: str | None = None,
               event_type: str | None = None) -> dict[str, Any]:
    with read_app(settings) as db:
        where, params = "WHERE 1=1", []
        if export_id:
            where += " AND export_id=?"
            params.append(export_id)
        if event_type:
            where += " AND event_type=?"
            params.append(event_type)
        total = db.one(f"SELECT count(*) AS n FROM ops.audit_events {where}", params)["n"]
        rows = db.rows(f"""SELECT event_id, export_id, event_type, actor, source_scope, detail, created_at
            FROM ops.audit_events {where} ORDER BY created_at DESC, event_id LIMIT ? OFFSET ?""",
            [*params, page_size, (page - 1) * page_size])
    items = []
    for row in rows:
        items.append({
            "event_id": row["event_id"], "export_id": row["export_id"], "event_type": row["event_type"],
            "actor": row["actor"], "sources": json.loads(row["source_scope"]),
            "detail": json.loads(row["detail"]),
            "created_at": _iso(row["created_at"]),
        })
    return {"items": items, "meta": {"page": page, "page_size": page_size, "total": total}}
