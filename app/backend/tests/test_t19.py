import inspect
import io
import shutil
import tokenize

from tests.conftest import auth_header
from app import dashboard_read
import duckdb
import pytest


def auth(token_factory, *scopes):
    return auth_header(token_factory(roles=["manager"], scopes=list(scopes)))


def indicators(source):
    return {item["indicator_id"]: item for item in source["indicators"]}


def test_dashboard_scopes_and_invalid_period(client, token_factory):
    token = auth(token_factory, "source:kkbox")
    assert client.get("/api/v1/dashboard").status_code == 401
    assert client.get("/api/v1/dashboard?source=amex", headers=token).status_code == 403
    assert client.get("/api/v1/dashboard", headers=auth(token_factory)).status_code == 403
    assert client.get("/api/v1/dashboard?start=2017-04-01&end=2017-03-01", headers=token).status_code == 422
    assert client.get("/api/v1/dashboard?start=2017-01-01", headers=token).status_code == 422
    response = client.get("/api/v1/dashboard", headers=token)
    assert response.status_code == 200, response.text
    assert [source["source"] for source in response.json()["sources"]] == ["kkbox"]


def test_reference_gold_totals_and_missing_values(client, token_factory, gold_fixture):
    response = client.get("/api/v1/dashboard", headers=auth(token_factory, "*"))
    assert response.status_code == 200, response.text
    sources = {source["source"]: source for source in response.json()["sources"]}
    with duckdb.connect(str(gold_fixture), read_only=True) as db:
        average, denominator = db.execute('SELECT avg(monthly_charge), count(monthly_charge) FROM gold.gold_telco_customers').fetchone()
        assert indicators(sources["telco"])["telco_average_monthly_charges"]["value"] == average == 25
        assert indicators(sources["telco"])["telco_average_monthly_charges"]["denominator"] == denominator == 2
        for source, table in [("kkbox", "gold_kkbox_transactions"), ("amex", "gold_amex_statements"), ("bank", "gold_bank_transactions")]:
            expected = db.execute(f"SELECT count(*) FROM gold.{table}").fetchone()[0]
            actual = sources[source]["activity"]
            assert actual["total"] == expected == sum(month["total"] for month in actual["months"])
    assert indicators(sources["amex"])["amex_default_rate"]["value"] == 1
    assert indicators(sources["amex"])["amex_late_payment_share"]["value"] is None
    assert indicators(sources["bank"])["bank_recency_days"]["value"] == 0
    assert sources["telco"]["data_origin"] == "synthetic"
    assert sources["bank"]["data_origin"] == "observed"
    assert sources["telco"]["activity"]["total"] is None
    assert len([i for s in sources.values() for i in s["indicators"]]) == 16


def test_comparison_by_period_and_horizons(client, token_factory):
    response = client.get("/api/v1/dashboard?source=kkbox&start=2017-03-01&end=2017-03-31", headers=auth(token_factory, "*"))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["previous_period"] == {"start": "2017-01-29", "end": "2017-02-28"}
    report = result["sources"][0]
    activity = report["activity"]
    assert activity["total"] == 1 and activity["previous_total"] == 1
    metrics = indicators(report)
    assert metrics["kkbox_active_days"]["value"] == 2 and metrics["kkbox_active_days"]["previous_value"] == 1
    assert metrics["kkbox_active_days"]["delta"] == 1
    assert metrics["kkbox_churn_rate"]["value"] is None
    assert metrics["kkbox_total_secs_30d"]["value"] is None  # couverture tronquée, aucune somme artificielle
    score = next(item for item in report["models"] if item["kind"] == "churn_probability")
    assert score["value"] == 0.8 and score["denominator"] == 1
    assert score["status"] == "stale" and score["horizon"] == "30 jours après expiration"
    clv = next(item for item in report["models"] if item["kind"] == "revenue_clv")
    assert clv["value"] is None and clv["denominator"] == 0


def test_empty_period_and_stale_batch(client, token_factory):
    response = client.get("/api/v1/dashboard?source=bank&start=2025-01-01&end=2025-01-31", headers=auth(token_factory, "*"))
    assert response.status_code == 200, response.text
    source = response.json()["sources"][0]
    assert source["activity"]["total"] is None
    assert indicators(source)["bank_recency_days"]["value"] is None
    telco = client.get("/api/v1/dashboard?source=telco", headers=auth(token_factory, "*" )).json()["sources"][0]
    assert all(metric["kind"] != "survival_3m" for metric in telco["models"])


