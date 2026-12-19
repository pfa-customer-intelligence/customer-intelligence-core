"""Vérifications T16 : offres invalides, reproductibilité et non-engagement."""
from __future__ import annotations

import argparse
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
    CHURN_COLUMNS,
    CLV_COLUMNS,
    ELIGIBILITY_REASONS,
    ONE_OFFER_PER_CUSTOMER,
    SEGMENT_COLUMNS,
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
SAMPLE_PATH = HERE / "examples" / "sample_scores.json"
AS_OF = date(2026, 12, 19)


@pytest.fixture
def rules():
    return load_rules()


@pytest.fixture
def catalog():
    return load_catalog()


def load_sample_payload() -> dict[str, Any]:
    return json.loads(SAMPLE_PATH.read_text(encoding="utf-8"))


@pytest.fixture
def sample_payload() -> dict[str, Any]:
    return load_sample_payload()


def make_customer(**overrides: Any) -> CustomerContext:
    fields: dict[str, Any] = {
        "customer_key": "telco:0001",
        "source": "telco",
        "prediction_at": date(2026, 12, 10),
        "probability": 0.82,
        "eligibility_reason": None,
        "model_version": "churn_v1",
        "data_origin": "synthetic",
        "has_clv": True,
        "revenue_clv": 420.0,
        "clv_as_of": date(2026, 12, 10),
        "amount_unit": "source",
        "unavailable_reason": None,
        "clv_version": "clv_v1",
        "segment": "high_risk_high_value",
        "active": True,
        "proposal_in_progress": False,
        "last_action_at": date(2026, 6, 1),
    }
    fields.update(overrides)
    return CustomerContext(**fields)


def make_offer(
    offer_id: str = "test_offer",
    *,
    valid_from: str = "2026-01-01",
    valid_until: str = "2027-12-31",
    sources: tuple[str, ...] = ("telco",),
    cost: float | dict[str, float] = 10.0,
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
        "cost": cost if isinstance(cost, dict) else {source: cost for source in sources},
        "currency": "source",
        "hypothetical_retention_lift": lift,
        "assumption": "Hypothèse de simulation, effet non mesuré.",
        "conditions": conditions
        if conditions is not None
        else {"churn_min": 0.5, "clv_min": {source: 100.0 for source in sources}},
    }
    return Offer.from_dict(raw)


def make_catalog(*offers: Offer) -> Catalog:
    catalog = Catalog.from_dict(
        {
            "schema_version": CATALOG_SCHEMA_VERSION,
            "catalog_version": "test_catalog_v1",
            "effective_from": "2026-01-01",
            "offers": [offer.as_dict() for offer in offers],
        }
    )
    # as_dict() n'expose pas les conditions : on garde les offres telles quelles.
    return replace(catalog, offers=tuple(offers))


def make_payload(
    *,
    source: str = "telco",
    data_origin: str = "synthetic",
    clv_origin: str | None = None,
    prediction_at: str = "2026-12-10",
    clv_as_of: str = "2026-12-10",
) -> dict[str, Any]:
    """Entrée minimale à deux clients, aux colonnes exactes des sorties T11/T13/T15."""
    keys = [f"{source}:0001", f"{source}:0002"]
    return {
        "schema_version": "offers_input_v1",
        "as_of": "2026-12-19",
        "is_simulated": True,
        "provenance": "test synthétique",
        "churn": [
            {
                "customer_key": key,
                "prediction_at": prediction_at,
                "probability": 0.8,
                "data_origin": data_origin,
                "eligibility_reason": None,
                "model_version": "churn_v1",
            }
            for key in keys
        ],
        "clv": [
            {
                "customer_key": key,
                "as_of": clv_as_of,
                "revenue_clv": 500.0,
                "amount_unit": "source",
                "data_origin": clv_origin or data_origin,
                "unavailable_reason": None,
                "clv_version": "clv_v1",
            }
            for key in keys
        ],
        "segments": [{"customer_key": key, "segment": "high_risk_high_value"} for key in keys],
        "customer_state": [
            {
                "customer_key": key,
                "active": True,
                "proposal_in_progress": False,
                "last_action_at": "2026-06-01",
            }
            for key in keys
        ],
    }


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
    customer = make_customer(probability=None, revenue_clv=None)
    eligible, reasons = evaluate_offer(customer, make_offer(), rules, AS_OF)
    assert eligible is False
    assert "no_churn_score" in reasons
    assert "no_clv" in reasons
    assert "churn_below_min" not in reasons
    assert "clv_below_min" not in reasons
    candidates, rejected = evaluate_candidates([customer], make_catalog(make_offer()), rules, AS_OF)
    assert candidates == []
    assert rejected[0].reasons


