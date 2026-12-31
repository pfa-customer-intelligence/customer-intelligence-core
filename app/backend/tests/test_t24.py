"""T24 - Alertes internes et exports filtres : regles, perimetre, idempotence et audit."""

import csv
import hashlib
import io
import json
import os
import shutil
import threading
from datetime import timedelta
from types import SimpleNamespace

import duckdb
import pytest

from app import alerts_read
from app import exports as export_store
from app.agents.retention import campaign as campaign_store
from app.agents.retention.decision import decide, ensure_ticket, set_budget_cap
from app.appdb import connect_app, ensure_schema, now
from app.core.config import Settings, get_settings
from tests.conftest import auth_header
from tests.test_t21 import ScriptedLLM, run_demo


@pytest.fixture()
def settings(tmp_path, gold_fixture):
    return Settings(environment="test", gold_duckdb_path=str(gold_fixture),
                    app_duckdb_path=str(tmp_path / "app.duckdb"))


@pytest.fixture()
def api(client, monkeypatch, settings):
    monkeypatch.setenv("APP_DUCKDB_PATH", settings.app_duckdb_path)
    get_settings.cache_clear()
    run_demo(settings, ScriptedLLM())
    return client


def headers(token_factory, *, role="analyst", scopes=("*",), sub="t24-user"):
    return auth_header(token_factory(roles=[role], scopes=list(scopes), sub=sub))


EXPORT_URL = "/api/v1/exports"


def test_alert_rules_are_versioned_and_access_is_scoped(client, token_factory):
    assert client.get("/api/v1/alerts").status_code == 401
    assert client.get("/api/v1/alerts/rules").status_code == 401
    no_scope = client.get("/api/v1/alerts", headers=headers(token_factory, scopes=[]))
    assert no_scope.status_code == 403 and no_scope.json()["error"]["code"] == "forbidden_scope"
    forbidden = client.get("/api/v1/alerts", params={"source": "telco"},
                           headers=headers(token_factory, scopes=["source:kkbox"]))
    assert forbidden.status_code == 403 and forbidden.json()["error"]["code"] == "forbidden_scope"

    rules = client.get("/api/v1/alerts/rules", headers=headers(token_factory))
    assert rules.status_code == 200
    body = rules.json()
    assert body["rule_version"] == "alerts_rules_v1"
    assert body["rule_fingerprint"] == alerts_read.RULES_FINGERPRINT
    assert len(body["rule_fingerprint"]) == 64
    assert {item["rule_id"] for item in body["rules"]} == {
        "publication_missing", "publication_stale", "ticket_overdue", "proposal_not_ready",
        "proposal_pending_stale", "budget_cap_exceeded", "campaign_budget_exceeded",
        "campaign_expired_active",
    }
    assert all(item["severity"] in alerts_read.SEVERITIES for item in body["rules"])

    assert client.get("/api/v1/alerts", params={"source": "inconnue"},
                      headers=headers(token_factory)).status_code == 422
    assert client.get("/api/v1/alerts", params={"severity": "critique"},
                      headers=headers(token_factory)).status_code == 422
    unknown_rule = client.get("/api/v1/alerts", params={"rule": "inconnue"},
                              headers=headers(token_factory))
    assert unknown_rule.status_code == 422 and unknown_rule.json()["error"]["code"] == "invalid_rule"


def test_publication_alert_rules_missing_and_stale(monkeypatch):
    settings = SimpleNamespace(freshness_days=30)
    monkeypatch.setattr(alerts_read, "publications", lambda _db, _sources: {})
    missing = alerts_read.publication_alerts(None, ["telco"], settings)
    assert [item["rule_id"] for item in missing] == ["publication_missing"]
    assert missing[0]["severity"] == "haute" and missing[0]["resource_id"] == "telco"
    assert missing[0]["rule_version"] == alerts_read.RULE_VERSION
    assert len(missing[0]["alert_id"]) == 64

    old = now() - timedelta(days=40)
    stale_publication = {"telco": {"source": "telco", "batch_id": "batch-old", "published_at": old,
                                   "data_origin": "observed"}}
    monkeypatch.setattr(alerts_read, "publications", lambda _db, _sources: stale_publication)
    stale = alerts_read.publication_alerts(None, ["telco"], settings)
    assert [item["rule_id"] for item in stale] == ["publication_stale"]
    assert stale[0]["details"]["batch_id"] == "batch-old"
    assert stale[0]["details"]["freshness_days"] == 30 and "30" in stale[0]["message"]

    fresh = {"telco": {"source": "telco", "batch_id": "batch-new", "published_at": now(),
                       "data_origin": "observed"}}
    monkeypatch.setattr(alerts_read, "publications", lambda _db, _sources: fresh)
    assert alerts_read.publication_alerts(None, ["telco"], settings) == []


