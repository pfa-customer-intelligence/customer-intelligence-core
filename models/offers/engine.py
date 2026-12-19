"""Moteur d'éligibilité, classement et simulation budgétaire (T16).

La simulation est pure : elle ne réserve aucun budget, ne crée aucune proposition
et ne modifie pas ses entrées. Tout gain affiché porte une hypothèse simulée et
n'est pas présenté comme un effet causal mesuré.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date
from typing import Any, Mapping, Sequence

from .rules import (
    Catalog,
    Offer,
    Rules,
    fingerprint,
    load_catalog,
    load_rules,
    parse_date,
    rules_fingerprint,
)

OFFERS_INPUT_SCHEMA = "offers_input_v1"
SIMULATION_SCHEMA = "offers_simulation_v1"
SUPPORTED_POLICIES = frozenset({"rank_greedy"})

# Seuls les périmètres disposant à la fois d'un churn et d'une CLV exploitables
# alimentent les scénarios intégrés T16 (T11 + T13). Le défaut AmEx n'est pas un
# churn et les transactions bancaires n'ont pas de CLV validée.
SUPPORTED_SOURCES = {
    "telco": "churn T11 et CLV T13 exploitables",
    "kkbox": "churn T11 et revenu T13 exploitables",
}
UNSUPPORTED_SOURCES = {
    "amex": "score de défaut uniquement : jamais utilisé comme score de résiliation",
    "bank": "ni churn ni CLV validée : pas de scénario de rétention",
}

ELIGIBILITY_REASONS = (
    "offer_not_yet_valid",
    "offer_expired",
    "source_not_allowed",
    "source_not_supported",
    "unsupported_currency",
    "missing_churn_score",
    "missing_churn_model_version",
    "missing_clv",
    "missing_clv_model_version",
    "missing_score_date",
    "customer_inactive",
    "missing_proposal_state",
    "proposal_in_progress",
    "churn_below_min",
    "churn_above_max",
    "clv_below_min",
    "missing_risk_segment",
    "risk_segment_not_allowed",
    "missing_value_segment",
    "value_segment_not_allowed",
    "score_in_future",
    "stale_score",
    "missing_last_action_date",
    "last_action_in_future",
    "recent_action",
)


def assess_source_support(source: str) -> dict[str, Any]:
    """Diagnostic de périmètre, sans lever d'erreur (convention segmentation)."""
    scope = str(source).strip()
    if scope in SUPPORTED_SOURCES:
        return {"supported": True, "source": scope, "reason": SUPPORTED_SOURCES[scope]}
    reason = UNSUPPORTED_SOURCES.get(
        scope, "périmètre non déclaré comme disposant d'un churn et d'une CLV exploitables"
    )
    return {"supported": False, "source": scope, "reason": reason}


def _optional_date(value: Any, field: str) -> date | None:
    if value is None or value == "":
        return None
    return parse_date(value, field)


def _optional_float(value: Any, field: str) -> float | None:
    if value is None or value == "":
        return None
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field} doit être fini")
    return number


