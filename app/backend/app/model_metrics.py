"""Publication en lecture des résultats T11–T15, sans recalcul de modèles."""

import argparse
import json
import math
from datetime import date, datetime, timezone

import duckdb

from app.core.config import get_settings
from app.gold import CUSTOMER_TABLES, SOURCES, connect, utc

TABLE = "app_read.model_metrics"
SCHEMA = """CREATE TABLE IF NOT EXISTS app_read.model_metrics (
    customer_key varchar NOT NULL, source varchar NOT NULL, batch_id varchar NOT NULL,
    kind varchar NOT NULL, as_of timestamptz NOT NULL, value double precision,
    label varchar, unit varchar NOT NULL, horizon varchar, version varchar NOT NULL,
    data_origin varchar NOT NULL, reason varchar, explanations varchar NOT NULL,
    PRIMARY KEY (customer_key, batch_id, kind, as_of)
)"""
# Un score d'une source se lit sans parcourir ceux des autres (Copilot) ; DuckDB n'en a pas besoin.
# ``registered`` : le client du score a une fiche dans le registre du lot. Vérifié une fois ici, et non à chaque question.
REGISTERED = "ALTER TABLE app_read.model_metrics ADD COLUMN IF NOT EXISTS registered boolean NOT NULL DEFAULT true"
KIND_INDEX = """CREATE INDEX IF NOT EXISTS model_metrics_kind_idx
    ON app_read.model_metrics (source, batch_id, data_origin, kind, label) INCLUDE (customer_key, value, registered)"""

# Source, lot et origine vont ensemble : supposés indépendants, une petite source est estimée à une ligne et sa jointure ne finit pas.
BATCH_STATISTICS = f"CREATE STATISTICS IF NOT EXISTS app_read.model_metrics_batch (mcv) ON source, batch_id, data_origin FROM {TABLE}"
# Source contracts expose distinct semantics; payment default never becomes churn.
MODEL_KINDS = {
    "churn": ({"kkbox", "telco"}, (("churn_probability", "probability", "ratio", "30 jours après expiration"),)),
    "default": ({"amex"}, (("default_probability", "probability", "ratio", "120 jours"),)),
    "survival": ({"telco", "kkbox"}, tuple((f"survival_{months}m", f"survival_{months}m", "ratio", f"{months} mois") for months in (3, 6, 12))),
    "clv": ({"telco", "kkbox"}, (("revenue_clv", "revenue_clv", "source", None),
        ("margin_clv", "margin_clv", "source", None), ("monthly_revenue", "monthly_revenue", "source", "1 mois"))),
    "segment": ({"telco", "bank"}, (("segment", None, "catégorie", None),)),
    "risk_value": ({"kkbox", "telco"}, (("risk_value_segment", None, "catégorie", None),)),
}

# Horizon propre à une source, quand il diffère de celui de MODEL_KINDS.
SOURCE_HORIZONS = {
    ("churn_probability", "telco"): "trimestre observé",
    ("segment", "bank"): "30 jours",
    ("survival_3m", "kkbox"): "90 jours", ("survival_6m", "kkbox"): "180 jours", ("survival_12m", "kkbox"): "365 jours",
}
# Colonne du fichier propre à une source : la survie KKBox est calculée en jours.
SOURCE_COLUMNS = {
    ("survival_3m", "kkbox"): "survival_90d", ("survival_6m", "kkbox"): "survival_180d", ("survival_12m", "kkbox"): "survival_365d",
}