def test_alerts_computed_from_persistent_states_and_filtered(api, settings, token_factory):
    with connect_app(settings) as db:
        rows = db.rows("SELECT * FROM retention.proposals WHERE source='telco' ORDER BY customer_key")
        available = [row for row in rows if row["status"] == "en_attente"]
        assert len(available) >= 4
        p_ready, p_pending, p_approve = available[:3]
        p_campaign = next(row for row in available[3:]
                          if json.loads(row["scores"]).get("segment") == "high_risk_high_value")

        db.execute("UPDATE retention.proposals SET status='preparee', status_reason='text_missing', "
                   "updated_at=? WHERE proposal_id=?", (now(), p_ready["proposal_id"]))
        db.execute("UPDATE retention.proposals SET status='en_attente', updated_at=? WHERE proposal_id=?",
                   (now() - timedelta(days=8), p_pending["proposal_id"]))

        set_budget_cap(db, "telco", 1000.0, "manager-1")
        decided = decide(db, p_approve["proposal_id"], decision="approuvee",
                         expected_version=p_approve["proposal_version"], actor="manager-1")
        assert decided["decision"] == "approved"
        ticket = ensure_ticket(db, p_approve["proposal_id"], actor="manager-1")
        db.execute("UPDATE retention.tickets SET due_at=? WHERE ticket_id=?",
                   (now() - timedelta(days=2), ticket["ticket_id"]))

        starts, ends = now() - timedelta(hours=1), now() + timedelta(days=2)
        campaign = campaign_store.create_campaign(
            db, name="Campagne alerte", source="telco", segment="high_risk_high_value",
            budget_amount=1000.0, actor="manager-1", starts_at=starts, ends_at=ends)
        campaign_store.attach_campaign(db, p_campaign["proposal_id"], campaign["campaign_id"], "manager-1")
        campaign_store.update_campaign(db, campaign["campaign_id"], actor="manager-1", status="active")
        campaign_decided = decide(db, p_campaign["proposal_id"], decision="approuvee",
                                  expected_version=p_campaign["proposal_version"], actor="manager-1")
        assert campaign_decided["decision"] == "approved"
        # Etats persistants incoherents qu'une baisse API refuserait : detectes par les regles.
        db.execute("UPDATE retention.budget_caps SET cap_amount=0, updated_at=? WHERE source='telco'",
                   (now(),))
        db.execute("UPDATE retention.campaigns SET budget_amount=0, ends_at=?, updated_at=? "
                   "WHERE campaign_id=?",
                   (now() - timedelta(days=1), now(), campaign["campaign_id"]))

    telco = headers(token_factory, scopes=["*"], sub="analyst-t24")
    response = api.get("/api/v1/alerts", params={"source": "telco", "page_size": 200}, headers=telco)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["meta"]["rule_version"] == "alerts_rules_v1"
    assert body["meta"]["rule_fingerprint"] == alerts_read.RULES_FINGERPRINT
    assert body["meta"]["sources"] == ["telco"]
    by_rule = {}
    for alert in body["items"]:
        by_rule.setdefault(alert["rule_id"], []).append(alert)
        assert alert["source"] == "telco" and alert["status"] == "active"
        assert alert["rule_version"] == "alerts_rules_v1"
        assert alert["rule_fingerprint"] == alerts_read.RULES_FINGERPRINT
    expected = {"ticket_overdue", "proposal_not_ready", "proposal_pending_stale",
                "campaign_budget_exceeded", "campaign_expired_active", "budget_cap_exceeded"}
    assert expected <= set(by_rule)
    assert by_rule["ticket_overdue"][0]["resource_id"] == ticket["ticket_id"]
    assert by_rule["proposal_not_ready"][0]["resource_id"] == p_ready["proposal_id"]
    assert by_rule["proposal_pending_stale"][0]["details"]["waiting_days"] >= 8
    assert by_rule["budget_cap_exceeded"][0]["details"]["cap_amount"] == 0.0
    assert by_rule["campaign_budget_exceeded"][0]["details"]["engaged"] > 0
    assert by_rule["campaign_expired_active"][0]["resource_id"] == campaign["campaign_id"]
    ranks = [alerts_read.SEVERITY_RANK[item["severity"]] for item in body["items"]]
    assert ranks == sorted(ranks)

    only_rule = api.get("/api/v1/alerts", params={"source": "telco", "rule": "ticket_overdue"},
                        headers=telco).json()
    assert only_rule["items"] and all(item["rule_id"] == "ticket_overdue" for item in only_rule["items"])
    high = api.get("/api/v1/alerts", params={"source": "telco", "severity": "haute"},
                   headers=telco).json()
    assert high["items"] and all(item["severity"] == "haute" for item in high["items"])
    paged = api.get("/api/v1/alerts", params={"source": "telco", "page": 2, "page_size": 2},
                    headers=telco).json()
    assert len(paged["items"]) == 2 and paged["meta"]["total"] == len(body["items"])

    kkbox = headers(token_factory, scopes=["source:kkbox"], sub="analyst-kkbox-t24")
    other = api.get("/api/v1/alerts", headers=kkbox)
    assert other.status_code == 200 and other.json()["meta"]["sources"] == ["kkbox"]
    assert all(item["source"] == "kkbox" for item in other.json()["items"])
    assert api.get("/api/v1/alerts", params={"source": "telco"}, headers=kkbox).status_code == 403