@dataclass(frozen=True)
class CustomerContext:
    """Instantané client avec les scores T11/T13 nécessaires au moteur."""

    customer_id: str
    source: str
    active: bool | None
    churn_probability: float | None
    churn_model_version: str | None
    clv_amount: float | None
    clv_model_version: str | None
    score_at: date | None
    clv_currency: str = "source"
    amount_unit: str = "source"
    data_origin: str | None = None
    clv_horizon_months: int | None = None
    risk_segment: str | None = None
    value_segment: str | None = None
    proposal_in_progress: bool | None = False
    last_action_at: date | None = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "CustomerContext":
        source = str(raw.get("source", "")).strip()
        customer_id = str(raw.get("customer_id", "")).strip()
        if not source or not customer_id:
            raise ValueError("customer_id et source sont obligatoires")
        if not customer_id.startswith(f"{source}:"):
            raise ValueError(
                f"customer_id {customer_id!r} doit être préfixé par la source {source!r} (DAT-01)"
            )
        active = raw.get("active")
        if active is not None:
            active = bool(active)
        in_progress = raw.get("proposal_in_progress", False)
        if in_progress is not None:
            in_progress = bool(in_progress)
        horizon = raw.get("clv_horizon_months")
        return cls(
            customer_id=customer_id,
            source=source,
            active=active,
            churn_probability=_optional_float(raw.get("churn_probability"), "churn_probability"),
            churn_model_version=str(raw.get("churn_model_version") or "").strip() or None,
            clv_amount=_optional_float(raw.get("clv_amount"), "clv_amount"),
            clv_model_version=str(raw.get("clv_model_version") or "").strip() or None,
            score_at=_optional_date(raw.get("score_at"), "score_at"),
            clv_currency=str(raw.get("clv_currency", "source")).strip() or "source",
            amount_unit=str(raw.get("amount_unit", "source")).strip() or "source",
            data_origin=str(raw.get("data_origin") or "").strip() or None,
            clv_horizon_months=None if horizon in (None, "") else int(horizon),
            risk_segment=str(raw.get("risk_segment") or "").strip() or None,
            value_segment=str(raw.get("value_segment") or "").strip() or None,
            proposal_in_progress=in_progress,
            last_action_at=_optional_date(raw.get("last_action_at"), "last_action_at"),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "customer_id": self.customer_id,
            "source": self.source,
            "active": self.active,
            "churn_probability": self.churn_probability,
            "churn_model_version": self.churn_model_version,
            "clv_amount": self.clv_amount,
            "clv_model_version": self.clv_model_version,
            "clv_currency": self.clv_currency,
            "amount_unit": self.amount_unit,
            "data_origin": self.data_origin,
            "clv_horizon_months": self.clv_horizon_months,
            "score_at": self.score_at.isoformat() if self.score_at else None,
            "risk_segment": self.risk_segment,
            "value_segment": self.value_segment,
            "proposal_in_progress": self.proposal_in_progress,
            "last_action_at": self.last_action_at.isoformat() if self.last_action_at else None,
        }


@dataclass(frozen=True)
class RejectedOffer:
    """Offre écartée avec des motifs explicites."""

    customer_id: str
    offer_id: str
    reasons: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "customer_id": self.customer_id,
            "offer_id": self.offer_id,
            "reasons": list(self.reasons),
            "eligible": False,
        }


@dataclass(frozen=True)
class Candidate:
    """Offre admissible, prête pour le classement."""

    customer: CustomerContext
    offer: Offer
    normalized_risk: float
    normalized_value: float
    normalized_cost: float
    score: float

    def as_selection(self, rank: int, rules: Rules) -> dict[str, Any]:
        gain = round(self.customer.clv_amount * self.offer.hypothetical_retention_lift, 2)
        return {
            "rank": rank,
            "customer_id": self.customer.customer_id,
            "source": self.customer.source,
            "offer_id": self.offer.id,
            "offer_version": self.offer.version,
            "catalog_version": None,
            "score": self.score,
            "score_components": {
                "risk": self.normalized_risk,
                "value": self.normalized_value,
                "cost": self.normalized_cost,
            },
            "cost": {
                "amount": round(self.offer.cost, 2),
                "currency": "source",
                "is_real_expense": False,
            },
            "scores_used": {
                "churn_probability": self.customer.churn_probability,
                "churn_model_version": self.customer.churn_model_version,
                "clv_amount": self.customer.clv_amount,
                "clv_model_version": self.customer.clv_model_version,
                "score_at": self.customer.score_at.isoformat() if self.customer.score_at else None,
                "data_origin": self.customer.data_origin,
            },
            "hypothetical_gain": {
                "value": gain,
                "currency": "source",
                "is_simulated": True,
                "causal_effect_measured": False,
                "basis": self.offer.assumption,
                "hypothetical_retention_lift": self.offer.hypothetical_retention_lift,
            },
            "decision": "simulated_candidate_only",
            "requires_manager_approval": True,
            "ranking_version": rules.rules_version,
        }


