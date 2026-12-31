"""T19 : indicateurs de référence calculés dans Gold, par source/période."""

import argparse
import json
from datetime import date, datetime, timedelta, timezone

from app.core.config import get_settings
from app.gold import CUSTOMER_TABLES, SOURCES, connect, is_stale, publication_status, publications
from app.model_metrics import TABLE

VALUES_TABLE = "app_read.dashboard_values"
VALUES_SCHEMA = """CREATE TABLE IF NOT EXISTS app_read.dashboard_values (
    source varchar PRIMARY KEY, batch_id varchar NOT NULL, published_at timestamptz NOT NULL, payload varchar NOT NULL)"""

# Une période relit tous les événements du lot (KKBox : 18 millions, banque : 14 millions, AmEx : 5,5 millions).
# Au-delà de ce volume, elle est refusée tout de suite, quelle que soit la source.
PERIOD_MAX_ROWS = 5_000_000
PERIOD_UNAVAILABLE = "period_unavailable"

EVENTS = {
    "kkbox": ("gold_kkbox_transactions", "transaction_date", "Transactions"),
    "amex": ("gold_amex_statements", "s_2", "Relevés"),
    "bank": ("gold_bank_transactions", "transaction_date", "Opérations"),
}
SERVICE_COLUMNS = ("phone_service", "multiple_lines", "internet_service", "online_security", "online_backup",
    "device_protection_plan", "premium_tech_support", "streaming_tv", "streaming_movies", "streaming_music", "unlimited_data")


def period_clause(column, period):
    if period is None:
        return "", []
    return f" AND CAST({column} AS date) BETWEEN ? AND ?", list(period)


def table_selection(source, info, table, date_column=None, period=None):
    """Écarte les orphelins T06 et borner les événements au lot, source, registre et période."""
    condition, params = period_clause(f"t.{date_column}", period) if date_column else ("", [])
    return (f"""SELECT t.* FROM gold.{table} t WHERE t._source=? AND t.batch_id=?{condition}
        AND t.customer_key IN (SELECT c.customer_key FROM gold.{CUSTOMER_TABLES[source]} c
        WHERE c._source=? AND c.batch_id=?)""", [source, info["batch_id"], *params, source, info["batch_id"]])


def coverage(db, source, info, table, column):
    query, params = table_selection(source, info, table)
    row = db.one(f"SELECT min(CAST({column} AS date)) AS first_day, max(CAST({column} AS date)) AS last_day FROM ({query}) AS events", params)
    return row["first_day"], row["last_day"]


def avg_value(db, query, params, expression):
    row = db.one(f"SELECT avg(CAST({expression} AS double precision)) AS value, count({expression}) AS n FROM ({query}) AS data", params)
    return row["value"], row["n"]


def per_customer_average(db, query, params, expression):
    selection = f"SELECT {expression} AS measure FROM ({query}) AS events GROUP BY customer_key"
    return avg_value(db, selection, params, "measure")


def snapshot_in_period(info, period):
    return period is None or period[0] <= info["published_at"].date() <= period[1]


def observation_status(info, settings, last_day):
    if last_day is not None and isinstance(last_day, date) and not isinstance(last_day, datetime):
        last_day = datetime.combine(last_day, datetime.min.time(), tzinfo=timezone.utc)
    return "stale" if is_stale(info["published_at"], settings) or (last_day is not None and is_stale(last_day, settings)) else "available"


def metric_result(value, denominator, basis, start=None, end=None, horizon=None, reason=None):
    return {"value": value, "denominator": denominator, "basis": basis, "reference_start": start,
            "reference_end": end, "horizon": horizon, "reason": reason or ("no_observations" if value is None else None)}