def timestamp(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if isinstance(value, date) and not isinstance(value, datetime):
        value = datetime.combine(value, datetime.min.time())
    return utc(value)


def number(value):
    return float(value) if value is not None and math.isfinite(float(value)) else None


def normalize(row, *, source, batch, origin, model, fallback_date=None):
    key = row.get("customer_key")
    if not isinstance(key, str) or not key.startswith(source + ":") or not key[len(source)+1:]:
        raise ValueError("Clé client incompatible avec la source déclarée.")
    if row.get("batch_id") is not None and row["batch_id"] != batch:
        raise ValueError("Lot de score différent du lot déclaré.")
    if row.get("data_origin") != origin:
        raise ValueError("Origine de score différente du lot déclaré.")
    reference = row.get("prediction_at") or row.get("as_of") or fallback_date
    if reference is None:
        raise ValueError("Date de référence nécessaire pour les sorties non datées.")
    reference = timestamp(reference)
    version = (row.get("risk_value_rule_version") or row.get("rule_version") or row.get("segmentation_version")
               or row.get("clv_version") or row.get("model_version"))
    if not version:
        raise ValueError("Version du modèle ou de la règle absente.")
    if row.get("clv_version") and row.get("model_version") and model == "clv":
        version = f"{row['clv_version']} / {row['model_version']}"
    reason = row.get("eligibility_reason") or row.get("unavailable_reason")
    if row.get("shap_top") is not None:  # AmEx v2 : les plus fortes contributions, déjà choisies, en JSON
        shap = {name: number(value) for name, value in json.loads(row["shap_top"]).items()}
    else:
        shap = {name[5:]: number(value) for name, value in row.items() if name.startswith("shap_") and name not in {"shap_base_log_odds", "shap_top"}}
    shap = {name: value for name, value in shap.items() if value is not None}
    top = sorted(shap.items(), key=lambda item: abs(item[1]), reverse=True)
    extra = {"shap_log_odds": dict(top[:10]), "threshold": number(row.get("threshold")),
             "value_threshold": number(row.get("value_threshold")),
             "segment_reason": row.get("segment_reason"), "decision_version": row.get("decision_version")}
    for kind, column, unit, horizon in MODEL_KINDS[model][1]:
        column = SOURCE_COLUMNS.get((kind, source), column)
        if column is not None and column not in row:
            raise ValueError(f"Colonne de résultat absente : {column}.")
        value = number(row.get(column)) if column else None
        if unit == "ratio" and value is not None and not 0 <= value <= 1:
            raise ValueError("Probabilité hors intervalle.")
        label = str(row["risk_class"]) if kind.endswith("probability") and row.get("risk_class") is not None else None
        if column is None:
            label = row.get("segment_label") or row.get("segment_id") or row.get("segment")
        if kind in {"revenue_clv", "margin_clv"}:
            horizon = f"{row['horizon_months']} mois" if row.get("horizon_months") is not None else None
        horizon = SOURCE_HORIZONS.get((kind, source), horizon)
        metric_reason = (reason or ("no_margin_rate" if kind == "margin_clv" else "result_missing")) if value is None and label is None else None
        yield (key, source, batch, kind, reference, value, label, unit, horizon,
               str(version), origin, metric_reason, json.dumps(extra, ensure_ascii=False))


def mark_registered(db, source, batch, kinds):
    """Repère les scores sans fiche client dans le registre publié du lot (PostgreSQL)."""
    registry = f"gold.{CUSTOMER_TABLES[source]}"
    if not db.one(f"SELECT 1 AS found FROM {registry} WHERE batch_id=? LIMIT 1", [batch]):
        raise ValueError("Publier le lot avant ses scores : son registre de clients est absent de Gold.")
    db.execute("SET LOCAL enable_nestloop = off")
    db.execute(f"""UPDATE {TABLE} m SET registered=false WHERE m.source=? AND m.batch_id=? AND m.kind IN ({','.join('?' for _ in kinds)})
        AND NOT EXISTS (SELECT 1 FROM {registry} c WHERE c.customer_key=m.customer_key AND c.batch_id=m.batch_id)""", [source, batch, *kinds])


def publish_file(db, filename, *, source, batch, model, fallback_date=None):
    if source not in MODEL_KINDS[model][0]:
        raise ValueError("Modèle incompatible avec la source.")
    info = db.one("SELECT origin FROM ingestion.batches WHERE source=? AND batch_id=? AND status='succeeded'", (source, batch))
    if not info:
        raise ValueError("Lot de données réussi introuvable.")
    db.execute("CREATE SCHEMA IF NOT EXISTS app_read")
    db.execute(SCHEMA)
    if db.postgres:
        db.execute(REGISTERED)
    # Une remise remplace atomiquement les résultats de ce type pour ce lot.
    kinds = [kind[0] for kind in MODEL_KINDS[model][1]]
    db.execute(f"DELETE FROM {TABLE} WHERE source=? AND batch_id=? AND kind IN ({','.join('?' for _ in kinds)})", [source, batch, *kinds])
    if db.has_relation("app_read", "dashboard_values"):  # les valeurs enregistrées contiennent les anciens scores
        db.execute("DELETE FROM app_read.dashboard_values WHERE source=?", [source])
    query = f"INSERT INTO {TABLE} VALUES ({','.join('?' for _ in range(13))})"
    count = 0
    with duckdb.connect() as reader:
        cursor = reader.execute("SELECT * FROM read_parquet(?)", [str(filename)])
        names = [column[0] for column in cursor.description]
        while rows := cursor.fetchmany(1000):
            values = [metric for values in rows for metric in normalize(dict(zip(names, values)), source=source,
                batch=batch, origin=info["origin"], model=model, fallback_date=fallback_date)]
            if db.postgres:
                with db.connection.cursor() as target:
                    target.executemany(query.replace("?", "%s"), values)
            else:
                db.connection.executemany(query, values)
            count += len(rows)
    if db.postgres:
        mark_registered(db, source, batch, kinds)
        db.execute(KIND_INDEX)
        db.execute(BATCH_STATISTICS)
        db.execute(f"ANALYZE {TABLE}")  # une source nouvelle est inconnue des statistiques : ses jointures ne finiraient pas
    if not count:
        raise ValueError("Fichier sans résultat ; publication annulée.")
    return count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=SOURCES, required=True)
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--model", choices=MODEL_KINDS, required=True)
    parser.add_argument("--file", required=True)
    parser.add_argument("--as-of", help="Date réelle de référence des sorties non datées (ISO 8601).")
    args = parser.parse_args()
    with connect(get_settings(), write=True) as db:
        count = publish_file(db, args.file, source=args.source, batch=args.batch_id, model=args.model, fallback_date=args.as_of)
    print(f"Résultats clients publiés : {count}")


if __name__ == "__main__":
    main()