def test_threshold_boundaries_are_inclusive(rules):
    offer = make_offer(conditions={"churn_min": 0.8, "clv_min": {"telco": 420.0}})
    customer = make_customer(probability=0.8, revenue_clv=420.0)
    eligible, reasons = evaluate_offer(customer, offer, rules, AS_OF)
    assert eligible is True
    assert reasons == ()


def test_unsupported_sources_are_diagnosed_and_rejected(rules):
    assert assess_source_support("telco")["supported"] is True
    amex = assess_source_support("amex")
    assert amex["supported"] is False
    assert "défaut" in amex["reason"]

    offer = make_offer(sources=("amex",))
    customer = make_customer(customer_key="amex:0001", source="amex")
    eligible, reasons = evaluate_offer(customer, offer, rules, AS_OF)
    assert eligible is False
    assert "source_not_supported" in reasons
    assert set(ELIGIBILITY_REASONS) >= set(reasons)


def test_source_and_currency_are_isolated(rules):
    offer = make_offer(sources=("telco",))
    kkbox = make_customer(customer_key="kkbox:0001", source="kkbox")
    _, reasons = evaluate_offer(kkbox, offer, rules, AS_OF)
    assert "source_not_allowed" in reasons

    foreign = make_customer(amount_unit="EUR")
    _, reasons = evaluate_offer(foreign, offer, rules, AS_OF)
    assert "unsupported_currency" in reasons


def test_in_progress_stale_and_recent_actions_block_trigger(rules):
    offer = make_offer()
    _, in_progress = evaluate_offer(make_customer(proposal_in_progress=True), offer, rules, AS_OF)
    assert "proposal_in_progress" in in_progress

    _, stale = evaluate_offer(make_customer(prediction_at=date(2026, 10, 1)), offer, rules, AS_OF)
    assert "stale_score" in stale

    _, recent = evaluate_offer(make_customer(last_action_at=date(2026, 12, 1)), offer, rules, AS_OF)
    assert "recent_action" in recent


def test_ranking_is_deterministic_and_penalizes_cost(rules, catalog):
    customer = make_customer()
    candidates, _ = evaluate_candidates([customer], catalog, rules, AS_OF)
    ranked = rank_candidates(candidates, rules)
    assert ranked[0].offer.id == "loyalty_bonus_5"
    assert ranked[-1].offer.id == "retention_credit_25"

    reports = [
        to_json(
            build_report(
                load_sample_payload(),
                [Scenario("unique", 100.0, "telco")],
                rules=rules,
                catalog=catalog,
                as_of=AS_OF,
            )
        )
        for _ in range(2)
    ]
    assert reports[0] == reports[1]