def snapshot_metrics(db, source, info, period):
    if source == "telco":
        expressions = {"telco_churn_rate": "churn", "telco_average_monthly_charges": "monthly_charge",
            "telco_senior_share": "senior_citizen", "telco_tenure_months": "tenure_in_months",
            "telco_service_count": " + ".join(SERVICE_COLUMNS)}
        table = CUSTOMER_TABLES[source]
    elif source == "kkbox":
        expressions, table = {"kkbox_churn_rate": "is_churn"}, "gold_kkbox_train"
    elif source == "amex":
        expressions, table = {"amex_default_rate": "target"}, CUSTOMER_TABLES[source]
    else:
        return {}
    match = snapshot_in_period(info, period)
    query, params = table_selection(source, info, table)
    result = {}
    for name, expression in expressions.items():
        value, n = avg_value(db, query, params, expression) if match else (None, None)
        result[name] = metric_result(value, n, "publication", end=info["published_at"].date(),
            horizon="120 jours" if name == "amex_default_rate" else None,
            reason=None if match else "publication_outside_period")
    return result


def dated_average(db, source, info, table, column, period, expression, horizon=None):
    query, params = table_selection(source, info, table, column, period)
    value, n = per_customer_average(db, query, params, expression)
    bounds = db.one(f"SELECT min(CAST({column} AS date)) AS first_day,max(CAST({column} AS date)) AS last_day FROM ({query}) AS events", params)
    return metric_result(value, n, "observation", bounds["first_day"], bounds["last_day"], horizon)


def kkbox_metrics(db, source, info, period):
    logs = "gold_kkbox_user_logs"
    first, last = coverage(db, source, info, logs, "date")
    cutoff = min(last, period[1]) if last is not None and period else last
    start = cutoff - timedelta(days=29) if cutoff else None
    complete = first is not None and start is not None and first <= start and (period is None or period[0] <= start)
    seconds = dated_average(db, source, info, logs, "date", (start, cutoff), "sum(total_secs)", "30 jours") if complete else metric_result(None, None, "observation", start, cutoff, "30 jours", "incomplete_window")
    return {
        "kkbox_active_days": dated_average(db, source, info, logs, "date", period, "count(DISTINCT CAST(date AS date))"),
        "kkbox_total_secs_30d": seconds,
        "kkbox_transaction_count": dated_average(db, source, info, "gold_kkbox_transactions", "transaction_date", period, "count(*)"),
    }


def bank_metrics(db, source, info, period):
    table, column = "gold_bank_transactions", "transaction_date"
    first, last = coverage(db, source, info, table, column)
    cutoff = period[1] if period else last
    recency = metric_result(None, None, "observation", first, cutoff, reason="cutoff_outside_coverage")
    if cutoff and first and first <= cutoff <= last:
        selection, params = table_selection(source, info, table, column, (first, cutoff))
        query = f"SELECT CAST(? AS date) - max(CAST(transaction_date AS date)) AS measure FROM ({selection}) AS events GROUP BY customer_key"
        value, n = avg_value(db, query, [cutoff, *params], "measure")
        recency = metric_result(value, n, "observation", first, cutoff)
    return {
        "bank_transaction_count": dated_average(db, source, info, table, column, period, "count(*)"),
        "bank_active_days": dated_average(db, source, info, table, column, period, "count(DISTINCT CAST(transaction_date AS date))"),
        "bank_category_diversity": dated_average(db, source, info, table, column, period, "count(DISTINCT merchant_category_code)"),
        "bank_recency_days": recency,
    }


def indicator_values(db, source, info, period):
    values = snapshot_metrics(db, source, info, period)
    if source == "kkbox":
        values.update(kkbox_metrics(db, source, info, period))
    elif source == "amex":
        values["amex_statement_count"] = dated_average(db, source, info, "gold_amex_statements", "s_2", period, "count(*)")
        values["amex_late_payment_share"] = metric_result(None, None, "observation", reason="payment_code_not_documented")
    elif source == "bank":
        values.update(bank_metrics(db, source, info, period))
    return values


def activity(db, source, info, period):
    if source not in EVENTS:
        return {"label": None, "total": None, "customers": None, "months": [], "coverage_start": None, "coverage_end": None}
    table, column, label = EVENTS[source]
    first, last = coverage(db, source, info, table, column)
    query, params = table_selection(source, info, table, column, period)
    rows = db.rows(f"""SELECT date_trunc('month', {column}) AS month, count(*) AS total,
        count(DISTINCT customer_key) AS customers FROM ({query}) AS events
        WHERE {column} IS NOT NULL GROUP BY 1 ORDER BY 1""", params)
    distinct = db.one(f"SELECT count(DISTINCT customer_key) AS n FROM ({query}) AS events WHERE {column} IS NOT NULL", params)["n"]
    return {"label": label, "total": sum(row["total"] for row in rows) if rows else None,
            "customers": distinct if rows else None, "months": [{**row, "month": row["month"].strftime("%Y-%m")} for row in rows],
            "coverage_start": first, "coverage_end": last}


