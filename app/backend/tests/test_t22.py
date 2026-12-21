"""T22 - Validation manager et CRM : decision, budget concurrent, ticket unique, suivi.

Les propositions sont preparees par T21 (meme jeu synthetique, LLM scripte), puis decidees
par un manager explicite. Aucun test n'appelle Ollama ni ne contacte de client reel.
"""

import json
import os
import threading
from datetime import timedelta

import pytest

from app.agents.retention import runner, store
from app.agents.retention.decision import (
    DecisionError,add_contact_result, budget_state, decide, ensure_ticket,
                                           list_tickets, recover_ticket, revise, set_budget_cap,
                                           ticket_detail, update_ticket)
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
    monkeypatch.setattr(runner, "build_client", lambda _settings: ScriptedLLM())
    get_settings.cache_clear()
    run_demo(settings, ScriptedLLM())
    return client


def manager(token_factory, **kwargs):
    return auth_header(token_factory(roles=["manager"], scopes=["*"], **kwargs))


def analyst(token_factory, **kwargs):
    return auth_header(token_factory(roles=["analyst"], scopes=["*"], **kwargs))


def admin(token_factory, **kwargs):
    return auth_header(token_factory(roles=["admin"], scopes=["*"], **kwargs))


def proposal_rows(settings):
    with connect_app(settings) as db:
        return db.rows("SELECT * FROM retention.proposals ORDER BY customer_key")


def first_proposal(settings):
    return proposal_rows(settings)[0]


def decide_one(db, proposal, decision="approuvee", actor="manager-1", reason=None):
    return decide(db, proposal["proposal_id"], decision=decision,
                  expected_version=proposal["proposal_version"], actor=actor, reason=reason)


def test_decision_requires_explicit_manager(prepared, api, token_factory):
    proposal = first_proposal(prepared)
    body = {"decision": "approuvee", "proposal_version": proposal["proposal_version"]}
    assert api.post(f"/api/v1/retention/proposals/{proposal['proposal_id']}/decision",
                    json=body, headers=admin(token_factory)).status_code == 403
    assert api.post(f"/api/v1/retention/proposals/{proposal['proposal_id']}/decision",
                    json=body, headers=analyst(token_factory)).status_code == 403
    other_scope = auth_header(token_factory(roles=["manager"], scopes=["source:kkbox"]))
    assert api.post(f"/api/v1/retention/proposals/{proposal['proposal_id']}/decision",
                    json=body, headers=other_scope).status_code == 404
    assert api.post("/api/v1/retention/proposals/inconnue/decision",
                    json=body, headers=manager(token_factory)).status_code == 404
    assert api.post(f"/api/v1/retention/proposals/{proposal['proposal_id']}/decision",
                    json={"decision": "inconnue", "proposal_version": 1},
                    headers=manager(token_factory)).status_code == 422


def test_refusal_creates_no_ticket_and_releases_active(prepared):
    proposal = first_proposal(prepared)
    with connect_app(prepared) as db:
        result = decide_one(db, proposal, "refusee", reason="offre non adaptee")
        assert result["decision"] == "refused" and result["ticket_id"] is None
        assert db.one("SELECT count(*) AS n FROM retention.tickets")["n"] == 0
        assert db.one("SELECT count(*) AS n FROM retention.proposal_decisions")["n"] == 1
        row = db.one("SELECT status, budget_engaged FROM retention.proposals WHERE proposal_id=?",
                     (proposal["proposal_id"],))
        assert row["status"] == "refusee" and row["budget_engaged"] is False
        assert db.one("SELECT count(*) AS n FROM retention.active_proposals WHERE proposal_id=?",
                      (proposal["proposal_id"],))["n"] == 0
        assert db.one("SELECT count(*) AS n FROM retention.proposal_events "
                      "WHERE proposal_id=? AND event_type='decision_refused'",
                      (proposal["proposal_id"],))["n"] == 1


