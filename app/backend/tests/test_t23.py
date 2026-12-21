"""T23 - Gestion des campagnes : creation, ciblage, budget et suivi.

Les propositions restent preparees par T21 et decidees par T22 ; la campagne ne
contourne aucun controle individuel. Aucun contact client reel n'est effectue.
"""

import json
from datetime import timedelta

import pytest

from app.agents.retention import campaign as campaign_store
from app.agents.retention.decision import DecisionError, decide, set_budget_cap
from app.appdb import connect_app, now
from app.core.config import get_settings
from tests.conftest import auth_header
from tests.test_t21 import ScriptedLLM, run_demo


@pytest.fixture()
def settings(tmp_path, gold_fixture):
    from app.core.config import Settings
    return Settings(environment="test", gold_duckdb_path=str(gold_fixture),
                    app_duckdb_path=str(tmp_path / "app.duckdb"))


@pytest.fixture()
def prepared(settings):
    run_demo(settings, ScriptedLLM())
    return settings


@pytest.fixture()
def api(client, monkeypatch, settings):
    monkeypatch.setenv("APP_DUCKDB_PATH", settings.app_duckdb_path)
    get_settings.cache_clear()
    run_demo(settings, ScriptedLLM())
    return client


def manager(token_factory, **kwargs):
    return auth_header(token_factory(roles=["manager"], scopes=["*"], **kwargs))


def analyst(token_factory, **kwargs):
    return auth_header(token_factory(roles=["analyst"], scopes=["*"], **kwargs))


def first_proposal(settings, customer="telco:0001"):
    with connect_app(settings) as db:
        return db.one("SELECT * FROM retention.proposals WHERE customer_key=?", (customer,))


def create_demo_campaign(db, **overrides):
    payload = {"name": "Campagne fidélité", "source": "telco", "segment": "high_risk_high_value",
               "budget_amount": 20.0, "actor": "manager-1"}
    payload.update(overrides)
    return campaign_store.create_campaign(db, **payload)


def test_campaign_creation_is_scoped_and_validated(prepared, api, token_factory):
    assert api.get("/api/v1/campaigns", headers=analyst(token_factory)).status_code == 403
    response = api.post("/api/v1/campaigns", json={
        "name": "Campagne test", "source": "amex", "segment": "x", "budget_amount": 10},
        headers=manager(token_factory))
    assert response.status_code == 422
    invalid_segment = api.post("/api/v1/campaigns", json={
        "name": "Segment invalide", "source": "telco", "segment": "frequent", "budget_amount": 10},
        headers=manager(token_factory))
    assert invalid_segment.status_code == 422
    assert invalid_segment.json()["error"]["code"] == "invalid_segment"
    naive_period = api.post("/api/v1/campaigns", json={
        "name": "Dates sans fuseau", "source": "telco", "segment": "high_risk_high_value",
        "starts_at": "2026-12-01T09:00:00", "ends_at": "2026-12-10T09:00:00", "budget_amount": 10},
        headers=manager(token_factory))
    assert naive_period.status_code == 422
    assert naive_period.json()["error"]["code"] == "invalid_period"
    invalid_offer = api.post("/api/v1/campaigns", json={
        "name": "Offre invalide", "source": "telco", "segment": "high_risk_high_value",
        "offers": ["missing_offer"], "budget_amount": 10}, headers=manager(token_factory))
    assert invalid_offer.status_code == 422
    assert invalid_offer.json()["error"]["code"] == "invalid_offers"
    response = api.post("/api/v1/campaigns", json={
        "name": "Campagne test", "source": "telco", "segment": "high_risk_high_value",
        "budget_amount": 20}, headers=manager(token_factory))
    assert response.status_code == 201
    created = response.json()
    assert created["status"] == "brouillon" and created["amount_unit"] == "source"
    assert created["metrics"]["budget_amount"] == 20.0
    assert [event["event_type"] for event in created["events"]] == ["campaign_created"]
    assert api.get(f"/api/v1/campaigns/{created['campaign_id']}",
                   headers=manager(token_factory)).status_code == 200
    assert api.get(f"/api/v1/campaigns/{created['campaign_id']}",
                   headers=analyst(token_factory)).status_code == 403
    other = auth_header(token_factory(roles=["manager"], scopes=["source:kkbox"]))
    assert api.get(f"/api/v1/campaigns/{created['campaign_id']}", headers=other).status_code == 404