def test_no_acceptable_offer_returns_explicit_empty_result(rules):
    customer = make_customer(probability=0.1, revenue_clv=10.0)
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
        [
            Scenario("aucun_budget", 0.0, "telco"),
            Scenario("budget_25", 25.0, "telco"),
            Scenario("sans_plafond", None, "telco"),
        ],
        rules=rules,
        catalog=catalog,
        as_of=AS_OF,
    )
    zero, capped, unlimited = report["scenarios"]
    assert zero["selected"] == []
    assert capped["cost"]["simulated_total"] <= 25.0
    assert len(capped["selected"]) < len(unlimited["selected"])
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
        item["scores_used"]["revenue_clv"] * gain["hypothetical_retention_lift"], 2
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
    kkbox_bounds = dict(rules.ranking.value_bounds, kkbox=(0.0, 2500.0))
    per_source = replace(rules, ranking=replace(rules.ranking, value_bounds=kkbox_bounds))
    assert rules_fingerprint(per_source, catalog) != rules_fingerprint(rules, catalog)


def test_input_validation_requires_customers(sample_payload):
    invalid = copy.deepcopy(sample_payload)
    invalid["churn"] = []
    with pytest.raises(ValueError, match="churn"):
        parse_customers(invalid)


def test_scenario_parser(tmp_path):
    assert parse_scenario("base:none:telco").budget_amount is None
    parsed = parse_scenario("budget_25:25:telco")
    assert parsed.name == "budget_25"
    assert parsed.budget_amount == 25.0
    assert parsed.source == "telco"
    with pytest.raises(argparse.ArgumentTypeError):
        parse_scenario("negatif:-1:telco")

    assert ensure_outside_repo(tmp_path / "out.json") == (tmp_path / "out.json").resolve()
    with pytest.raises(ValueError, match="hors du dépôt"):
        ensure_outside_repo(REPOSITORY_ROOT / "rapport.json")