def test_approval_requires_cap_and_engages_atomically(prepared):
    proposal = first_proposal(prepared)
    with connect_app(prepared) as db:
        with pytest.raises(Exception) as error:
            decide_one(db, proposal, "approuvee")
        assert getattr(error.value, "code", None) == "budget_cap_missing"
        set_budget_cap(db, "telco", 10.0, "manager-1")
        costs = [float(row["cost"]) for row in proposal_rows(prepared)]
        approved = 0
        for row in proposal_rows(prepared):
            try:
                decide_one(db, row, "approuvee")
                approved += 1
            except Exception as exc:
                assert getattr(exc, "code", None) == "budget_exceeded"
                break
        assert approved == 2 and costs[2] == 5.0
        state = budget_state(db, "telco")
        assert state["engaged"] == 10.0 and state["remaining"] == 0.0
        assert db.one("SELECT count(*) AS n FROM retention.proposal_decisions "
                      "WHERE budget_engaged=true")["n"] == 2


def test_decide_idempotency_and_version_conflict(prepared):
    proposal = first_proposal(prepared)
    with connect_app(prepared) as db:
        set_budget_cap(db, "telco", 1000.0, "manager-1")
        first = decide_one(db, proposal, "approuvee")
        replay = decide_one(db, proposal, "approuvee")
        assert first["outcome"] == "created" and replay["outcome"] == "replayed"
        assert replay["decision_id"] == first["decision_id"]
        assert db.one("SELECT count(*) AS n FROM retention.proposal_decisions")["n"] == 1
        assert db.one("SELECT count(*) AS n FROM retention.tickets")["n"] == 0
        with pytest.raises(Exception) as error:
            decide_one(db, {**proposal, "proposal_version": proposal["proposal_version"] + 1}, "refusee")
        assert getattr(error.value, "code", None) == "version_conflict"
        with pytest.raises(Exception) as error:
            decide_one(db, proposal, "refusee")
        assert getattr(error.value, "code", None) in {"decision_conflict", "version_conflict"}


def test_ticket_creation_is_unique_and_recoverable(prepared):
    proposal = first_proposal(prepared)
    with connect_app(prepared) as db:
        set_budget_cap(db, "telco", 1000.0, "manager-1")
        decide_one(db, proposal, "approuvee")
        first = ensure_ticket(db, proposal["proposal_id"], actor="manager-1")
        second = ensure_ticket(db, proposal["proposal_id"], actor="manager-2")
        assert first["ticket_id"] == second["ticket_id"]
        assert db.one("SELECT count(*) AS n FROM retention.tickets")["n"] == 1
        assert first["priority"] == "moyenne" and first["status"] == "ouvert"
        assert first["owner"] == "manager-1"
        assert first["due_at"] > now() + timedelta(days=6)
        detail = ticket_detail(db, first["ticket_id"])
        assert detail["proposal_status"] == "approuvee" and detail["budget_engaged"] is True
        assert [event["event_type"] for event in detail["events"]] == ["ticket_created"]
        recovered = recover_ticket(db, proposal["proposal_id"], actor="manager-2")
        assert recovered["ticket_id"] == first["ticket_id"]
        assert db.one("SELECT count(*) AS n FROM retention.tickets")["n"] == 1
        assert [event["event_type"] for event in ticket_detail(db, first["ticket_id"])["events"]] == [
            "ticket_created", "ticket_recovered"]


def test_revision_requires_new_approval(prepared):
    proposal = first_proposal(prepared)
    with connect_app(prepared) as db:
        set_budget_cap(db, "telco", 1000.0, "manager-1")
        decide_one(db, proposal, "a_reexaminer", reason="a retravailler")
        with pytest.raises(DecisionError) as error:
            revise(db, proposal["proposal_id"], expected_version=proposal["proposal_version"],
                   actor="manager-1", reason="texte ajusté",
                   texte_commercial="Nous garantissons une amélioration certaine de 99 %.")
        assert error.value.code == "invalid_proposal_text"
        revised = revise(db, proposal["proposal_id"], expected_version=proposal["proposal_version"],
                         actor="manager-1", reason="texte ajuste",
                         texte_commercial=proposal["texte_commercial"] + " Nous restons à votre disposition.")
        assert revised["proposal_version"] == proposal["proposal_version"] + 1
        assert revised["status"] == "en_attente"
        row = db.one("SELECT * FROM retention.proposals WHERE proposal_id=?", (proposal["proposal_id"],))
        assert row["texte_commercial"] != proposal["texte_commercial"] and row["budget_engaged"] is False
        assert db.one("SELECT count(*) AS n FROM retention.active_proposals WHERE proposal_id=?",
                      (proposal["proposal_id"],))["n"] == 1
        decide_one(db, row, "approuvee")
        assert db.one("SELECT count(*) AS n FROM retention.proposal_decisions WHERE proposal_id=?",
                      (proposal["proposal_id"],))["n"] == 2
        old = db.one("SELECT * FROM retention.proposal_decisions "
                     "WHERE proposal_id=? AND proposal_version=?",
                     (proposal["proposal_id"], proposal["proposal_version"]))
        assert old["decision"] == "a_reexaminer"


