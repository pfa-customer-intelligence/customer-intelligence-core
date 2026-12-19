"""Vérifications T16 : offres invalides, reproductibilité et non-engagement."""
from __future__ import annotations

import copy
import json
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from models.offers.engine import (
    ELIGIBILITY_REASONS,
    CustomerContext,
    Scenario,
    assess_source_support,
    build_report,
    evaluate_candidates,
    evaluate_offer,
    parse_customers,
    rank_candidates,
    to_json,
)
from models.offers.rules import (
    CATALOG_SCHEMA_VERSION,
    Catalog,
    Offer,
    load_catalog,
    load_rules,
    rules_fingerprint,
)
from models.offers.simulate import ensure_outside_repo, main, parse_scenario
from models.offers.tracking import log_simulation

HERE = Path(__file__).resolve().parent
REPOSITORY_ROOT = HERE.parents[1]
AS_OF = date(2026, 12, 19)


@pytest.fixture
def rules():
    return load_rules()


@pytest.fixture
def catalog():
    return load_catalog()


def load_sample_payload() -> dict[str, Any]:
    path = HERE / "examples" / "sample_scores.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def sample_payload() -> dict[str, Any]:
    return load_sample_payload()


def make_customer(**overrides: Any) -> CustomerContext:
    raw: dict[str, Any] = {
        "customer_id": "telco:0001",
        "source": "telco",
        "active": True,
        "churn_probability": 0.82,
        "churn_model_version": "churn_v1",
        "clv_amount": 420.0,
        "clv_currency": "source",
        "clv_model_version": "clv_v1",
        "clv_horizon_months": 12,
        "amount_unit": "source",
        "score_at": "2026-12-10",
        "risk_segment": "high",
        "value_segment": "high",
        "proposal_in_progress": False,
        "last_action_at": "2026-06-01",
    }
    raw.update(overrides)
    return CustomerContext.from_dict(raw)


def make_offer(
    offer_id: str = "test_offer",
    *,
    valid_from: str = "2026-01-01",
    valid_until: str = "2027-12-31",
    sources: tuple[str, ...] = ("telco",),
    cost: float = 10.0,
    lift: float = 0.1,
    conditions: dict[str, Any] | None = None,
) -> Offer:
    raw = {
        "id": offer_id,
        "label": f"Offre {offer_id}",
        "version": "v1",
        "valid_from": valid_from,
        "valid_until": valid_until,
        "sources": list(sources),
        "cost": cost,
        "currency": "source",
        "hypothetical_retention_lift": lift,
        "assumption": "Hypothèse de simulation, effet non mesuré.",
        "conditions": conditions
        if conditions is not None
        else {"churn_min": 0.5, "clv_min": 100.0},
    }
    return Offer.from_dict(raw)


def make_catalog(*offers: Offer) -> Catalog:
    return Catalog.from_dict(
        {
            "schema_version": CATALOG_SCHEMA_VERSION,
            "catalog_version": "test_catalog_v1",
            "effective_from": "2026-01-01",
            "offers": [offer.as_dict() for offer in offers],
        }
    )


def test_default_rules_and_catalog_are_versioned(rules, catalog):
    assert rules.rules_version == "offers_rules_v1"
    assert catalog.catalog_version == "offers_catalog_v1"
    assert len({offer.id for offer in catalog.offers}) == len(catalog.offers)
    assert len(rules_fingerprint(rules, catalog)) == 64


def test_invalid_catalog_schema_is_rejected():
    with pytest.raises(ValueError, match="cost doit être >= 0"):
        make_offer(cost=-1)
    with pytest.raises(ValueError, match="hypothetical_retention_lift"):
        make_offer(lift=1.2)

    raw_catalog = {
        "schema_version": CATALOG_SCHEMA_VERSION,
        "catalog_version": "test_catalog_v1",
        "effective_from": "2026-01-01",
        "offers": [make_offer().as_dict(), make_offer().as_dict()],
    }
    with pytest.raises(ValueError, match="dupliqués"):
        Catalog.from_dict(raw_catalog)


def test_expired_offer_is_discarded_with_reason(rules):
    offer = make_offer(valid_until="2026-12-18")
    eligible, reasons = evaluate_offer(make_customer(), offer, rules, AS_OF)
    assert eligible is False
    assert "offer_expired" in reasons


def test_missing_scores_are_rejected_instead_of_becoming_zero(rules):
    customer = make_customer(churn_probability=None, clv_amount=None)
    eligible, reasons = evaluate_offer(customer, make_offer(), rules, AS_OF)
    assert eligible is False
    assert "missing_churn_score" in reasons
    assert "missing_clv" in reasons
    candidates, rejected = evaluate_candidates([customer], make_catalog(make_offer()), rules, AS_OF)
    assert candidates == []
    assert rejected[0].reasons


