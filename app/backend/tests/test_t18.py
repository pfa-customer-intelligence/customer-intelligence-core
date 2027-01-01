from datetime import datetime, timezone
import json
import os
import shutil

import duckdb
import pytest

from app.core.config import Settings
from app.customer_read import HISTORY, PROFILES
from app.dashboard_read import model_selection
from app.gold import Database, connect
from app.model_metrics import SCHEMA, normalize, publish_file
from tests.conftest import auth_header


def headers(token_factory, *scopes):
    return auth_header(token_factory(roles=["analyst"], scopes=list(scopes)))


def test_pagination_and_scope(client, token_factory):
    auth = headers(token_factory, "source:telco")
    first = client.get("/api/v1/customers?page_size=1", headers=auth).json()
    second = client.get("/api/v1/customers?page_size=1&page=2", headers=auth).json()
    assert first["meta"]["total"] == second["meta"]["total"] == 3
    assert first["items"][0]["customer_key"] == "telco:0001"
    assert second["items"][0]["customer_key"] == "telco:0002"
    assert client.get("/api/v1/customers?source=kkbox", headers=auth).status_code == 403
    assert client.get("/api/v1/customers", headers=headers(token_factory)).status_code == 403


def test_search_literal_and_origin(client, token_factory):
    auth = headers(token_factory, "*")
    result = client.get("/api/v1/customers", params={"q": "0001", "origin": "observed"}, headers=auth).json()
    assert {item["source"] for item in result["items"]} == {"kkbox", "amex", "bank"}
    assert client.get("/api/v1/customers", params={"q": "%"}, headers=auth).json()["meta"]["total"] == 0


def test_detail_history_null_and_stale(client, token_factory):
    auth = headers(token_factory, "source:telco", "source:kkbox")
    detail = client.get("/api/v1/customers/telco:0001", headers=auth).json()
    scores = {metric["kind"]: metric for metric in detail["metrics"]}
    assert detail["history"]["status"] == "undated_snapshot"
    assert scores["revenue_clv"]["value"] == 120.5
    assert scores["revenue_clv"]["status"] == "stale"
    assert scores["survival_3m"]["value"] is None
    assert scores["survival_3m"]["reason"] == "different_publication"
    assert client.get("/api/v1/customers/telco:0002", headers=auth).json()["profile"]["monthly_charge"] is None
    assert client.get("/api/v1/customers/telco:zero", headers=auth).json()["profile"]["monthly_charge"] == 0
    kkbox = client.get("/api/v1/customers/kkbox:0001", headers=auth).json()
    assert kkbox["history"]["total"] == 5
    assert kkbox["metrics"][0]["explanations"]["shap_log_odds"] == {"usage": .5}
    assert client.get("/api/v1/customers/kkbox%3Awith%2Fslash", headers=auth).status_code == 200
    assert client.get("/api/v1/customers/0001", headers=auth).status_code == 422
    assert client.get("/api/v1/customers/telco:inconnu", headers=auth).status_code == 404
    assert client.get("/api/v1/customers/amex:0001", headers=auth).status_code == 403


def test_model_import_is_atomic(tmp_path, gold_fixture):
    path = tmp_path / "gold.duckdb"
    shutil.copyfile(gold_fixture, path)
    settings = Settings(gold_duckdb_path=str(path), environment="test")
    artifact = tmp_path / "scores.parquet"
    with duckdb.connect() as db:
        db.execute("""CREATE TABLE scores AS SELECT 'amex:0001' AS customer_key, 'observed' AS data_origin,
            'run1' AS model_version, TIMESTAMP '2018-03-01' AS prediction_at, .2 AS probability, 0 AS risk_class, .6 AS threshold, .1 AS shap_example""")
        db.execute(f"COPY scores TO '{artifact.as_posix()}' (FORMAT PARQUET)")
    with connect(settings, write=True) as db:
        assert publish_file(db, artifact, source="amex", batch="amex-r1", model="default") == 1
    with connect(settings) as db:
        assert db.one("SELECT value FROM app_read.model_metrics WHERE source='amex'")["value"] == .2
    with pytest.raises(ValueError):
        with connect(settings, write=True) as db:
            publish_file(db, artifact, source="kkbox", batch="kkbox-r1", model="churn")
    with connect(settings) as db:
        assert db.one("SELECT count(*) AS n FROM app_read.model_metrics WHERE source='kkbox'")["n"] == 2