def test_revision_offer_change_refused_without_new_version(prepared):
    from models.offers.rules import load_catalog

    proposal = first_proposal(prepared)
    other = next(offer for offer in load_catalog().offers
                 if offer.id != proposal["offer_id"] and proposal["source"] in offer.sources)
    with connect_app(prepared) as db:
        decide_one(db, proposal, "a_reexaminer", reason="autre offre ?")
        before = db.one("SELECT * FROM retention.proposals WHERE proposal_id=?", (proposal["proposal_id"],))
        events_before = db.one("SELECT count(*) AS n FROM retention.proposal_events WHERE proposal_id=?",
                               (proposal["proposal_id"],))["n"]
        with pytest.raises(DecisionError) as error:
            revise(db, proposal["proposal_id"], expected_version=proposal["proposal_version"],
                   actor="manager-1", reason="changer d'offre", offer_id=other.id)
        assert error.value.status_code == 409 and error.value.code == "offer_not_eligible"
        assert error.value.message
        after = db.one("SELECT * FROM retention.proposals WHERE proposal_id=?", (proposal["proposal_id"],))
        assert after["proposal_version"] == before["proposal_version"]
        assert after["offer_id"] == proposal["offer_id"] and after["status"] == "a_reexaminer"
        assert db.one("SELECT count(*) AS n FROM retention.proposal_events WHERE proposal_id=?",
                      (proposal["proposal_id"],))["n"] == events_before
        with pytest.raises(DecisionError) as missing:
            revise(db, proposal["proposal_id"], expected_version=proposal["proposal_version"],
                   actor="manager-1", reason="offre inconnue", offer_id="offre_inexistante")
        assert missing.value.code == "offer_not_available"
        same = revise(db, proposal["proposal_id"], expected_version=proposal["proposal_version"],
                      actor="manager-1", reason="meme offre", offer_id=proposal["offer_id"])
        assert same["proposal_version"] == proposal["proposal_version"] + 1


def test_revision_offer_change_api_returns_409(prepared, api, token_factory):
    from models.offers.rules import load_catalog

    proposal = first_proposal(prepared)
    other = next(offer for offer in load_catalog().offers
                 if offer.id != proposal["offer_id"] and proposal["source"] in offer.sources)
    headers = manager(token_factory)
    path = f"/api/v1/retention/proposals/{proposal['proposal_id']}"
    assert api.post(f"{path}/decision", json={"decision": "a_reexaminer", "reason": "revoir",
                                              "proposal_version": proposal["proposal_version"]},
                    headers=headers).status_code == 200
    response = api.post(f"{path}/revisions", json={"proposal_version": proposal["proposal_version"],
                                                   "reason": "changer d'offre", "offer_id": other.id},
                        headers=headers)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "offer_not_eligible"
    assert first_proposal(prepared)["proposal_version"] == proposal["proposal_version"]


