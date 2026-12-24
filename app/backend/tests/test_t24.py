"""T24 - Alertes internes et exports filtres : regles, perimetre, idempotence et audit."""

import csv
import hashlib
import io
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app import alerts_read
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