@pytest.mark.skipif(not os.environ.get("TEST_APP_DATABASE_URL"), reason="TEST_APP_DATABASE_URL requis (base PostgreSQL jetable)")
def test_small_source_is_not_estimated_at_one_row(tmp_path):
    """À côté d'une grosse source, PostgreSQL doit prévoir le bon volume pour une petite : sinon son tableau de bord ne finit pas."""
    import psycopg
    from psycopg.rows import dict_row

    artifact, customers = tmp_path / "scores.parquet", 1000
    with duckdb.connect() as reader:
        reader.execute(f"""COPY (SELECT 'telco:' || i AS customer_key, 'synthetic' AS data_origin, 'run1' AS model_version,
            TIMESTAMP '2026-01-01' AS prediction_at, .2 AS probability, 0 AS risk_class FROM range({customers}) AS t(i))
            TO '{artifact.as_posix()}' (FORMAT PARQUET)""")
    with psycopg.connect(os.environ["TEST_APP_DATABASE_URL"], row_factory=dict_row) as connection:
        db = Database(connection, True)
        for schema in ("ingestion", "gold", "app_read"):
            db.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
            db.execute(f"CREATE SCHEMA {schema}")
        db.execute("CREATE TABLE ingestion.batches (source text, batch_id text, origin text, status text)")
        db.execute("INSERT INTO ingestion.batches VALUES ('telco', 'telco-r1', 'synthetic', 'succeeded')")
        db.execute("CREATE TABLE gold.gold_telco_customers AS SELECT 'telco:' || i AS customer_key, 'telco' AS _source, 'telco-r1' AS batch_id "
                   f"FROM generate_series(0, {customers - 1}) AS i")
        db.execute(SCHEMA)
        db.execute("""INSERT INTO app_read.model_metrics SELECT 'kkbox:' || i, 'kkbox', 'kkbox-r1', 'churn_probability', now(), .1, '0',
            'ratio', '30 jours', 'run1', 'observed', NULL, '{}' FROM generate_series(1, 300000) AS i""")
        assert publish_file(db, artifact, source="telco", batch="telco-r1", model="churn") == customers
        query, params = model_selection("telco", {"batch_id": "telco-r1", "data_origin": "synthetic"})
        scores = query.split("AND m.customer_key IN")[0]
        plan = db.one(f"EXPLAIN (FORMAT JSON) {scores}", params[:3])["QUERY PLAN"][0]["Plan"]
        assert db.one(f"SELECT count(*) AS n FROM ({query}) AS s", params)["n"] == customers
        connection.rollback()  # la base jetable sert à d'autres tests
    assert customers / 3 < plan["Plan Rows"] < customers * 3


def test_telco_churn_and_risk_value_are_published_with_their_own_horizon():
    common = {"customer_key": "telco:a", "data_origin": "synthetic", "prediction_at": "2026-01-01"}
    args = {"source": "telco", "batch": "r1", "origin": "synthetic"}
    churn = list(normalize({**common, "model_version": "v1", "probability": .7, "risk_class": 1}, model="churn", **args))
    assert [(row[3], row[5], row[8]) for row in churn] == [("churn_probability", .7, "trimestre observé")]
    segment = list(normalize({**common, "segment": "high_risk_high_value", "risk_value_rule_version": "risk_value_v2",
                              "model_version": "v1"}, model="risk_value", **args))
    assert [(row[3], row[6], row[8], row[9]) for row in segment] == [
        ("risk_value_segment", "high_risk_high_value", None, "risk_value_v2")]


def test_kkbox_survival_is_published_in_days_under_the_shared_kinds():
    row = {"customer_key": "kkbox:a", "data_origin": "observed", "model_version": "v1", "as_of": "2017-04-01",
           "survival_90d": .9, "survival_180d": .8, "survival_365d": None, "unavailable_reason": "horizon_beyond_follow_up"}
    rows = list(normalize(row, source="kkbox", batch="r1", origin="observed", model="survival"))
    assert [(item[3], item[5], item[8], item[11]) for item in rows] == [
        ("survival_3m", .9, "90 jours", None), ("survival_6m", .8, "180 jours", None),
        ("survival_12m", None, "365 jours", "horizon_beyond_follow_up")]


def test_strongest_contributions_come_from_one_column():
    """AmEx v2 publie ses 10 contributions les plus fortes dans ``shap_top`` ; les autres modèles gardent une colonne par variable."""
    args = {"source": "amex", "batch": "r1", "origin": "observed", "model": "default"}
    row = {"customer_key": "amex:a", "prediction_at": "2018-03-31", "data_origin": "observed", "model_version": "v2",
           "probability": .7, "risk_class": 1, "threshold": .4, "shap_base_log_odds": -1.0}
    top = {f"P_{number}_mean": (-1) ** number * number / 10 for number in range(1, 11)}
    extra = lambda values: json.loads(next(iter(normalize({**row, **values}, **args)))[-1])
    assert extra({"shap_top": json.dumps(top)})["shap_log_odds"] == top
    assert list(extra({"shap_top": json.dumps(top)})["shap_log_odds"])[0] == "P_10_mean"
    assert extra({"shap_P_2": .5, "shap_D_39": -.8, "shap_top": None})["shap_log_odds"] == {"D_39": -.8, "P_2": .5}


def test_undated_outputs_require_explicit_reference():
    row = {"customer_key": "telco:a", "data_origin": "synthetic", "model_version": "v1",
           "survival_3m": .9, "survival_6m": .7, "survival_12m": None}
    args = {"source":"telco", "batch":"r1", "origin":"synthetic", "model":"survival"}
    with pytest.raises(ValueError):
        list(normalize(row, **args))
    metrics = list(normalize(row, **args, fallback_date="2020-01-01"))
    assert metrics[-1][5] is None and metrics[-1][11] == "result_missing"


def test_gold_queries_use_t06_snake_case_columns():
    """L'import T06 renomme les colonnes avec snake() : un identifiant entre guillemets échouerait sur PostgreSQL,
    alors que DuckDB ignore la casse et ne le détecterait pas."""
    fragments = [*PROFILES.values(), *(str(part) for entries in HISTORY.values() for entry in entries for part in entry)]
    assert not [fragment for fragment in fragments if '"' in fragment]