def test_text_revision_then_approval_through_api(prepared, api, token_factory):
    proposal = first_proposal(prepared)
    headers = manager(token_factory, sub="manager-api")
    with connect_app(prepared) as db:
        set_budget_cap(db, "telco", 1000.0, "manager-api")
    path = f"/api/v1/retention/proposals/{proposal['proposal_id']}"
    assert api.post(f"{path}/decision", json={"decision": "a_reexaminer", "reason": "texte a revoir",
                                              "proposal_version": proposal["proposal_version"]},
                    headers=headers).status_code == 200
    assert api.post(f"{path}/revisions", json={"proposal_version": proposal["proposal_version"], "reason": "ok"},
                    headers=headers).status_code == 422
    rejected = api.post(f"{path}/revisions", json={
        "proposal_version": proposal["proposal_version"], "reason": "texte ajuste",
        "justification": proposal["justification"],
        "texte_commercial": "Votre budget engage est approuve."}, headers=headers)
    assert rejected.status_code == 422 and rejected.json()["error"]["code"] == "invalid_proposal_text"
    new_text = proposal["texte_commercial"] + " Nous restons à votre disposition."
    new_justification = proposal["justification"] + " Relu par le manager."
    revised = api.post(f"{path}/revisions", json={
        "proposal_version": proposal["proposal_version"], "reason": "texte ajuste",
        "justification": new_justification, "texte_commercial": new_text}, headers=headers)
    assert revised.status_code == 200
    version = revised.json()["proposal_version"]
    assert version == proposal["proposal_version"] + 1
    detail = api.get(path, headers=headers).json()
    assert detail["texte_commercial"] == new_text and detail["justification"] == new_justification
    assert detail["status"] == "en_attente"
    approved = api.post(f"{path}/decision", json={"decision": "approuvee", "proposal_version": version},
                        headers=headers)
    assert approved.status_code == 200 and approved.json()["ticket_id"]
    latest = api.get(f"{path}/decision", headers=headers).json()
    assert latest["proposal_version"] == version and latest["ticket_id"] == approved.json()["ticket_id"]


@pytest.mark.parametrize("owner", ["", "   ", "\t"])
def test_blank_owner_is_rejected(prepared, api, token_factory, owner):
    proposal = first_proposal(prepared)
    headers = manager(token_factory)
    with connect_app(prepared) as db:
        set_budget_cap(db, "telco", 1000.0, "manager-1")
    path = f"/api/v1/retention/proposals/{proposal['proposal_id']}"
    ticket_id = api.post(f"{path}/decision", json={"decision": "approuvee",
                                                   "proposal_version": proposal["proposal_version"]},
                         headers=headers).json()["ticket_id"]
    patched = api.patch(f"/api/v1/crm/tickets/{ticket_id}", json={"owner": owner}, headers=headers)
    assert patched.status_code == 422
    recovered = api.post(f"{path}/ticket/recover", json={"owner": owner}, headers=headers)
    assert recovered.status_code == 422
    detail = api.get(f"/api/v1/crm/tickets/{ticket_id}", headers=headers).json()
    assert detail["owner"].strip()
    assert [event["event_type"] for event in detail["events"]] == ["ticket_created"]
    assert api.patch(f"/api/v1/crm/tickets/{ticket_id}", json={"owner": "conseiller-2"},
                     headers=headers).json()["owner"] == "conseiller-2"


def test_crm_tracking_and_simulated_results(prepared):
    proposal = first_proposal(prepared)
    with connect_app(prepared) as db:
        set_budget_cap(db, "telco", 1000.0, "manager-1")
        decide_one(db, proposal, "approuvee")
        ticket = ensure_ticket(db, proposal["proposal_id"], actor="manager-1")
        updated = update_ticket(db, ticket["ticket_id"], actor="manager-1", owner="conseiller-1",
                                priority="haute", comment="prise en charge")
        assert updated["owner"] == "conseiller-1" and updated["priority"] == "haute"
        assert [event["event_type"] for event in updated["events"]] == ["ticket_created", "ticket_updated"]
        result = add_contact_result(db, ticket["ticket_id"], outcome="contact_simule",
                                    comment="scenario", actor="conseiller-1")
        assert result["is_simulated"] is True
        late_ticket = update_ticket(db, ticket["ticket_id"], actor="manager-1",
                                    due_at=now() - timedelta(days=1), status="en_cours")
        assert late_ticket["late"] is True
        listed = list_tickets(db, ["telco"], owner="conseiller-1", status=None, late=True,
                              page=1, page_size=25)
        assert listed["meta"]["total"] == 1
        assert listed["items"][0]["ticket_id"] == ticket["ticket_id"]
        closed = update_ticket(db, ticket["ticket_id"], actor="manager-1", status="clos")
        assert closed["late"] is False
        assert db.one("SELECT count(*) AS n FROM retention.ticket_results WHERE ticket_id=?",
                      (ticket["ticket_id"],))["n"] == 1