def test_exports_are_scoped_idempotent_and_downloadable(api, settings, token_factory):
    analyst = headers(token_factory, scopes=["source:kkbox"], sub="analyst-kkbox")
    assert api.post(EXPORT_URL, json={"resource": "customers"},
                    headers={"Idempotency-Key": "key-valid-0001"}).status_code == 401
    missing_key = api.post(EXPORT_URL, json={"resource": "customers"}, headers=analyst)
    assert missing_key.status_code == 422 and missing_key.json()["error"]["code"] == "invalid_idempotency_key"
    short_key = api.post(EXPORT_URL, json={"resource": "customers"},
                         headers={**analyst, "Idempotency-Key": "court"})
    assert short_key.status_code == 422 and short_key.json()["error"]["code"] == "invalid_idempotency_key"

    def post(body, key, actor=analyst):
        return api.post(EXPORT_URL, json=body, headers={**actor, "Idempotency-Key": key})

    forbidden = post({"resource": "customers", "format": "json", "filters": {"source": "telco"}},
                     "key-forbidden-01")
    assert forbidden.status_code == 403 and forbidden.json()["error"]["code"] == "forbidden_scope"
    invalid_filters = post({"resource": "customers", "filters": {"inconnu": 1}}, "key-invalid-f01")
    assert invalid_filters.status_code == 422
    assert invalid_filters.json()["error"]["code"] == "invalid_filters"
    assert post({"resource": "customers", "format": "xlsx"}, "key-invalid-f-02").status_code == 422
    assert post({"resource": "clients"}, "key-invalid-f-03").status_code == 422

    body = {"resource": "customers", "format": "json", "filters": {"q": "with/"}}
    created = post(body, "key-customers-1")
    assert created.status_code == 201, created.text
    meta = created.json()
    assert meta["replayed"] is False and meta["sources"] == ["kkbox"]
    assert meta["resource"] == "customers" and meta["format"] == "json"
    assert meta["filters"] == {"q": "with/"} and meta["row_count"] == 1
    assert meta["columns"] == ["customer_key", "source", "batch_id", "data_origin", "published_at", "status"]
    assert meta["download_url"] == f"/api/v1/exports/{meta['export_id']}/download"
    assert created.headers["location"] == meta["download_url"]
    assert created.headers["idempotent-replayed"] == "false"
    assert len(meta["sha256"]) == 64

    download = api.get(meta["download_url"], headers=analyst)
    assert download.status_code == 200
    assert download.headers["content-type"].startswith("application/json")
    assert download.headers["x-content-type-options"] == "nosniff"
    assert download.headers["cache-control"] == "no-store"
    assert download.headers["content-disposition"].startswith("attachment; filename=\"export-customers-")
    assert hashlib.sha256(download.content).hexdigest() == meta["sha256"]
    rows = download.json()
    assert len(rows) == 1 and rows[0]["customer_key"] == "kkbox:with/slash"
    assert rows[0]["source"] == "kkbox" and rows[0]["data_origin"] == "observed"
    assert rows[0]["status"] in {"available", "stale"}

    replayed = post(body, "key-customers-1")
    assert replayed.status_code == 200
    assert replayed.headers["idempotent-replayed"] == "true"
    assert replayed.json()["replayed"] is True
    assert replayed.json()["export_id"] == meta["export_id"]
    assert replayed.json()["sha256"] == meta["sha256"]

    conflict_format = post({**body, "format": "csv"}, "key-customers-1")
    assert conflict_format.status_code == 409 and conflict_format.json()["error"]["code"] == "idempotency_conflict"
    conflict_filter = post({**body, "filters": {"q": "0001"}}, "key-customers-1")
    assert conflict_filter.status_code == 409
    other_actor = headers(token_factory, scopes=["*"], sub="other-t24")
    conflict_actor = post(body, "key-customers-1", actor=other_actor)
    assert conflict_actor.status_code == 409 and conflict_actor.json()["error"]["code"] == "idempotency_conflict"

    assert api.get(meta["download_url"], headers=other_actor).status_code == 404
    narrowed = headers(token_factory, scopes=["source:telco"], sub="analyst-kkbox")
    assert api.get(meta["download_url"], headers=narrowed).status_code == 404
    assert api.get("/api/v1/exports", headers=analyst).json()["meta"]["total"] == 1
    assert api.get("/api/v1/exports", headers=other_actor).json()["meta"]["total"] == 0
    with connect_app(settings) as db:
        assert db.one("SELECT count(*) AS n FROM ops.exports")["n"] == 1
        created_events = db.rows("SELECT event_type FROM ops.audit_events WHERE export_id=? "
                                 "ORDER BY created_at, event_id", (meta["export_id"],))
        assert [row["event_type"] for row in created_events] == ["export_created", "export_downloaded"]
        stored = db.one("SELECT content, sha256 FROM ops.exports WHERE export_id=?", (meta["export_id"],))
        assert hashlib.sha256(stored["content"].encode("utf-8")).hexdigest() == stored["sha256"]