def test_cli_writes_report_outside_repo(tmp_path):
    output = tmp_path / "simulation.json"
    code = main(
        [
            "--input",
            str(SAMPLE_PATH),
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
    report = build_report(load_sample_payload(), [Scenario("base", 0.0, "telco")], as_of=AS_OF)
    run_id = log_simulation("test_run", report)
    assert run_id == "run-123"
    assert recorded["run_name"] == "test_run"
    assert recorded["params"]["budget_engaged"] == "false"
    assert "base.simulated_cost" in recorded["metrics"]
    assert recorded["artifact"][1] == "offers_simulation.json"


# Décision 1 : entrées = sorties T11/T13/T15 réelles, nuls jamais remplacés par 0.


def test_parquet_outputs_with_exact_t11_t13_t15_columns_are_read(tmp_path, rules, catalog):
    pd = pytest.importorskip("pandas")
    pytest.importorskip("pyarrow")
    prediction_at = pd.Timestamp("2026-12-10")
    churn = pd.DataFrame(
        {
            "customer_key": ["telco:0001", "telco:0002", "telco:0003", "telco:0004"],
            "prediction_at": [prediction_at] * 4,
            "probability": [0.82, float("nan"), 0.7, 0.75],
            "data_origin": ["synthetic"] * 4,
            "eligibility_reason": [None, "no_features", None, None],
            "model_version": ["churn_v1"] * 4,
        }
    )
    clv = pd.DataFrame(
        {
            "customer_key": ["telco:0001", "telco:0002", "telco:0003"],
            "as_of": [prediction_at] * 3,
            "revenue_clv": [420.0, 300.0, float("nan")],
            "amount_unit": ["source"] * 3,
            "data_origin": ["synthetic"] * 3,
            "unavailable_reason": [None, None, "horizon_beyond_follow_up"],
            "clv_version": ["clv_v1"] * 3,
        }
    )
    segments = pd.DataFrame(
        {
            "customer_key": ["telco:0001", "telco:0002", "telco:0003", "telco:0004"],
            "segment": ["high_risk_high_value", "unscored", "unscored", "unscored"],
        }
    )
    assert tuple(churn.columns) == CHURN_COLUMNS
    assert tuple(clv.columns) == CLV_COLUMNS
    assert tuple(segments.columns) == SEGMENT_COLUMNS
    for name, frame in (("churn", churn), ("clv", clv), ("segments", segments)):
        frame.to_parquet(tmp_path / f"{name}.parquet", index=False)
    state = [
        {"customer_key": key, "active": True, "proposal_in_progress": False, "last_action_at": "2026-06-01"}
        for key in churn["customer_key"]
    ]
    payload = {
        "as_of": "2026-12-19",
        "is_simulated": True,
        "churn": pd.read_parquet(tmp_path / "churn.parquet"),
        "clv": pd.read_parquet(tmp_path / "clv.parquet"),
        "segments": pd.read_parquet(tmp_path / "segments.parquet"),
        "customer_state": state,
    }

    report = build_report(payload, [Scenario("telco", None, "telco")], rules=rules, catalog=catalog)
    scenario = report["scenarios"][0]
    assert [item["customer_key"] for item in scenario["selected"]] == ["telco:0001"]
    used = scenario["selected"][0]["scores_used"]
    assert used["probability"] == 0.82
    assert used["revenue_clv"] == 420.0
    assert used["prediction_at"] == used["as_of"] == "2026-12-10"
    reasons = {(item["customer_key"], item["offer_id"]): item["reasons"] for item in scenario["rejected"]}
    assert "no_churn_score" in reasons[("telco:0002", "loyalty_bonus_5")]
    assert "clv_unavailable:horizon_beyond_follow_up" in reasons[("telco:0003", "loyalty_bonus_5")]
    assert "no_clv" in reasons[("telco:0004", "loyalty_bonus_5")]
    for key in ("telco:0002", "telco:0003", "telco:0004"):
        assert "churn_below_min" not in reasons[(key, "loyalty_bonus_5")]
        assert "clv_below_min" not in reasons[(key, "loyalty_bonus_5")]


def test_former_field_names_are_refused():
    payload = {
        "as_of": "2026-12-19",
        "customers": [{"customer_id": "telco:0001", "churn_probability": 0.8, "clv_amount": 400.0}],
    }
    with pytest.raises(ValueError, match="churn"):
        parse_customers(payload)
    renamed = make_payload()
    renamed["churn"][0]["churn_probability"] = renamed["churn"][0].pop("probability")
    with pytest.raises(ValueError, match="colonnes manquantes"):
        parse_customers(renamed)
    with pytest.raises(ValueError, match="segments inconnus"):
        make_offer(conditions={"segments": ["high", "critical"]})


# Décision 2 : contrôles T15 §5 (source, date, data_origin, clés uniques).


def test_mixed_observed_and_synthetic_inputs_are_refused():
    payload = make_payload(data_origin="observed", clv_origin="synthetic")
    with pytest.raises(ValueError, match="data_origin"):
        parse_customers(payload)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda p: p["clv"][0].update(customer_key="kkbox:0001"), "une seule source"),
        (lambda p: p.update(make_payload(clv_as_of="2026-12-11")), "prediction_at"),
        (lambda p: p["segments"].append(dict(p["segments"][0])), "dupliquée"),
    ],
)
def test_incompatible_inputs_are_refused(mutate, message):
    payload = make_payload()
    mutate(payload)
    with pytest.raises(ValueError, match=message):
        parse_customers(payload)


def test_cli_reports_refusal_reason(tmp_path):
    source = tmp_path / "input.json"
    source.write_text(json.dumps(make_payload(data_origin="observed", clv_origin="synthetic")), "utf-8")
    output = tmp_path / "refus.json"
    code = main(["--input", str(source), "--scenario", "telco:100:telco", "--output", str(output)])
    assert code == 2
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["status"] == "refused"
    assert "data_origin" in report["refusal_reason"]
    assert report["budget_engaged"] is False


# Décision 3 : un budget porte sur une seule source.


def test_scenario_without_source_is_refused(tmp_path):
    with pytest.raises(ValueError, match="source est obligatoire"):
        Scenario("sans_source", 100.0, None)
    with pytest.raises(ValueError, match="source est obligatoire"):
        Scenario("vide", 100.0, " ")
    for text in ("budget:100", "budget:100:", "budget:100:telco:kkbox"):
        with pytest.raises(argparse.ArgumentTypeError, match="source obligatoire"):
            parse_scenario(text)
    with pytest.raises(SystemExit):
        main(["--scenario", "budget:100", "--output", str(tmp_path / "out.json")])