def test_threshold_boundaries_are_inclusive(rules):
    offer = make_offer(conditions={"churn_min": 0.8, "clv_min": 420.0})
    customer = make_customer(churn_probability=0.8, clv_amount=420.0)
    eligible, reasons = evaluate_offer(customer, offer, rules, AS_OF)
    assert eligible is True
    assert reasons == ()


def test_unsupported_sources_are_diagnosed_and_rejected(rules):
    assert assess_source_support("telco")["supported"] is True
    amex = assess_source_support("amex")
    assert amex["supported"] is False
    assert "défaut" in amex["reason"]

    offer = make_offer(sources=("amex",))
    customer = make_customer(customer_id="amex:0001", source="amex")
    eligible, reasons = evaluate_offer(customer, offer, rules, AS_OF)
    assert eligible is False
    assert "source_not_supported" in reasons
    assert set(ELIGIBILITY_REASONS) >= set(reasons)


def test_source_and_currency_are_isolated(rules):
    offer = make_offer(sources=("telco",))
    kkbox = make_customer(customer_id="kkbox:0001", source="kkbox")
    _, reasons = evaluate_offer(kkbox, offer, rules, AS_OF)
    assert "source_not_allowed" in reasons

    foreign = make_customer(amount_unit="EUR", clv_currency="EUR")
    _, reasons = evaluate_offer(foreign, offer, rules, AS_OF)
    assert "unsupported_currency" in reasons


def test_in_progress_stale_and_recent_actions_block_trigger(rules):
    offer = make_offer(conditions={"churn_min": 0.5, "clv_min": 100.0})
    _, in_progress = evaluate_offer(
        make_customer(proposal_in_progress=True), offer, rules, AS_OF
    )
    assert "proposal_in_progress" in in_progress

    _, stale = evaluate_offer(make_customer(score_at="2026-10-01"), offer, rules, AS_OF)
    assert "stale_score" in stale

    _, recent = evaluate_offer(make_customer(last_action_at="2026-12-01"), offer, rules, AS_OF)
    assert "recent_action" in recent


def test_ranking_is_deterministic_and_penalizes_cost(rules, catalog):
    customer = make_customer()
    candidates, _ = evaluate_candidates([customer], catalog, rules, AS_OF)
    ranked = rank_candidates(candidates, rules)
    assert ranked[0].offer.id == "loyalty_bonus_5"
    assert ranked[-1].offer.id == "retention_credit_25"

    first = to_json(
        build_report(
            load_sample_payload(),
            [Scenario("unique", 100.0)],
            rules=rules,
            catalog=catalog,
            as_of=AS_OF,
        )
    )
    second = to_json(
        build_report(
            load_sample_payload(),
            [Scenario("unique", 100.0)],
            rules=rules,
            catalog=catalog,
            as_of=AS_OF,
        )
    )
    assert first == second


def test_no_acceptable_offer_returns_explicit_empty_result(rules):
    customer = make_customer(churn_probability=0.1, clv_amount=10.0)
    candidates, rejected = evaluate_candidates([customer], load_catalog(), rules, AS_OF)
    assert candidates == []
    assert rejected
    assert any("churn_below_min" in item.reasons for item in rejected)
    assert any("clv_below_min" in item.reasons for item in rejected)


def test_simulation_never_engages_budget(sample_payload, rules, catalog):
    untouched = copy.deepcopy(sample_payload)
    report = build_report(
        sample_payload,
        [Scenario("base", 0.0, "telco"), Scenario("large", 1000.0, "telco")],
        rules=rules,
        catalog=catalog,
        as_of=AS_OF,
    )
    assert report["budget_engaged"] is False
    assert report["commitment"]["budget_committed"] == 0.0
    for scenario in report["scenarios"]:
        assert scenario["budget_engaged"] is False
        assert scenario["cost"]["budget_committed"] == 0.0
        assert scenario["stage"] == "T16_simulation"
        for selected in scenario["selected"]:
            assert selected["decision"] == "simulated_candidate_only"
            assert selected["cost"]["is_real_expense"] is False
            assert selected["requires_manager_approval"] is True
    assert sample_payload == untouched


def test_budget_cap_limits_selected_offers(sample_payload, rules, catalog):
    report = build_report(
        sample_payload,
        [Scenario("aucun_budget", 0.0, "telco"), Scenario("sans_plafond", None, "telco")],
        rules=rules,
        catalog=catalog,
        as_of=AS_OF,
    )
    zero, unlimited = report["scenarios"]
    assert zero["selected"] == []
    assert unlimited["selected"]
    assert unlimited["cost"]["simulated_total"] > 0
    assert unlimited["cost"]["remaining_simulated"] is None