def test_proposals_and_indicators_exports_match_filters(api, settings, token_factory):
    manager = headers(token_factory, role="manager", scopes=["*"], sub="manager-t24")

    def post(body, key):
        return api.post(EXPORT_URL, json=body, headers={**manager, "Idempotency-Key": key})

    proposals = post({"resource": "proposals", "format": "csv", "filters": {"source": "telco"}},
                     "key-proposals-1")
    assert proposals.status_code == 201, proposals.text
    meta = proposals.json()
    with connect_app(settings) as db:
        expected_count = db.one("SELECT count(*) AS n FROM retention.proposals WHERE source='telco'")["n"]
        chosen_status = db.one("SELECT status FROM retention.proposals WHERE source='telco' "
                               "ORDER BY customer_key LIMIT 1")["status"]
        status_count = db.one("SELECT count(*) AS n FROM retention.proposals WHERE source='telco' "
                              "AND status=?", (chosen_status,))["n"]
    assert meta["row_count"] == expected_count and meta["sources"] == ["telco"]
    download = api.get(meta["download_url"], headers=manager)
    assert download.status_code == 200
    assert download.headers["content-type"].startswith("text/csv")
    assert "\r\n" not in download.text
    rows = list(csv.DictReader(io.StringIO(download.text)))
    assert len(rows) == expected_count
    assert list(rows[0].keys()) == [
        "proposal_id", "proposal_version", "status", "status_reason", "customer_key", "source",
        "offer_id", "offer_label", "cost", "amount_unit", "rank_score", "is_simulated", "run_id",
        "created_at", "updated_at",
    ]
    assert all(row["source"] == "telco" for row in rows)
    assert all(row["is_simulated"] in {"true", "false"} for row in rows)

    filtered = post({"resource": "proposals", "format": "json", "filters": {"source": "telco",
                                                                          "status": chosen_status}},
                    "key-proposals-2")
    assert filtered.status_code == 201
    filtered_rows = api.get(filtered.json()["download_url"], headers=manager).json()
    assert len(filtered_rows) == filtered.json()["row_count"] == status_count
    assert all(row["status"] == chosen_status and row["source"] == "telco" for row in filtered_rows)
    assert post({"resource": "proposals", "filters": {"status": "inconnu"}},
                "key-proposals-3").status_code == 422

    indicators = post({"resource": "indicators", "format": "json", "filters": {
        "source": "kkbox", "start": "2017-03-01", "end": "2017-03-31"}}, "key-indicators-1")
    assert indicators.status_code == 201, indicators.text
    ind_meta = indicators.json()
    ind_rows = api.get(ind_meta["download_url"], headers=manager).json()
    assert len(ind_rows) == ind_meta["row_count"] and ind_rows
    assert ind_meta["filters"] == {"source": "kkbox", "start": "2017-03-01", "end": "2017-03-31"}
    assert all(row["source"] == "kkbox" for row in ind_rows)
    assert list(ind_rows[0].keys()) == [
        "source", "batch_id", "data_origin", "published_at", "publication_status", "indicator_id",
        "title", "definition", "unit", "grain", "value", "denominator", "basis", "status",
        "reference_start", "reference_end", "horizon", "previous_value", "previous_denominator",
        "delta", "reason",
    ]
    active_days = next(row for row in ind_rows if row["indicator_id"] == "kkbox_active_days")
    assert active_days["value"] == 2 and active_days["previous_value"] == 1 and active_days["delta"] == 1
    churn = next(row for row in ind_rows if row["indicator_id"] == "kkbox_churn_rate")
    assert churn["value"] is None and churn["status"] == "unavailable"

    for index, filters in enumerate([
        {"start": "2017-03-01"},
        {"start": "2017-03-31", "end": "2017-03-01"},
        {"start": "2017-02-30", "end": "2017-03-01"},
        {"start": "1800-01-01", "end": "2017-03-01"},
        {"start": "2017-03-01", "end": "2017-03-31", "extra": "x"},
    ]):
        response = post({"resource": "indicators", "filters": filters}, f"key-indicators-bad-{index}")
        assert response.status_code == 422 and response.json()["error"]["code"] == "invalid_filters"