def test_targeted_customers_by_source_and_segment(prepared):
    with connect_app(prepared) as db:
        campaign = create_demo_campaign(db)
        customers = campaign_store.targeted_customers(db, campaign["campaign_id"])
        # Jeu T21 : clients high_risk_high_value parmi les propositions.
        assert customers
        assert all(json.loads(row["scores"])["segment"] == "high_risk_high_value" for row in customers)
        assert all(row["is_simulated"] for row in customers)
        other = create_demo_campaign(db, segment="low_risk_high_value")
        low = campaign_store.targeted_customers(db, other["campaign_id"])
        assert {row["customer_key"] for row in low} == {"telco:0006"}
        assert all(json.loads(row["scores"])["segment"] == "low_risk_high_value" for row in low)


def test_attach_proposal_and_campaign_metrics(prepared):
    proposal = first_proposal(prepared)
    with connect_app(prepared) as db:
        campaign = create_demo_campaign(db, offers=[proposal["offer_id"]])
        attached = campaign_store.attach_campaign(db, proposal["proposal_id"],
                                                  campaign["campaign_id"], "manager-1")
        assert attached["attached"] is True
        detail = campaign_store.get_campaign(db, campaign["campaign_id"])
        assert detail["metrics"]["proposals"] == 1
        assert detail["metrics"]["pending"] == 1
        assert detail["metrics"]["engaged"] == 0.0
        # Rejeu : pas de doublon d'evenement metier (association idempotente).
        campaign_store.attach_campaign(db, proposal["proposal_id"], campaign["campaign_id"], "manager-1")
        assert db.one("SELECT count(*) AS n FROM retention.proposals WHERE campaign_id=?",
                      (campaign["campaign_id"],))["n"] == 1
        events = campaign_store.get_campaign(db, campaign["campaign_id"])["events"]
        assert sum(event["event_type"] == "proposal_attached" for event in events) == 1
        competing = create_demo_campaign(db)
        with pytest.raises(DecisionError) as conflict:
            campaign_store.attach_campaign(db, proposal["proposal_id"], competing["campaign_id"], "manager-1")
        assert conflict.value.code == "campaign_conflict"
        competing_proposal = first_proposal(prepared, "telco:0002")
        campaign_store.update_campaign(db, campaign["campaign_id"], actor="manager-1", offers=[])
        campaign_store.update_campaign(db, campaign["campaign_id"], actor="manager-1", status="active")
        snapshot = campaign_store.get_campaign(db, campaign["campaign_id"])["events"][-1]["detail"]["targeting_snapshot"]
        assert any(row["proposal_id"] == competing_proposal["proposal_id"] for row in snapshot["proposals"])
        with pytest.raises(DecisionError) as frozen:
            campaign_store.update_campaign(db, campaign["campaign_id"], actor="manager-1", segment="low_risk_high_value")
        assert frozen.value.code == "targeting_frozen"

        # Une proposition distincte vérifie les refus source et segment.
        unassigned = first_proposal(prepared, "telco:0002")
        other_source = create_demo_campaign(db, source="kkbox", segment="high_risk_high_value")
        with pytest.raises(DecisionError) as error:
            campaign_store.attach_campaign(db, unassigned["proposal_id"], other_source["campaign_id"], "manager-1")
        assert error.value.code == "source_mismatch"
        wrong_segment = create_demo_campaign(db, segment="low_risk_high_value")
        with pytest.raises(DecisionError) as error:
            campaign_store.attach_campaign(db, unassigned["proposal_id"], wrong_segment["campaign_id"], "manager-1")
        assert error.value.code == "segment_mismatch"

def test_campaign_decision_updates_metrics_without_bypass(prepared):
    proposal = first_proposal(prepared)
    with connect_app(prepared) as db:
        set_budget_cap(db, "telco", 1000.0, "manager-1")
        campaign = create_demo_campaign(db)
        campaign_store.attach_campaign(db, proposal["proposal_id"], campaign["campaign_id"], "manager-1")
        with pytest.raises(DecisionError) as error:
            decide(db, proposal["proposal_id"], decision="approuvee",
                   expected_version=proposal["proposal_version"], actor="manager-1")
        assert error.value.code == "campaign_inactive"
        campaign_store.update_campaign(db, campaign["campaign_id"], actor="manager-1", status="active")
        # Decision T22 standard sur la proposition de la campagne.
        decide(db, proposal["proposal_id"], decision="approuvee",
               expected_version=proposal["proposal_version"], actor="manager-1")
        metrics = campaign_store.campaign_metrics(db, campaign["campaign_id"])
        assert metrics["approved"] == 1 and metrics["pending"] == 0
        assert metrics["engaged"] == float(proposal["cost"])
        assert metrics["remaining"] == 20.0 - float(proposal["cost"])
        # T22 garde ses controles : une autre proposition passee preparee n'est pas decidable.
        other = db.one("SELECT * FROM retention.proposals WHERE customer_key='telco:0002'")
        db.execute("UPDATE retention.proposals SET status='preparee' WHERE proposal_id=?",
                   (other["proposal_id"],))
        with pytest.raises(Exception) as error:
            decide(db, other["proposal_id"], decision="approuvee",
                   expected_version=other["proposal_version"], actor="manager-1")
        assert getattr(error.value, "code", None) == "invalid_transition"


