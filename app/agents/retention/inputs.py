"""Entrée ``offers_input_v1`` du mode réel, lue dans ``app_read.model_metrics`` (lot publié de la source).

Correspondances : ``churn_probability`` → churn, ``revenue_clv`` → clv, ``risk_value_segment``
→ segments. Telco : client actif si ``Churn = 0`` dans le lot publié ; aucune source ne le dit
pour kkbox, l'état y reste inconnu. Une valeur absente reste ``None`` avec son motif
publié ; elle n'est jamais remplacée par zéro. Les sources ne sont jamais jointes entre elles.
"""

import json
from datetime import date, datetime, timezone
from typing import Any

from app.gold import CUSTOMER_TABLES, Database, publications
from app.model_metrics import TABLE

SEGMENT_KIND = "risk_value_segment"


def _day(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return str(value)[:10]


def _active_customers(db: Database, source: str, batch_id: str) -> dict[str, bool | None]:
    """Clients dont le lot publié dit s'ils sont encore là (Telco : ``Churn = 0``)."""
    if source != "telco":
        return {}
    rows = db.rows("SELECT customer_key, churn FROM gold.gold_telco_customers WHERE _source=? AND batch_id=?", (source, batch_id))
    return {row["customer_key"]: None if row["churn"] is None else row["churn"] == 0 for row in rows}


def real_input(db: Database, source: str) -> dict[str, Any] | None:
    """Construit l'entrée du moteur T16 ; ``None`` si la source n'a pas de lot publié."""
    info = publications(db, [source]).get(source)
    if info is None:
        return None
    customers = db.one(f"SELECT count(*) AS n FROM gold.{CUSTOMER_TABLES[source]} WHERE _source=? AND batch_id=?",
                       (source, info["batch_id"]))["n"]
    payload: dict[str, Any] = {
        "schema_version": "offers_input_v1",
        "as_of": datetime.now(timezone.utc).date().isoformat(),
        "is_simulated": info["data_origin"] != "observed",
        "provenance": f"app_read.model_metrics, lot publié {info['batch_id']} ({info['data_origin']})",
        "churn": [], "clv": [], "segments": [], "customer_state": [],
        "published_customers": customers,
        "batch_id": info["batch_id"],
        "active_customers": _active_customers(db, source, info["batch_id"]),
    }
    if not db.has_relation("app_read", "model_metrics"):
        return payload
    kinds = ("churn_probability", "revenue_clv", SEGMENT_KIND)
    # Même sélection que le dashboard T19 : lot publié, origine du lot, clients présents dans Gold, dernier résultat.
    rows = db.rows(f"""SELECT * FROM (SELECT m.*, row_number() OVER (PARTITION BY m.customer_key, m.kind ORDER BY m.as_of DESC) AS rank
        FROM {TABLE} m WHERE m.source=? AND m.batch_id=? AND m.data_origin=? AND m.kind IN (?, ?, ?)
        AND EXISTS (SELECT 1 FROM gold.{CUSTOMER_TABLES[source]} c WHERE c.customer_key=m.customer_key
        AND c._source=m.source AND c.batch_id=m.batch_id)) AS ranked WHERE rank=1 ORDER BY customer_key, kind""",
                   (source, info["batch_id"], info["data_origin"], *kinds))
    for row in rows:
        common = {"customer_key": row["customer_key"], "data_origin": row["data_origin"]}
        if row["kind"] == "churn_probability":
            explanations = json.loads(row["explanations"] or "{}")
            payload["churn"].append({**common, "prediction_at": _day(row["as_of"]), "probability": row["value"],
                                     "eligibility_reason": row["reason"] if row["value"] is None else None,
                                     "model_version": row["version"],
                                     "shap_log_odds": explanations.get("shap_log_odds") or None})
        elif row["kind"] == "revenue_clv":
            payload["clv"].append({**common, "as_of": _day(row["as_of"]), "revenue_clv": row["value"],
                                   "amount_unit": "source" if row["unit"] == "source" else row["unit"],
                                   "unavailable_reason": row["reason"] if row["value"] is None else None,
                                   "clv_version": row["version"]})
        else:
            payload["segments"].append({"customer_key": row["customer_key"], "segment": row["label"]})
    return payload