def test_audit_is_admin_only_and_schema_is_idempotent(api, settings, token_factory):
    analyst = headers(token_factory, scopes=["*"], sub="analyst-audit")
    body = {"resource": "customers", "format": "json", "filters": {"source": "kkbox"}}
    created = api.post(EXPORT_URL, json=body, headers={**analyst, "Idempotency-Key": "key-audit-0001"})
    assert created.status_code == 201
    export_id = created.json()["export_id"]
    assert api.get(created.json()["download_url"], headers=analyst).status_code == 200

    audit_url = "/api/v1/exports/audit"
    assert api.get(audit_url).status_code == 401
    for role in ("analyst", "manager"):
        denied = api.get(audit_url, headers=headers(token_factory, role=role, sub=f"{role}-audit"))
        assert denied.status_code == 403 and denied.json()["error"]["code"] == "forbidden_role"
    admin = headers(token_factory, role="admin", sub="admin-audit")
    audit = api.get(audit_url, params={"export_id": export_id}, headers=admin)
    assert audit.status_code == 200, audit.text
    payload = audit.json()
    assert payload["meta"]["total"] == 2
    assert [item["event_type"] for item in payload["items"]] == ["export_downloaded", "export_created"]
    created_event, downloaded_event = payload["items"][1], payload["items"][0]
    assert created_event["actor"] == "analyst-audit"
    assert created_event["sources"] == ["kkbox"]
    assert created_event["detail"]["resource"] == "customers"
    assert created_event["detail"]["filters"] == {"source": "kkbox"}
    assert created_event["detail"]["row_count"] == 2
    assert downloaded_event["detail"]["sha256"] == created.json()["sha256"]
    assert "content" not in json.dumps(payload)

    only_download = api.get(audit_url, params={"event_type": "export_downloaded"}, headers=admin).json()
    assert only_download["items"] and all(item["event_type"] == "export_downloaded"
                                         for item in only_download["items"])
    assert api.get(audit_url, params={"export_id": "inconnu"}, headers=admin).json()["meta"]["total"] == 0

    conflict = api.post(EXPORT_URL, json={**body, "format": "json", "filters": {"source": "telco"}},
                        headers={**analyst, "Idempotency-Key": "key-audit-0001"})
    assert conflict.status_code == 409
    assert api.get(audit_url, params={"export_id": export_id}, headers=admin).json()["meta"]["total"] == 2

    with connect_app(settings) as db:
        ensure_schema(db, settings.app_duckdb_path)
        ensure_schema(db, settings.app_duckdb_path)
        assert db.has_relation("ops", "exports") and db.has_relation("ops", "audit_events")
        with pytest.raises(PermissionError):
            db.execute("SELECT count(*) FROM gold.gold_telco_customers")