def test_campaign_api_lifecycle_and_scope(prepared, api, token_factory):
    headers = manager(token_factory, sub="manager-campaign")
    created = api.post("/api/v1/campaigns", json={
        "name": "Campagne API", "source": "telco", "segment": "high_risk_high_value",
        "budget_amount": 30}, headers=headers).json()
    campaign_id = created["campaign_id"]
    proposal = first_proposal(prepared)
    campaign_response = api.patch(f"/api/v1/campaigns/{campaign_id}",
        json={"offers": [proposal["offer_id"]], "starts_at": (now() - timedelta(days=1)).isoformat(),
              "ends_at": (now() + timedelta(days=2)).isoformat(), "owner": "agent-1"}, headers=headers)
    assert campaign_response.status_code == 200
    attached = api.post(f"/api/v1/campaigns/{campaign_id}/proposals/{proposal['proposal_id']}",
                        headers=headers)
    assert attached.status_code == 200 and attached.json()["attached"] is True
    targeting = api.get(f"/api/v1/campaigns/{campaign_id}/targeting", headers=headers).json()
    assert targeting["count"] >= 1 and targeting["is_simulated"] is True
    proposals = api.get(f"/api/v1/campaigns/{campaign_id}/proposals", headers=headers).json()
    assert proposals["meta"]["total"] == 1
    assert proposals["metrics"]["pending"] == 1
    simulation = api.post(f"/api/v1/campaigns/{campaign_id}/simulate", headers=headers).json()
    assert simulation["is_simulated"] is True and simulation["proposal_count"] == targeting["count"]
    unchanged = api.get(f"/api/v1/campaigns/{campaign_id}", headers=headers).json()
    assert unchanged["status"] == "brouillon" and unchanged["budget_amount"] == 30
    with connect_app(prepared) as db:
        assert db.one("SELECT count(*) AS n FROM retention.tickets")["n"] == 0
        assert db.one("SELECT count(*) AS n FROM retention.proposal_decisions")["n"] == 0
    updated = api.patch(f"/api/v1/campaigns/{campaign_id}",
                        json={"status": "active", "budget_amount": 40}, headers=headers).json()
    assert updated["status"] == "active" and updated["budget_amount"] == 40.0
    assert [event["event_type"] for event in updated["events"]] == [
        "campaign_created", "campaign_updated", "proposal_attached", "campaign_updated"]
    snapshot = updated["events"][-1]["detail"]["targeting_snapshot"]
    assert snapshot["version"] == 1 and snapshot["proposals"]
    repeated = api.patch(f"/api/v1/campaigns/{campaign_id}", json={"status": "active"}, headers=headers).json()
    assert [event["detail"]["targeting_snapshot"] for event in repeated["events"]
            if "targeting_snapshot" in event["detail"]] == [snapshot]
    listed = api.get("/api/v1/campaigns", params={"status": "active"}, headers=headers).json()
    assert listed["meta"]["total"] == 1
    assert api.post(f"/api/v1/campaigns/{campaign_id}/proposals/inconnu",
                    headers=headers).status_code == 404
    with connect_app(prepared) as db:
        set_budget_cap(db, "telco", 1000.0, "manager-campaign")
    decision_path = f"/api/v1/retention/proposals/{proposal['proposal_id']}/decision"
    approval = {"decision": "approuvee", "proposal_version": proposal["proposal_version"]}
    assert api.patch(f"/api/v1/campaigns/{campaign_id}", json={"budget_amount": 0}, headers=headers).status_code == 200
    rejected = api.post(decision_path, json=approval, headers=headers)
    assert rejected.status_code == 409 and rejected.json()["error"]["code"] == "campaign_budget_exceeded"
    assert api.patch(f"/api/v1/campaigns/{campaign_id}", json={"budget_amount": 5}, headers=headers).status_code == 200
    approved = api.post(decision_path, json=approval, headers=headers)
    assert approved.status_code == 200
    ticket_id = approved.json()["ticket_id"]
    simulated = api.post(f"/api/v1/crm/tickets/{ticket_id}/results",
                         json={"outcome": "contact_simule"}, headers=headers)
    assert simulated.status_code == 200 and simulated.json()["is_simulated"] is True
    metrics = api.get(f"/api/v1/campaigns/{campaign_id}", headers=headers).json()["metrics"]
    assert metrics["contact_results"]["is_simulated"] is True
    assert metrics["by_offer"][0]["tickets"] == metrics["by_offer"][0]["tickets_with_simulated_result"] == 1