def test_hypothetical_gain_is_flagged(sample_payload, rules, catalog):
    report = build_report(
        sample_payload,
        [Scenario("large", 1000.0, "telco"), Scenario("sans_budget", 0.0, "telco")],
        rules=rules,
        catalog=catalog,
        as_of=AS_OF,
    )
    item = report["scenarios"][0]["selected"][0]
    gain = item["hypothetical_gain"]
    assert gain["is_simulated"] is True
    assert gain["causal_effect_measured"] is False
    assert gain["basis"]
    assert gain["value"] == round(
        item["scores_used"]["clv_amount"] * gain["hypothetical_retention_lift"], 2
    )
    for comparison in report["comparisons"]:
        assert comparison["is_simulated"] is True
        assert comparison["causal_effect_measured"] is False


def test_scenario_comparison_reports_deltas(sample_payload, rules, catalog):
    report = build_report(
        sample_payload,
        [Scenario("reference", 0.0, "telco"), Scenario("budget", 1000.0, "telco")],
        rules=rules,
        catalog=catalog,
        as_of=AS_OF,
    )
    baseline, scenario = report["scenarios"]
    comparison = report["comparisons"][1]
    assert comparison["compared_to"] == "reference"
    assert comparison["delta_selected_count"] == len(scenario["selected"]) - len(baseline["selected"])
    assert comparison["delta_simulated_cost"] == scenario["cost"]["simulated_total"]
    assert comparison["delta_hypothetical_gain"] == scenario["hypothetical_gain"]["total"]


def test_fingerprint_tracks_rule_changes(rules, catalog):
    changed = replace(rules, ranking=replace(rules.ranking, weights={"risk": 0.5, "value": 0.3, "cost": 0.2}))
    assert rules_fingerprint(changed, catalog) != rules_fingerprint(rules, catalog)


def test_input_validation_requires_customers(sample_payload):
    invalid = copy.deepcopy(sample_payload)
    invalid.pop("customers")
    with pytest.raises(ValueError, match="customers"):
        parse_customers(invalid)


def test_scenario_parser(tmp_path):
    assert parse_scenario("base:none").budget_amount is None
    parsed = parse_scenario("budget_25:25:telco")
    assert parsed.name == "budget_25"
    assert parsed.budget_amount == 25.0
    assert parsed.source == "telco"
    with pytest.raises(Exception):
        parse_scenario("negatif:-1")

    assert ensure_outside_repo(tmp_path / "out.json") == (tmp_path / "out.json").resolve()
    with pytest.raises(ValueError, match="hors du dépôt"):
        ensure_outside_repo(REPOSITORY_ROOT / "rapport.json")


def test_cli_writes_report_outside_repo(tmp_path):
    output = tmp_path / "simulation.json"
    code = main(
        [
            "--input",
            str(HERE / "examples" / "sample_scores.json"),
            "--scenario",
            "reference:0:telco",
            "--scenario",
            "budget:100:telco",
            "--output",
            str(output),
        ]
    )
    assert code == 0
    content = json.loads(output.read_text(encoding="utf-8"))
    assert content["budget_engaged"] is False
    assert len(content["scenarios"]) == 2


def test_mlflow_logging_is_optional_and_traceable(monkeypatch, tmp_path):
    recorded: dict[str, Any] = {}

    class FakeRun:
        info = SimpleNamespace(run_id="run-123")

    class FakeContext:
        def __enter__(self):
            return FakeRun()

        def __exit__(self, *args):
            return None

    class FakeMlflow:
        @staticmethod
        def set_tracking_uri(uri):
            recorded["uri"] = uri

        @staticmethod
        def start_run(run_name):
            recorded["run_name"] = run_name
            return FakeContext()

        @staticmethod
        def log_params(params):
            recorded["params"] = params

        @staticmethod
        def log_metrics(metrics):
            recorded["metrics"] = metrics

        @staticmethod
        def log_dict(data, filename):
            recorded["artifact"] = (data, filename)

    monkeypatch.setenv("MLFLOW_TRACKING_URI", tmp_path.as_uri())
    monkeypatch.setitem(sys.modules, "mlflow", FakeMlflow)
    report = build_report(
        json.loads((HERE / "examples" / "sample_scores.json").read_text("utf-8")),
        [Scenario("base", 0.0, "telco")],
        as_of=AS_OF,
    )
    run_id = log_simulation("test_run", report)
    assert run_id == "run-123"
    assert recorded["run_name"] == "test_run"
    assert recorded["params"]["budget_engaged"] == "false"
    assert "base.simulated_cost" in recorded["metrics"]
    assert recorded["artifact"][1] == "offers_simulation.json"