def test_manager_api_decision_creates_ticket_and_reads_crm(prepared, api, token_factory):
    headers = manager(token_factory, sub="manager-api")
    with connect_app(prepared) as db:
        set_budget_cap(db, "telco", 1000.0, "manager-api")
    proposal = first_proposal(prepared)
    response = api.post(f"/api/v1/retention/proposals/{proposal['proposal_id']}/decision",
                        json={"decision": "approuvee",
                              "proposal_version": proposal["proposal_version"]},
                        headers=headers)
    assert response.status_code == 200
    payload = response.json()
    assert payload["decision"] == "approved" and payload["ticket_id"]
    assert payload["source"] == "telco"
    replay = api.post(f"/api/v1/retention/proposals/{proposal['proposal_id']}/decision",
                      json={"decision": "approuvee",
                            "proposal_version": proposal["proposal_version"]},
                      headers=headers).json()
    assert replay["ticket_id"] == payload["ticket_id"]
    tickets = api.get("/api/v1/crm/tickets", headers=headers).json()
    assert tickets["meta"]["total"] == 1
    detail = api.get(f"/api/v1/crm/tickets/{payload['ticket_id']}", headers=headers).json()
    assert detail["proposal_id"] == proposal["proposal_id"]
    assert detail["decision"] == "approuvee"
    budget = api.get("/api/v1/retention/budget", params={"source": "telco"}, headers=headers).json()
    assert budget["engaged"] == 5.0
    patched = api.patch(f"/api/v1/crm/tickets/{payload['ticket_id']}",
                        json={"owner": "conseiller-1", "priority": "haute"}, headers=headers).json()
    assert patched["owner"] == "conseiller-1"
    result = api.post(f"/api/v1/crm/tickets/{payload['ticket_id']}/results",
                      json={"outcome": "contact_simule", "comment": "test"}, headers=headers).json()
    assert result["is_simulated"] is True
    assert api.get(f"/api/v1/crm/tickets/{payload['ticket_id']}",
                   headers=analyst(token_factory)).status_code == 403


def test_approval_preconditions_reject_stale_or_unoffered(prepared):
    proposal = first_proposal(prepared)
    with connect_app(prepared) as db:
        set_budget_cap(db, "telco", 1000.0, "manager-1")
        from models.offers.rules import load_catalog

        offer = next(item for item in load_catalog().offers if item.id == proposal["offer_id"])
        reference = now().replace(year=offer.valid_until.year, month=offer.valid_until.month,
                                  day=offer.valid_until.day) + timedelta(days=1)
        with pytest.raises(Exception) as expired:
            decide(db, proposal["proposal_id"], decision="approuvee",
                   expected_version=proposal["proposal_version"], actor="manager-1", reference=reference)
        assert "offer_expired" in expired.value.message
        db.execute("UPDATE retention.proposals SET scores=? WHERE proposal_id=?",
                   (json.dumps({**json.loads(proposal["scores"]), "prediction_at": "2020-01-01"}),
                    proposal["proposal_id"]))
        stale = store.get_proposal(db, proposal["proposal_id"])
        with pytest.raises(Exception) as error:
            decide_one(db, stale, "approuvee")
        assert getattr(error.value, "code", None) == "approval_preconditions_failed"
        assert "stale_prediction_at" in error.value.message
        db.execute("UPDATE retention.proposals SET status='preparee' WHERE proposal_id=?",
                   (proposal["proposal_id"],))
        prepared_row = store.get_proposal(db, proposal["proposal_id"])
        with pytest.raises(Exception) as error:
            decide_one(db, prepared_row, "approuvee")
        assert getattr(error.value, "code", None) == "invalid_transition"