def test_dashboard_queries_use_t06_snake_case_columns():
    """L'import T06 renomme les colonnes avec snake() : un identifiant entre guillemets échouerait sur PostgreSQL,
    alors que DuckDB ignore la casse et ne le détecterait pas."""
    source = inspect.getsource(dashboard_read)
    literals = []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.FSTRING_MIDDLE:
            literals.append(token.string)
        elif token.type == tokenize.STRING:
            body = token.string.lstrip("rRbBuUfF")
            quotes = 3 if body[:3] in ('"""', "'''") else 1
            literals.append(body[quotes:-quotes])
    assert not [literal for literal in literals if '"' in literal]


def test_stored_values_match_live_values_and_follow_publications(client, token_factory, gold_fixture, monkeypatch, tmp_path):
    """Les valeurs enregistrées donnent la même réponse que le calcul, et disparaissent quand les scores changent."""
    from app.core.config import get_settings
    from app.gold import connect
    from app.model_metrics import publish_file

    copy = tmp_path / gold_fixture.name  # la base partagée par les autres tests reste intacte
    shutil.copy(gold_fixture, copy)
    monkeypatch.setenv("GOLD_DUCKDB_PATH", str(copy))
    get_settings.cache_clear()
    token = auth(token_factory, "*")
    live = client.get("/api/v1/dashboard?source=kkbox", headers=token).json()
    assert live["sources"][0]["models"] and live["sources"][0]["activity"]["total"]
    with connect(get_settings(), write=True) as db:
        batch = dashboard_read.store(db, "kkbox")
    assert client.get("/api/v1/dashboard?source=kkbox", headers=token).json() == live
    with connect(get_settings(), write=True) as db:
        db.execute("UPDATE app_read.dashboard_values SET payload=replace(payload, '0.8', '0.123')")
    altered = client.get("/api/v1/dashboard?source=kkbox", headers=token).json()
    assert altered != live  # preuve que la table est bien lue
    period = "&start=2017-03-01&end=2017-03-31"  # une période est toujours calculée
    values = client.get(f"/api/v1/dashboard?source=kkbox{period}", headers=token).json()["sources"][0]["models"]
    assert next(item["value"] for item in values if item["kind"] == "churn_probability") == 0.8
    scores = tmp_path / "churn.parquet"
    with duckdb.connect() as db:
        db.execute(f"""COPY (SELECT 'kkbox:absent' AS customer_key, 'observed' AS data_origin, TIMESTAMPTZ '2017-04-01' AS prediction_at,
            'v2' AS model_version, 0.5 AS probability) TO '{scores}' (FORMAT parquet)""")
    with connect(get_settings(), write=True) as db:
        publish_file(db, scores, source="kkbox", batch=batch, model="churn")
        assert db.one("SELECT count(*) AS n FROM app_read.dashboard_values")["n"] == 0
    get_settings.cache_clear()


@pytest.mark.parametrize("large", ["kkbox", "bank", "amex"])
def test_period_is_refused_at_once_on_a_large_batch(client, token_factory, gold_fixture, monkeypatch, tmp_path, large):
    """Au-delà du volume accepté, la source répond un motif sans calcul ; les autres ne changent pas."""
    from app.core.config import get_settings

    copy = tmp_path / gold_fixture.name
    shutil.copy(gold_fixture, copy)
    monkeypatch.setenv("GOLD_DUCKDB_PATH", str(copy))
    monkeypatch.setenv("APP_DUCKDB_PATH", str(tmp_path / "app.duckdb"))
    get_settings.cache_clear()
    token, url = auth(token_factory, "*"), "/api/v1/dashboard?start=2017-03-01&end=2017-03-31"
    whole = client.get("/api/v1/dashboard", headers=token).json()
    before = {item["source"]: item for item in client.get(url, headers=token).json()["sources"]}
    with duckdb.connect(str(copy)) as db:
        db.execute("UPDATE ingestion.batches SET rows_loaded=? WHERE source=?", [dashboard_read.PERIOD_MAX_ROWS + 1, large])
    computed, compute = [], dashboard_read.compute
    monkeypatch.setattr(dashboard_read, "compute", lambda db, source, *rest: computed.append(source) or compute(db, source, *rest))
    after = {item["source"]: item for item in client.get(url, headers=token).json()["sources"]}
    refused = after.pop(large)
    assert refused["reason"] == "period_unavailable" and refused["batch_id"] == f"{large}-r1"
    assert refused["indicators"] == [] and refused["models"] == [] and refused["activity"] is None
    assert large not in computed and after == {source: item for source, item in before.items() if source != large}
    assert client.get("/api/v1/dashboard", headers=token).json() == whole  # sans période, rien ne change
    export = client.post("/api/v1/exports", headers={**token, "Idempotency-Key": "key-period-kkbox"},
        json={"resource": "indicators", "format": "csv", "filters": {"start": "2017-03-01", "end": "2017-03-31"}})
    assert export.status_code == 422 and export.json()["error"]["code"] == "period_unavailable"
    get_settings.cache_clear()