@dataclass(frozen=True)
class Scenario:
    """Scénario de comparaison : budget, périmètre source et politique."""

    name: str
    budget_amount: float | None
    source: str | None = None
    policy: str = "rank_greedy"

    def __post_init__(self) -> None:
        if not str(self.name).strip():
            raise ValueError("Le scénario doit avoir un nom")
        if self.budget_amount is not None:
            budget = float(self.budget_amount)
            if not math.isfinite(budget) or budget < 0:
                raise ValueError("budget_amount doit être fini et >= 0")
            object.__setattr__(self, "budget_amount", budget)
        source = str(self.source).strip() if self.source is not None else None
        object.__setattr__(self, "source", source or None)
        if self.policy not in SUPPORTED_POLICIES:
            raise ValueError(f"Politique non prise en charge: {self.policy!r}")


def parse_customers(payload: Mapping[str, Any]) -> tuple[CustomerContext, ...]:
    """Valide et convertit la section ``customers`` d'une entrée JSON."""
    raw_customers = payload.get("customers")
    if not isinstance(raw_customers, list) or not raw_customers:
        raise ValueError("Le champ customers doit être une liste non vide")
    return tuple(CustomerContext.from_dict(item) for item in raw_customers)


def evaluate_offer(
    customer: CustomerContext,
    offer: Offer,
    rules: Rules,
    as_of: date,
) -> tuple[bool, tuple[str, ...]]:
    """Applique les conditions d'éligibilité et renvoie tous les motifs d'écart."""
    reasons: list[str] = []

    if offer.valid_from > as_of:
        reasons.append("offer_not_yet_valid")
    if as_of > offer.valid_until:
        reasons.append("offer_expired")
    if customer.source not in offer.sources:
        reasons.append("source_not_allowed")
    if not assess_source_support(customer.source)["supported"]:
        reasons.append("source_not_supported")
    if customer.amount_unit != "source" or customer.clv_currency != "source":
        reasons.append("unsupported_currency")

    if customer.churn_probability is None:
        reasons.append("missing_churn_score")
    if not customer.churn_model_version:
        reasons.append("missing_churn_model_version")
    if customer.clv_amount is None:
        reasons.append("missing_clv")
    if not customer.clv_model_version:
        reasons.append("missing_clv_model_version")
    if customer.score_at is None:
        reasons.append("missing_score_date")
    if customer.active is not True and offer.active_required:
        reasons.append("customer_inactive")
    if customer.proposal_in_progress is None and offer.exclude_in_progress:
        reasons.append("missing_proposal_state")
    if customer.proposal_in_progress is True and offer.exclude_in_progress:
        reasons.append("proposal_in_progress")

    churn = customer.churn_probability
    clv = customer.clv_amount
    if churn is not None and offer.churn_min is not None and churn < offer.churn_min:
        reasons.append("churn_below_min")
    if churn is not None and offer.churn_max is not None and churn > offer.churn_max:
        reasons.append("churn_above_max")
    if clv is not None and offer.clv_min is not None and clv < offer.clv_min:
        reasons.append("clv_below_min")

    if offer.risk_segments:
        if not customer.risk_segment:
            reasons.append("missing_risk_segment")
        elif customer.risk_segment not in offer.risk_segments:
            reasons.append("risk_segment_not_allowed")
    if offer.value_segments:
        if not customer.value_segment:
            reasons.append("missing_value_segment")
        elif customer.value_segment not in offer.value_segments:
            reasons.append("value_segment_not_allowed")

    max_age = offer.max_score_age_days
    if max_age is None:
        max_age = int(rules.eligibility_defaults.get("max_score_age_days", 30))
    if customer.score_at is not None:
        age_days = (as_of - customer.score_at).days
        if age_days < 0:
            reasons.append("score_in_future")
        elif age_days > max_age:
            reasons.append("stale_score")

    min_days = offer.min_days_since_last_action
    if min_days is None:
        min_days = int(rules.eligibility_defaults.get("min_days_since_last_action", 90))
    if min_days > 0:
        if customer.last_action_at is None:
            reasons.append("missing_last_action_date")
        else:
            delay = (as_of - customer.last_action_at).days
            if delay < 0:
                reasons.append("last_action_in_future")
            elif delay < min_days:
                reasons.append("recent_action")

    return not reasons, tuple(reasons)