def model_selection(source, info, period=None):
    """Résultats de modèles du lot publié : source, lot, origine du lot, client présent dans le registre, période."""
    condition, params = period_clause("m.as_of", period)
    return (f"""SELECT m.* FROM {TABLE} m WHERE m.source=? AND m.batch_id=? AND m.data_origin=?{condition}
        AND m.customer_key IN (SELECT c.customer_key FROM gold.{CUSTOMER_TABLES[source]} c WHERE c._source=? AND c.batch_id=?)""",
            [source, info["batch_id"], info["data_origin"], *params, source, info["batch_id"]])


def model_values(db, source, info, period):
    if not db.has_relation("app_read", "model_metrics"):
        return []
    selection, args = model_selection(source, info, period)
    query = f"""SELECT * FROM (SELECT m.*, row_number() OVER (PARTITION BY m.customer_key,m.kind ORDER BY m.as_of DESC) AS rank
        FROM ({selection}) AS m) AS ranked WHERE rank=1"""
    rows = db.rows(f"""SELECT kind, unit, horizon, version, avg(value) AS value, count(value) AS denominator,
        count(*) AS population, min(as_of) AS reference_start, max(as_of) AS reference_end
        FROM ({query}) AS latest WHERE unit <> 'catégorie' GROUP BY kind,unit,horizon,version ORDER BY kind,version,horizon""", args)
    segments = db.rows(f"""SELECT kind, unit, horizon, version, label, count(*) AS population,
        min(as_of) AS reference_start, max(as_of) AS reference_end FROM ({query}) AS latest
        WHERE unit='catégorie' GROUP BY kind,unit,horizon,version,label ORDER BY kind,version,label""", args)
    for segment in segments:
        segment.update(value=segment["population"] if segment["label"] is not None else None, denominator=segment["population"])
    return [*rows, *segments]


def compute(db, source, info, period):
    """Valeurs brutes d'un lot, sans statut : elles ne changent pas tant que le lot et ses scores restent les mêmes."""
    query, params = table_selection(source, info, CUSTOMER_TABLES[source])
    return {"indicators": indicator_values(db, source, info, period), "activity": activity(db, source, info, period),
            "models": model_values(db, source, info, period),
            "customer_count": db.one(f"SELECT count(*) AS n FROM ({query}) AS clients", params)["n"]}


def stored(db, source, info):
    """Valeurs sans période enregistrées par ``store`` pour ce lot publié, ou None."""
    if not db.has_relation("app_read", "dashboard_values"):
        return None
    row = db.one(f"SELECT payload FROM {VALUES_TABLE} WHERE source=? AND batch_id=? AND published_at=?",
                 (source, info["batch_id"], info["published_at"]))
    return json.loads(row["payload"], object_hook=_decode) if row else None


def store(db, source):
    """Calcule et enregistre les valeurs du lot publié (gros lots). Les statuts restent calculés à la lecture."""
    info = publications(db, [source]).get(source)
    if info is None:
        raise ValueError("Aucun lot publié pour cette source.")
    db.execute("CREATE SCHEMA IF NOT EXISTS app_read")
    db.execute(VALUES_SCHEMA)
    payload = json.dumps(compute(db, source, info, None), default=_encode)
    db.execute(f"DELETE FROM {VALUES_TABLE} WHERE source=?", (source,))
    db.execute(f"INSERT INTO {VALUES_TABLE} VALUES (?,?,?,?)", (source, info["batch_id"], info["published_at"], payload))
    return info["batch_id"]


def _encode(value):
    if isinstance(value, datetime):
        return {"$datetime": value.isoformat()}
    if isinstance(value, date):
        return {"$date": value.isoformat()}
    raise TypeError(f"Type non enregistrable : {type(value).__name__}.")