def test_budgets_and_comparisons_stay_within_one_source(rules, catalog):
    report = build_report(
        make_payload(),
        [
            Scenario("telco_ref", 0.0, "telco"),
            Scenario("kkbox_ref", 0.0, "kkbox"),
            Scenario("telco_100", 100.0, "telco"),
            Scenario("kkbox_100", 100.0, "kkbox"),
        ],
        rules=rules,
        catalog=catalog,
        as_of=AS_OF,
    )
    for scenario in report["scenarios"]:
        assert {item["source"] for item in scenario["selected"]} <= {scenario["source"]}
    compared = {item["scenario"]: item["compared_to"] for item in report["comparisons"]}
    assert compared == {
        "telco_ref": "telco_ref",
        "kkbox_ref": "kkbox_ref",
        "telco_100": "telco_ref",
        "kkbox_100": "kkbox_ref",
    }
    assert all(item["source"] in item["scenario"] for item in report["comparisons"])
    assert "simulated_total" not in report["commitment"]


# Décision 4 : au plus une offre par client et par scénario.


def test_customer_gets_at_most_one_offer(sample_payload, rules, catalog):
    report = build_report(sample_payload, [Scenario("large", None, "telco")], rules=rules, catalog=catalog)
    scenario = report["scenarios"][0]
    keys = [item["customer_key"] for item in scenario["selected"]]
    assert len(keys) == len(set(keys))
    customers = parse_customers(sample_payload)
    candidates, _ = evaluate_candidates(customers, catalog, rules, AS_OF)
    retained = {(item["customer_key"], item["offer_id"]) for item in scenario["selected"]}
    others = {(c.customer.customer_key, c.offer.id) for c in candidates} - retained
    assert others
    assert {(item["customer_key"], item["offer_id"]) for item in scenario["not_selected"]} == others
    assert all(item["reasons"] == [ONE_OFFER_PER_CUSTOMER] for item in scenario["not_selected"])


def test_best_ranked_offer_that_fits_remaining_budget_is_kept(rules):
    no_cost_weight = replace(
        rules, ranking=replace(rules.ranking, weights={"risk": 0.5, "value": 0.5, "cost": 0.0})
    )
    premium = make_offer("a_premium", cost=30.0)
    basic = make_offer("b_basic", cost=5.0)
    catalog = make_catalog(premium, basic)
    payload = make_payload()
    payload["churn"] = payload["churn"][:1]

    report = build_report(
        payload,
        [Scenario("serre", 10.0, "telco"), Scenario("large", 100.0, "telco")],
        rules=no_cost_weight,
        catalog=catalog,
        as_of=AS_OF,
    )
    tight, large = report["scenarios"]
    assert [item["offer_id"] for item in tight["selected"]] == ["b_basic"]
    assert [item["offer_id"] for item in tight["not_selected"]] == ["a_premium"]
    assert [item["offer_id"] for item in large["selected"]] == ["a_premium"]
    assert [item["offer_id"] for item in large["not_selected"]] == ["b_basic"]


# Décision 5 : seuils et bornes de valeur/coût par source, dans l'unité de la source.