def test_retry_after_ticket_creation_failure(api, settings, token_factory, monkeypatch):
    from app.agents.retention import decision as decisions

    proposal = first_proposal(settings)
    proposal_id = proposal["proposal_id"]
    with connect_app(settings) as db:
        set_budget_cap(db, "telco", 5.0, "manager-1")
    headers = manager(token_factory)
    path = f"/api/v1/retention/proposals/{proposal_id}"
    body = {"decision": "approuvee", "proposal_version": proposal["proposal_version"]}

    def fail(*args, **kwargs):
        raise RuntimeError("simulated failure")

    with monkeypatch.context() as patch:
        patch.setattr(decisions, "ensure_ticket", fail)
        response = api.post(f"{path}/decision", json=body, headers=headers)
    agreement = response.json()
    assert response.status_code == 200 and agreement["ticket_error"] == "ticket_creation_failed"
    assert agreement["budget_amount"] == 5.0 and agreement["ticket_id"] is None
    recovered = api.post(f"{path}/ticket/recover", json={}, headers=headers)
    assert recovered.status_code == 200 and recovered.json()["ticket_id"]
    assert api.get(f"{path}/decision", headers=headers).json()["error_code"] is None
    with connect_app(settings) as db:
        assert budget_state(db, "telco")["engaged"] == 5.0
        assert db.one("SELECT count(*) AS n FROM retention.tickets")["n"] == 1
        assert db.one("SELECT count(*) AS n FROM retention.proposal_events "
                      "WHERE event_type='ticket_creation_failed'")["n"] == 1


@pytest.mark.parametrize("postgres", [False, True])
@pytest.mark.parametrize("same_proposal", [False, True])
def test_concurrent_approvals_do_not_double_budget(prepared, postgres, same_proposal):
    if postgres:
        url = os.environ.get("TEST_APP_DATABASE_URL")
        if not url:
            pytest.skip("TEST_APP_DATABASE_URL requis (base PostgreSQL jetable)")
        prepared = type(prepared)(environment="test", gold_duckdb_path=prepared.gold_duckdb_path,
                                  app_database_url=url)
        with connect_app(prepared) as db:
            db.execute("TRUNCATE retention.proposals, retention.active_proposals, retention.proposal_events, "
                       "retention.proposal_decisions, retention.budget_caps, agents.runs")
        run_demo(prepared, ScriptedLLM())
    with connect_app(prepared) as db:
        set_budget_cap(db, "telco", 10.0, "manager-1")
    rows = proposal_rows(prepared)[:3]
    if same_proposal:
        rows = [rows[0], rows[0]]
    outcomes, barrier = [], threading.Barrier(len(rows), timeout=10)

    def approve(proposal):
        with connect_app(prepared) as db:
            barrier.wait()
            try:
                result = decide_one(db, proposal, "approuvee")
                outcomes.append((result["decision"], None))
            except Exception as exc:
                outcomes.append((None, getattr(exc, "code", type(exc).__name__)))

    threads = [threading.Thread(target=approve, args=(row,)) for row in rows]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    with connect_app(prepared) as db:
        state = budget_state(db, "telco")
        expected = 1 if same_proposal else 2
        assert db.one("SELECT count(*) AS n FROM retention.proposal_decisions "
                      "WHERE budget_engaged=true")["n"] == expected
        assert state["engaged"] == 5.0 * expected
    assert sum(1 for decision, _ in outcomes if decision == "approved") == 2
    assert all(code in {None, "budget_exceeded", "decision_conflict", "version_conflict"}
               for _, code in outcomes)


def test_t21_only_prepares(prepared):
    with connect_app(prepared) as db:
        for table in ("retention.proposal_decisions", "retention.budget_caps", "retention.tickets",
                      "retention.ticket_events", "retention.ticket_results"):
            assert db.one(f"SELECT count(*) AS n FROM {table}")["n"] == 0
        assert db.one("SELECT bool_or(budget_engaged) AS engaged FROM retention.proposals")[
            "engaged"] is False
        assert {row["status"] for row in db.rows("SELECT DISTINCT status FROM retention.proposals")} == {
            "en_attente"}
