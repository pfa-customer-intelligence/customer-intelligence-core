"""Exploration T18 : requêtes Gold bornées, sans fusion entre sources."""

import json

from fastapi import HTTPException

from app.gold import CUSTOMER_TABLES, is_stale, publication_status, publications, utc
from app.model_metrics import TABLE

PROFILES = {
    "telco": "contract AS contract, tenure_in_months AS tenure_months, monthly_charge AS monthly_charge, churn AS observed_churn",
    "kkbox": "registration_init_time AS registered_at, registered_via",
    "amex": "target AS observed_default_120d",
    "bank": "customer_key AS registry_key",
}

HISTORY = {
    "kkbox": [
        ("gold_kkbox_transactions", "transaction_date", "Abonnement", "actual_amount_paid", "source", "membership_expire_date"),
        ("gold_kkbox_user_logs", "date", "Écoute", "total_secs", "secondes", "NULL"),
    ],
    "amex": [("gold_amex_statements", "s_2", "Relevé", "NULL", None, "NULL")],
    "bank": [("gold_bank_transactions", "transaction_date", "Opération", "amount_raw", "raw", "NULL")],
}


def customer_selection(published, *, search, origin):
    """Requête commune à l'écran T18 et à l'export T24 : mêmes sources, origine et recherche ; ``None`` sans lot."""
    queries, params = [], []
    for source, info in published.items():
        if origin and origin != info["data_origin"]:
            continue
        queries.append(f"SELECT customer_key, CAST(? AS varchar) AS source, batch_id FROM gold.{CUSTOMER_TABLES[source]} WHERE batch_id=? AND _source=?")
        params.extend([source, info["batch_id"], source])
    if not queries:
        return None, []
    combined = " UNION ALL ".join(queries)
    where = ""
    if search:
        escaped = search.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        where = " WHERE lower(customer_key) LIKE lower(?) ESCAPE '!'"
        params.append(f"%{escaped}%")
    return f"SELECT * FROM ({combined}) AS customers{where}", params


def customer_rows(db, published, settings, selection, params, limit=""):
    """Lignes triées dans l'ordre de l'écran T18, avec l'état de publication de leur source."""
    statuses = {source: publication_status(info, settings) for source, info in published.items()}
    rows = db.rows(f"{selection} ORDER BY source, customer_key{limit}", params)
    return [{**row, **statuses[row["source"]]} for row in rows]


def list_customers(db, sources, settings, *, search, origin, page, page_size):
    published = publications(db, sources)
    availability = [publication_status(published[source], settings) if source in published else
                    {"source": source, "status": "unavailable", "batch_id": None, "published_at": None, "data_origin": None}
                    for source in sources]
    selection, params = customer_selection(published, search=search, origin=origin)
    if selection is None:
        return {"items": [], "meta": {"page": page, "page_size": page_size, "total": 0}, "sources": availability}
    total = db.one(f"SELECT count(*) AS total FROM ({selection}) AS matches", params)["total"]
    items = customer_rows(db, published, settings, selection, [*params, page_size, (page - 1) * page_size],
                          " LIMIT ? OFFSET ?")
    return {"items": items, "meta": {"page": page, "page_size": page_size, "total": total}, "sources": availability}


def all_customers(db, sources, settings, *, search, origin):
    """Toutes les lignes de l'écran T18, lues en une seule requête (export T24)."""
    published = publications(db, sources)
    selection, params = customer_selection(published, search=search, origin=origin)
    return customer_rows(db, published, settings, selection, params) if selection else []


def history_for(db, source, key, batch, batch_pk=None, limit=50):
    """``batch_pk`` : lot donné aussi par sa clé technique, pour utiliser l'index par client de ce lot (dbt)."""
    queries, params = [], []
    lot = "" if batch_pk is None else " AND _batch_pk=?"
    for table, date_column, event, value, unit, end_date in HISTORY.get(source, []):
        unit_expr = "currency" if source == "bank" else "CAST(? AS varchar)"
        queries.append(f"""SELECT CAST({date_column} AS timestamp) AS event_at, CAST(? AS varchar) AS event_type,
            CAST({value} AS double precision) AS value, {unit_expr} AS unit,
            CAST({end_date} AS timestamp) AS end_at, _row_number AS row_number
            FROM gold.{table} WHERE customer_key=? AND batch_id=? AND _source=?{lot} AND {date_column} IS NOT NULL""")
        params.extend([event, *([] if source == "bank" else [unit]), key, batch, source, *([] if batch_pk is None else [batch_pk])])
    if not queries:
        return {"items": [], "total": None, "status": "undated_snapshot"}
    selection = " UNION ALL ".join(queries)
    total = db.one(f"SELECT count(*) AS total FROM ({selection}) AS events", params)["total"]
    items = db.rows(f"SELECT * FROM ({selection}) AS events ORDER BY event_at DESC, event_type, row_number DESC LIMIT ?", [*params, limit])
    for item in items:
        item["event_at"] = utc(item["event_at"])
        if item["end_at"] is not None:
            item["end_at"] = utc(item["end_at"])
    return {"items": items, "total": total, "status": "available" if total else "unavailable"}


def metrics_for(db, source, key, info, settings):
    if not db.has_relation("app_read", "model_metrics"):
        return []
    rows = db.rows(f"""SELECT * FROM (SELECT *, row_number() OVER (PARTITION BY kind ORDER BY
        CASE WHEN batch_id=? AND data_origin=? THEN 0 ELSE 1 END, as_of DESC, batch_id DESC) AS rank
        FROM {TABLE} WHERE source=? AND customer_key=?) AS metrics WHERE rank=1 ORDER BY kind""",
        (info["batch_id"], info["data_origin"], source, key))
    for row in rows:
        row.pop("rank")
        row["explanations"] = json.loads(row["explanations"])
        if row["batch_id"] != info["batch_id"] or row["data_origin"] != info["data_origin"]:
            row.update(status="stale", value=None, label=None, explanations={}, reason="different_publication")
        elif row["value"] is None and row["label"] is None:
            row["status"] = "unavailable"
        else:
            row["status"] = "stale" if is_stale(row["as_of"], settings) or is_stale(info["published_at"], settings) else "available"
    return rows


def customer_detail(db, source, key, settings):
    published = publications(db, [source])
    if source not in published:
        raise HTTPException(503, detail={"code": "source_unavailable", "message": "Aucun lot publié pour cette source."})
    info = published[source]
    where, params = "customer_key=? AND batch_id=? AND _source=?", [key, info["batch_id"], source]
    batch_pk = None
    if source in HISTORY:
        # Millions de lignes : l'historique passe par l'index par client du lot (dbt).
        batch_pk = db.one("SELECT batch_pk FROM publish.v_published_batches WHERE source=?", (source,))["batch_pk"]
    if source == "kkbox":
        # Le profil passe par l'index unique de l'import (msno).
        where, params = f"{where} AND msno=?", [*params, key.removeprefix("kkbox:")]
    profile = db.one(f"SELECT {PROFILES[source]} FROM gold.{CUSTOMER_TABLES[source]} WHERE {where}", params)
    if profile is None:
        raise HTTPException(404, detail={"code": "customer_not_found", "message": "Client absent du lot publié."})
    if profile.get("registered_at") is not None:
        profile["registered_at"] = utc(profile["registered_at"])
    return {"customer_key": key, **publication_status(info, settings), "profile": profile,
            "history": history_for(db, source, key, info["batch_id"], batch_pk),
            "metrics": metrics_for(db, source, key, info, settings)}