def test_value_thresholds_and_bounds_are_per_source(rules, catalog):
    discount = next(offer for offer in catalog.offers if offer.id == "retention_discount_10")
    assert set(discount.clv_min) == {"telco", "kkbox"}
    assert set(rules.ranking.value_bounds) == set(rules.ranking.cost_bounds) == {"telco", "kkbox"}

    telco = make_customer(revenue_clv=400.0)
    kkbox = make_customer(customer_key="kkbox:0001", source="kkbox", revenue_clv=400.0)
    assert "clv_below_min" not in evaluate_offer(telco, discount, rules, AS_OF)[1]
    assert "clv_below_min" in evaluate_offer(kkbox, discount, rules, AS_OF)[1]

    loyalty = next(offer for offer in catalog.offers if offer.id == "loyalty_bonus_5")
    candidates, _ = evaluate_candidates([telco, kkbox], make_catalog(loyalty), rules, AS_OF)
    values = {c.customer.source: c.normalized_value for c in rank_candidates(candidates, rules)}
    assert values["telco"] == round(400.0 / rules.ranking.value_bounds["telco"][1], rules.ranking.round_digits)
    assert values["kkbox"] == round(400.0 / rules.ranking.value_bounds["kkbox"][1], rules.ranking.round_digits)

    with pytest.raises(ValueError, match="par source"):
        make_offer(conditions={"clv_min": 100.0})
    with pytest.raises(ValueError, match="manquant pour les sources"):
        make_offer(sources=("telco", "kkbox"), conditions={"clv_min": {"telco": 100.0}})
    telco_only = replace(rules, ranking=replace(rules.ranking, value_bounds={"telco": (0.0, 1000.0)}))
    with pytest.raises(ValueError, match="kkbox"):
        rank_candidates(candidates, telco_only)


# Coût des offres par source, dans l'unité de la source.


def test_offer_cost_is_used_in_the_scenario_source_unit(rules):
    offer = make_offer(sources=("telco", "kkbox"), cost={"telco": 5.0, "kkbox": 40.0})
    catalog = make_catalog(offer)
    telco = make_customer()
    kkbox = make_customer(customer_key="kkbox:0001", source="kkbox")
    candidates, rejected = evaluate_candidates([telco, kkbox], catalog, rules, AS_OF)
    assert rejected == []
    costs = {c.customer.source: c.normalized_cost for c in rank_candidates(candidates, rules)}
    assert costs["telco"] == round(5.0 / rules.ranking.cost_bounds["telco"][1], rules.ranking.round_digits)
    assert costs["kkbox"] == round(40.0 / rules.ranking.cost_bounds["kkbox"][1], rules.ranking.round_digits)

    for source, budget, expected in (("telco", 5.0, 5.0), ("kkbox", 39.0, None), ("kkbox", 40.0, 40.0)):
        report = build_report(
            make_payload(source=source),
            [Scenario(source, budget, source)],
            rules=rules,
            catalog=catalog,
            as_of=AS_OF,
        )
        scenario = report["scenarios"][0]
        amounts = [item["cost"]["amount"] for item in scenario["selected"]]
        assert amounts == ([] if expected is None else [expected])
        assert scenario["cost"]["simulated_total"] == sum(amounts)


def test_shared_offer_cost_is_refused():
    raw = make_offer().as_dict()
    raw["cost"] = 10.0
    with pytest.raises(ValueError, match="cost doit être défini par source"):
        Offer.from_dict(raw)
    with pytest.raises(ValueError, match="cost doit être >= 0"):
        make_offer(sources=("telco", "kkbox"), cost={"telco": 5.0, "kkbox": -1.0})


def test_offer_without_cost_for_the_source_is_discarded(rules):
    offer = make_offer(sources=("telco", "kkbox"), cost={"telco": 5.0})
    eligible, reasons = evaluate_offer(
        make_customer(customer_key="kkbox:0001", source="kkbox"), offer, rules, AS_OF
    )
    assert eligible is False
    assert reasons == ("cost_not_defined_for_source",)
    assert evaluate_offer(make_customer(), offer, rules, AS_OF) == (True, ())

    report = build_report(
        make_payload(source="kkbox"),
        [Scenario("kkbox", None, "kkbox")],
        rules=rules,
        catalog=make_catalog(offer),
        as_of=AS_OF,
    )
    scenario = report["scenarios"][0]
    assert scenario["selected"] == []
    assert {tuple(item["reasons"]) for item in scenario["rejected"]} == {("cost_not_defined_for_source",)}