def evaluate_candidates(
    customers: Sequence[CustomerContext],
    catalog: Catalog,
    rules: Rules,
    as_of: date,
) -> tuple[list[Candidate], list[RejectedOffer]]:
    """Filtre les offres du catalogue pour chaque client."""
    candidates: list[Candidate] = []
    rejected: list[RejectedOffer] = []
    for customer in customers:
        for offer in catalog.offers:
            eligible, reasons = evaluate_offer(customer, offer, rules, as_of)
            if eligible:
                candidates.append(
                    Candidate(
                        customer=customer,
                        offer=offer,
                        normalized_risk=0.0,
                        normalized_value=0.0,
                        normalized_cost=0.0,
                        score=0.0,
                    )
                )
            else:
                rejected.append(RejectedOffer(customer.customer_id, offer.id, reasons))
    return candidates, rejected


def _normalize(value: float, bounds: tuple[float, float]) -> float:
    low, high = bounds
    if high == low:
        return 0.0
    return min(1.0, max(0.0, (value - low) / (high - low)))


def rank_candidates(candidates: Sequence[Candidate], rules: Rules) -> list[Candidate]:
    """Classe les offres avec la formule versionnée (NBO-02)."""
    ranking = rules.ranking
    scored: list[Candidate] = []
    for candidate in candidates:
        risk = _normalize(candidate.customer.churn_probability, ranking.risk_bounds)
        value = _normalize(candidate.customer.clv_amount, ranking.value_bounds)
        cost = _normalize(candidate.offer.cost, ranking.cost_bounds)
        raw_score = (
            ranking.weights["risk"] * risk
            + ranking.weights["value"] * value
            - ranking.weights["cost"] * cost
        )
        scored.append(
            Candidate(
                customer=candidate.customer,
                offer=candidate.offer,
                normalized_risk=round(risk, ranking.round_digits),
                normalized_value=round(value, ranking.round_digits),
                normalized_cost=round(cost, ranking.round_digits),
                score=round(raw_score, ranking.round_digits),
            )
        )
    return sorted(
        scored,
        key=lambda item: (-item.score, item.customer.customer_id, item.offer.id),
    )


def _select(
    ranked: Sequence[Candidate],
    scenario: Scenario,
    rules: Rules,
    catalog: Catalog,
) -> list[dict[str, Any]]:
    """Sélection simulée sous contrainte de budget, sans engagement."""
    remaining = scenario.budget_amount
    selected: list[dict[str, Any]] = []
    for index, candidate in enumerate(ranked, start=1):
        if remaining is not None and candidate.offer.cost > remaining:
            continue
        item = candidate.as_selection(index, rules)
        item["catalog_version"] = catalog.catalog_version
        selected.append(item)
        if remaining is not None:
            remaining -= round(candidate.offer.cost, 2)
    return selected


def simulate(
    customers: Sequence[CustomerContext],
    scenarios: Sequence[Scenario],
    catalog: Catalog,
    rules: Rules,
    as_of: date,
) -> list[dict[str, Any]]:
    """Exécute les scénarios et renvoie des résultats structurés, sans effet de bord."""
    names = [scenario.name for scenario in scenarios]
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise ValueError(f"Noms de scénarios dupliqués: {duplicates}")

    results: list[dict[str, Any]] = []
    for scenario in scenarios:
        scoped = [
            customer
            for customer in customers
            if scenario.source is None or customer.source == scenario.source
        ]
        candidates, rejected = evaluate_candidates(scoped, catalog, rules, as_of)
        ranked = rank_candidates(candidates, rules)
        selected = _select(ranked, scenario, rules, catalog)
        simulated_cost = round(sum(item["cost"]["amount"] for item in selected), 2)
        hypothetical_total = round(
            sum(item["hypothetical_gain"]["value"] for item in selected), 2
        )
        remaining = None
        if scenario.budget_amount is not None:
            remaining = round(scenario.budget_amount - simulated_cost, 2)
        results.append(
            {
                "name": scenario.name,
                "source": scenario.source or "all",
                "selection_policy": scenario.policy,
                "budget": {
                    "amount": scenario.budget_amount,
                    "currency": "source",
                    "is_cap_only": True,
                    "converted_from_other_source": False,
                },
                "selected": selected,
                "rejected": [item.as_dict() for item in rejected],
                "cost": {
                    "simulated_total": simulated_cost,
                    "currency": "source",
                    "budget_committed": 0.0,
                    "remaining_simulated": remaining,
                    "is_real_expense": False,
                },
                "hypothetical_gain": {
                    "total": hypothetical_total,
                    "currency": "source",
                    "is_simulated": True,
                    "causal_effect_measured": False,
                },
                "budget_engaged": False,
                "stage": "T16_simulation",
            }
        )
    return results