def test_campaign_dates_cleared_by_null_and_kept_when_absent(prepared, api, token_factory):
    from datetime import datetime

    headers = manager(token_factory)
    starts, ends = "2027-01-04T08:30:00+00:00", "2027-01-31T17:45:00+00:00"
    created = api.post("/api/v1/campaigns", json={
        "name": "Campagne dates", "source": "telco", "segment": "high_risk_high_value",
        "starts_at": starts, "ends_at": ends, "budget_amount": 10}, headers=headers)
    assert created.status_code == 201
    campaign_id = created.json()["campaign_id"]
    path = f"/api/v1/campaigns/{campaign_id}"

    def dates():
        body = api.get(path, headers=headers).json()
        return [None if body[field] is None else datetime.fromisoformat(body[field]) for field in ("starts_at", "ends_at")]

    assert dates() == [datetime.fromisoformat(starts), datetime.fromisoformat(ends)]
    kept = api.patch(path, json={"owner": "conseiller-1", "budget_amount": 12}, headers=headers)
    assert kept.status_code == 200
    assert dates() == [datetime.fromisoformat(starts), datetime.fromisoformat(ends)]
    cleared_end = api.patch(path, json={"ends_at": None}, headers=headers)
    assert cleared_end.status_code == 200
    assert dates() == [datetime.fromisoformat(starts), None]
    assert cleared_end.json()["events"][-1]["detail"] == {"ends_at": None}
    cleared_start = api.patch(path, json={"starts_at": None, "owner": "conseiller-2"}, headers=headers)
    assert cleared_start.status_code == 200 and dates() == [None, None]
    assert api.patch(path, json={"starts_at": starts}, headers=headers).status_code == 200
    assert dates() == [datetime.fromisoformat(starts), None]
    with connect_app(prepared) as db:
        with pytest.raises(DecisionError) as error:
            campaign_store.update_campaign(db, campaign_id, actor="manager-1", cleared_dates=frozenset({"name"}))
        assert error.value.code == "invalid_period"
    assert api.patch(path, json={"status": "active"}, headers=headers).status_code == 200
    frozen = api.patch(path, json={"starts_at": None}, headers=headers)
    assert frozen.status_code == 409 and frozen.json()["error"]["code"] == "targeting_frozen"
    assert dates() == [datetime.fromisoformat(starts), None]
    assert api.patch(path, json={"budget_amount": 15}, headers=headers).status_code == 200
    assert dates() == [datetime.fromisoformat(starts), None]


def test_campaign_offers_route_rights_scope_and_source(prepared, api, token_factory):
    from models.offers.rules import load_catalog

    expected = {offer.id for offer in load_catalog().offers if "telco" in offer.sources}
    telco = api.get("/api/v1/campaigns/offers", params={"source": "telco"}, headers=manager(token_factory))
    assert telco.status_code == 200
    body = telco.json()
    assert body["source"] == "telco" and {item["offer_id"] for item in body["items"]} == expected
    assert all(item["label"] and item["amount_unit"] == "source" for item in body["items"])
    scoped = auth_header(token_factory(roles=["manager"], scopes=["source:kkbox"]))
    assert api.get("/api/v1/campaigns/offers", params={"source": "kkbox"}, headers=scoped).status_code == 200
    assert api.get("/api/v1/campaigns/offers", params={"source": "telco"}, headers=scoped).status_code == 403
    assert api.get("/api/v1/campaigns/offers", params={"source": "telco"},
                   headers=analyst(token_factory)).status_code == 403
    assert api.get("/api/v1/campaigns/offers", params={"source": "inconnue"},
                   headers=manager(token_factory)).status_code == 422
    assert api.get("/api/v1/campaigns/offers", headers=manager(token_factory)).status_code == 422
    amex = api.get("/api/v1/campaigns/offers", params={"source": "amex"}, headers=manager(token_factory))
    assert amex.status_code == 200 and amex.json()["items"] == []
    assert api.get("/api/v1/campaigns/offers", params={"source": "telco"}).status_code == 401


def test_t21_does_not_create_campaigns(prepared):
    with connect_app(prepared) as db:
        assert db.one("SELECT count(*) AS n FROM retention.campaigns")["n"] == 0
        assert db.one("SELECT count(*) AS n FROM retention.campaign_events")["n"] == 0
        assert db.one("SELECT count(*) AS n FROM retention.proposals WHERE campaign_id IS NOT NULL")["n"] == 0