def _decode(value):
    if value.keys() == {"$datetime"}:
        return datetime.fromisoformat(value["$datetime"])
    if value.keys() == {"$date"}:
        return date.fromisoformat(value["$date"])
    return value


def period_too_large(db, source, info):
    """Vrai si le lot dépasse le volume accepté avec une période (lignes chargées, lues dans le registre T06)."""
    row = db.one("SELECT rows_loaded FROM ingestion.batches WHERE source=? AND batch_id=?", (source, info["batch_id"]))
    return (row["rows_loaded"] or 0) > PERIOD_MAX_ROWS


def report(db, sources, settings, period):
    published = publications(db, sources)
    previous = None if period is None else (period[0] - (period[1] - period[0] + timedelta(days=1)), period[0] - timedelta(days=1))
    result = []
    dictionary = db.rows(f"SELECT indicator_id,source,title,definition,unit,grain FROM gold.gold_indicator_dictionary WHERE source IN ({','.join('?' for _ in sources)}) ORDER BY indicator_id", sources)
    for source in sources:
        definitions = [item for item in dictionary if item["source"] == source]
        if source not in published:
            result.append({"source": source, "status": "unavailable", "batch_id": None, "published_at": None,
                "data_origin": None, "indicators": [], "activity": None, "models": [], "customer_count": None})
            continue
        info = published[source]
        if period is not None and period_too_large(db, source, info):
            values = stored(db, source, info)
            result.append({**publication_status(info, settings), "reason": PERIOD_UNAVAILABLE, "indicators": [],
                "activity": None, "models": [], "customer_count": values["customer_count"] if values else None})
            continue
        values = (stored(db, source, info) if period is None else None) or compute(db, source, info, period)
        current = values["indicators"]
        before = indicator_values(db, source, info, previous) if previous else {}
        metrics = []
        for definition in definitions:
            key = definition["indicator_id"]
            indicator = current.get(key, metric_result(None, None, "observation", reason="definition_not_implemented"))
            if key == "telco_average_monthly_charges":
                definition = {**definition, "unit": "unité source"}
            if key in {"telco_churn_rate", "kkbox_churn_rate"}:
                definition = {**definition, "definition": "Part des labels de churn observés égaux à 1 (instantané, date d'observation non disponible)."}
            prior = before.get(key, {})
            status = "unavailable" if indicator["value"] is None else observation_status(info, settings, indicator["reference_end"])
            comparable = indicator["basis"] == "observation" and prior.get("value") is not None and indicator["value"] is not None
            metrics.append({**definition, **indicator, "status": status,
                "previous_value": prior.get("value") if comparable else None,
                "previous_denominator": prior.get("denominator") if comparable else None,
                "delta": indicator["value"] - prior["value"] if comparable else None})
        events = values["activity"]
        prior_events = activity(db, source, info, previous) if previous else {}
        events["previous_total"] = prior_events.get("total")
        models = values["models"]
        prior_models = model_values(db, source, info, previous) if previous else []
        def model_key(row):
            return (row["kind"], row["unit"], row["horizon"], row["version"], row.get("label"))
        indexed = {model_key(row): row for row in prior_models}
        for model in models:
            model["status"] = "unavailable" if model["value"] is None else observation_status(info, settings, model["reference_end"])
            model["previous_value"] = indexed.get(model_key(model), {}).get("value")
        result.append({**publication_status(info, settings), "customer_count": values["customer_count"],
                       "indicators": metrics, "activity": events, "models": models})
    return {"sources": result, "period": {"start": period[0], "end": period[1]} if period else None,
            "previous_period": {"start": previous[0], "end": previous[1]} if previous else None,
            "freshness_days": settings.freshness_days}


def main():
    parser = argparse.ArgumentParser(description="Enregistre les valeurs du tableau de bord du lot publié.")
    parser.add_argument("--source", choices=SOURCES, required=True)
    args = parser.parse_args()
    with connect(get_settings(), write=True) as db:
        print(f"Tableau de bord enregistré : {store(db, args.source)}")


if __name__ == "__main__":
    main()