def _coerce_scenarios(scenarios: Sequence[Scenario | Mapping[str, Any]]) -> list[Scenario]:
    parsed: list[Scenario] = []
    for item in scenarios:
        if isinstance(item, Scenario):
            parsed.append(item)
        elif isinstance(item, Mapping):
            parsed.append(Scenario(**dict(item)))
        else:
            raise TypeError(f"Scénario invalide: {item!r}")
    return parsed


def build_report(
    payload: Mapping[str, Any],
    scenarios: Sequence[Scenario | Mapping[str, Any]],
    *,
    catalog: Catalog | None = None,
    rules: Rules | None = None,
    as_of: str | date | None = None,
) -> dict[str, Any]:
    """Construit le rapport complet de simulation et de comparaison."""
    active_catalog = catalog if catalog is not None else load_catalog()
    active_rules = rules if rules is not None else load_rules()
    reference = parse_date(as_of or payload.get("as_of"), "as_of")
    customers = parse_customers(payload)
    parsed_scenarios = _coerce_scenarios(scenarios)
    results = simulate(customers, parsed_scenarios, active_catalog, active_rules, reference)

    baseline = results[0] if results else None
    comparisons: list[dict[str, Any]] = []
    for result in results:
        comparisons.append(
            {
                "scenario": result["name"],
                "compared_to": baseline["name"] if baseline else None,
                "delta_selected_count": (
                    len(result["selected"]) - len(baseline["selected"]) if baseline else 0
                ),
                "delta_simulated_cost": (
                    round(
                        result["cost"]["simulated_total"]
                        - baseline["cost"]["simulated_total"],
                        2,
                    )
                    if baseline
                    else 0.0
                ),
                "delta_hypothetical_gain": (
                    round(
                        result["hypothetical_gain"]["total"]
                        - baseline["hypothetical_gain"]["total"],
                        2,
                    )
                    if baseline
                    else 0.0
                ),
                "is_simulated": True,
                "causal_effect_measured": False,
            }
        )

    return {
        "schema_version": SIMULATION_SCHEMA,
        "input_schema_version": str(payload.get("schema_version", OFFERS_INPUT_SCHEMA)),
        "input_is_simulated": bool(payload.get("is_simulated", False)),
        "input_provenance": str(payload.get("provenance", "non déclarée")),
        "as_of": reference.isoformat(),
        "rules_version": active_rules.rules_version,
        "catalog_version": active_catalog.catalog_version,
        "rules_fingerprint": rules_fingerprint(active_rules, active_catalog),
        "input_fingerprint": fingerprint(payload),
        "assumptions": {
            "currency_policy": "source",
            "no_currency_conversion": True,
            "retention_lift": "hypothèse de simulation issue du catalogue, non mesurée",
            "budget": "plafond de sélection uniquement, aucune réservation ni engagement",
            "data_freshness_max_days": active_rules.eligibility_defaults.get("max_score_age_days"),
        },
        "commitment": {
            "budget_committed": 0.0,
            "currency": "source",
            "is_real_expense": False,
            "stage": "T16_simulation",
            "requires_manager_approval": True,
        },
        "budget_engaged": False,
        "scenarios": results,
        "comparisons": comparisons,
    }


compare_scenarios = build_report


def to_json(result: Mapping[str, Any]) -> str:
    """Sérialisation deterministe du rapport."""
    return json.dumps(result, sort_keys=True, ensure_ascii=False, indent=2) + "\n"