def concurrent_posts(client, monkeypatch, bodies, actor, key):
    """Envoie les requêtes en même temps : toutes constatent la clé libre avant la première insertion."""
    barrier, local = threading.Barrier(len(bodies), timeout=20), threading.local()
    read_key = export_store._existing_by_key

    def synchronized(db, value):
        row = read_key(db, value)
        local.calls = getattr(local, "calls", 0) + 1
        if local.calls == 2:  # lecture faite dans la transaction d'écriture
            barrier.wait()
        return row

    monkeypatch.setattr(export_store, "_existing_by_key", synchronized)
    responses = [None] * len(bodies)

    def send(index):
        responses[index] = client.post(EXPORT_URL, json=bodies[index],
                                       headers={**actor, "Idempotency-Key": key})

    threads = [threading.Thread(target=send, args=(index,)) for index in range(len(bodies))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    monkeypatch.setattr(export_store, "_existing_by_key", read_key)
    return responses


@pytest.fixture(params=["duckdb", "postgres"])
def concurrent_settings(request, client, monkeypatch, settings):
    if request.param == "postgres":
        url = os.environ.get("TEST_APP_DATABASE_URL")
        if not url:
            pytest.skip("TEST_APP_DATABASE_URL requis (base PostgreSQL jetable)")
        settings = Settings(environment="test", gold_duckdb_path=settings.gold_duckdb_path,
                            app_database_url=url)
        monkeypatch.setenv("APP_DATABASE_URL", url)
        with connect_app(settings) as db:
            db.execute("TRUNCATE ops.exports, ops.audit_events")
    else:
        monkeypatch.setenv("APP_DUCKDB_PATH", settings.app_duckdb_path)
    get_settings.cache_clear()
    return settings


def test_concurrent_identical_exports_create_a_single_export(client, monkeypatch, concurrent_settings,
                                                             token_factory):
    actor = headers(token_factory, sub="concurrent-t24")
    body = {"resource": "customers", "format": "csv", "filters": {"source": "telco"}}
    responses = concurrent_posts(client, monkeypatch, [body] * 5, actor, "key-concurrent-same")
    assert sorted(item.status_code for item in responses) == [200, 200, 200, 200, 201], [
        item.text for item in responses]
    assert len({item.json()["export_id"] for item in responses}) == 1
    assert len({item.json()["sha256"] for item in responses}) == 1
    assert all(item.json()["replayed"] is (item.status_code == 200) for item in responses)
    with connect_app(concurrent_settings) as db:
        assert db.one("SELECT count(*) AS n FROM ops.exports")["n"] == 1
        events = db.rows("SELECT event_type, export_id FROM ops.audit_events")
    assert events == [{"event_type": "export_created", "export_id": responses[0].json()["export_id"]}]


def test_loser_waits_for_the_winning_export(client, monkeypatch, concurrent_settings, token_factory):
    """Un doublon refusé juste avant que la ligne du gagnant soit visible : rejeu, jamais 503."""
    actor = {**headers(token_factory, sub="concurrent-t24"), "Idempotency-Key": "key-late-visible"}
    body = {"resource": "customers", "format": "csv", "filters": {"source": "telco"}}
    created = client.post(EXPORT_URL, json=body, headers=actor)
    read_key, calls = export_store._existing_by_key, []

    def late(db, value):
        calls.append(value)
        return read_key(db, value) if len(calls) > 4 else None  # deux lectures avant l'insertion, deux après le conflit

    monkeypatch.setattr(export_store, "_existing_by_key", late)
    replayed = client.post(EXPORT_URL, json=body, headers=actor)
    assert (created.status_code, replayed.status_code, len(calls)) == (201, 200, 5), replayed.text
    assert replayed.json()["export_id"] == created.json()["export_id"] and replayed.json()["replayed"] is True


def test_concurrent_different_exports_with_same_key_conflict(client, monkeypatch, concurrent_settings,
                                                             token_factory):
    actor = headers(token_factory, sub="concurrent-t24")
    bodies = [{"resource": "customers", "format": fmt, "filters": {"source": "telco"}}
              for fmt in ("csv", "json")]
    responses = concurrent_posts(client, monkeypatch, bodies, actor, "key-concurrent-diff")
    assert sorted(item.status_code for item in responses) == [201, 409], [item.text for item in responses]
    created, refused = sorted(responses, key=lambda item: item.status_code)
    assert refused.json()["error"]["code"] == "idempotency_conflict"
    with connect_app(concurrent_settings) as db:
        assert [row["export_id"] for row in db.rows("SELECT export_id FROM ops.exports")] == [
            created.json()["export_id"]]
        assert db.one("SELECT count(*) AS n FROM ops.audit_events")["n"] == 1


def test_large_customer_export_matches_t18_screen(client, monkeypatch, tmp_path, settings, gold_fixture,
                                                  token_factory):
    gold = tmp_path / "large.duckdb"
    shutil.copyfile(gold_fixture, gold)
    with duckdb.connect(str(gold)) as db:
        # Insertion en ordre inverse : l'ordre du fichier doit venir du tri, pas du stockage.
        db.execute("""INSERT INTO gold.gold_telco_customers (customer_key, batch_id, _source, _row_number)
            SELECT 'telco:big_' || lpad(CAST(450 - i AS varchar), 4, '0'), 'telco-r1', 'telco', 100 + i
            FROM range(450) AS numbers(i)""")
        db.execute("""INSERT INTO gold.gold_amex_labels (customer_key, batch_id, _source, _row_number)
            SELECT 'amex:big_' || lpad(CAST(250 - i AS varchar), 4, '0'), 'amex-r1', 'amex', 100 + i
            FROM range(250) AS numbers(i)""")
        db.execute("""INSERT INTO gold.gold_telco_customers (customer_key, batch_id, _source, _row_number)
            VALUES ('telco:big_ancien', 'telco-r0', 'telco', 999)""")
    monkeypatch.setenv("GOLD_DUCKDB_PATH", str(gold))
    monkeypatch.setenv("APP_DUCKDB_PATH", settings.app_duckdb_path)
    get_settings.cache_clear()
    actor = headers(token_factory, sub="large-t24")

    cases = [({}, 707), ({"source": "telco"}, 453), ({"q": "BIG_"}, 700), ({"q": "big%"}, 0),
             ({"origin": "observed"}, 254), ({"origin": "synthetic", "q": "big_"}, 450)]
    for index, (filters, expected) in enumerate(cases):
        screen, page = [], 1
        while True:
            result = client.get("/api/v1/customers", params={**filters, "page": page, "page_size": 100},
                                headers=actor).json()
            screen.extend(result["items"])
            if not result["items"] or len(screen) >= result["meta"]["total"]:
                break
            page += 1
        created = client.post(EXPORT_URL, json={"resource": "customers", "format": "json", "filters": filters},
                              headers={**actor, "Idempotency-Key": f"key-large-{index}"})
        assert created.status_code == 201, created.text
        rows = client.get(created.json()["download_url"], headers=actor).json()
        assert created.json()["row_count"] == len(rows) == len(screen) == expected
        assert len({(row["source"], row["customer_key"]) for row in rows}) == expected
        for column in ("customer_key", "source", "batch_id", "data_origin", "status"):
            assert [row[column] for row in rows] == [row[column] for row in screen]
        assert all(row["customer_key"] != "telco:big_ancien" for row in rows)
