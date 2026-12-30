"""Moteur d'éligibilité, classement et simulation budgétaire (T16).

La simulation est pure : elle ne réserve aucun budget, ne crée aucune proposition
et ne modifie pas ses entrées. Tout gain affiché porte une hypothèse simulée et
n'est pas présenté comme un effet causal mesuré.

Les entrées sont les sorties existantes, sans couche intermédiaire :

- churn T11 (``models/churn/score.py``) : ``customer_key``, ``prediction_at``,
  ``probability``, ``data_origin``, ``eligibility_reason``, ``model_version`` ;
- CLV T13 (``models/clv``) : ``customer_key``, ``as_of``, ``revenue_clv``,
  ``amount_unit``, ``data_origin``, ``unavailable_reason``, ``clv_version`` ;
- segments T15 ``risk_value_v1`` (``models/segmentation/risk_value.py``) :
  ``customer_key``, ``segment``.

Les contrôles de croisement reprennent T15 (contrat segmentation v1, §5) : une
seule source, ``prediction_at`` égale à ``as_of``, une seule ``data_origin`` et
aucune clé dupliquée ; sinon l'entrée est refusée (``ValueError``).
"""
from __future__ import annotations

import json
import math
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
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

#: Colonnes lues dans chaque sortie existante (les autres colonnes sont ignorées).
CHURN_COLUMNS = (
    "customer_key",
    "prediction_at",
    "probability",
    "data_origin",
    "eligibility_reason",
    "model_version",
)
CLV_COLUMNS = (
    "customer_key",
    "as_of",
    "revenue_clv",
    "amount_unit",
    "data_origin",
    "unavailable_reason",
    "clv_version",
)
SEGMENT_COLUMNS = ("customer_key", "segment")
#: État opérationnel du client (RET-02), hors scores T11/T13/T15.
#: ``no_prior_action`` (facultatif) : vrai si l'historique a été lu et ne contient aucune action.
CUSTOMER_STATE_COLUMNS = ("customer_key", "active", "proposal_in_progress", "last_action_at")
INPUT_TABLES = {
    "churn": CHURN_COLUMNS,
    "clv": CLV_COLUMNS,
    "segments": SEGMENT_COLUMNS,
    "customer_state": CUSTOMER_STATE_COLUMNS,
}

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

#: Motif de CLV non calculable, suivi du ``unavailable_reason`` T13 (convention T15).
CLV_UNAVAILABLE_PREFIX = "clv_unavailable:"
#: Motif d'une offre éligible non retenue parce que le client a déjà une offre.
ONE_OFFER_PER_CUSTOMER = "one_offer_per_customer"

ELIGIBILITY_REASONS = (
    "offer_not_yet_valid",
    "offer_expired",
    "source_not_allowed",
    "source_not_supported",
    "unsupported_currency",
    "cost_not_defined_for_source",
    "no_churn_score",
    "missing_model_version",
    "no_clv",
    f"{CLV_UNAVAILABLE_PREFIX}<motif>",
    "missing_clv_version",
    "customer_inactive",
    "missing_proposal_state",
    "proposal_in_progress",
    "churn_below_min",
    "churn_above_max",
    "clv_below_min",
    "missing_segment",
    "segment_not_allowed",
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


def _is_null(value: Any) -> bool:
    """Valeur absente : ``None``, chaîne vide, ``NaN``, ``NaT`` ou ``pd.NA``."""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    try:
        return bool(value != value)
    except TypeError:
        return True


def _plain(value: Any) -> Any:
    """Valeur JSON simple : nuls unifiés, dates ISO, scalaires numpy convertis."""
    if _is_null(value):
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, (str, bytes)) and hasattr(value, "item"):
        return value.item()
    return value


def _records(table: Any, name: str, columns: Sequence[str]) -> list[dict[str, Any]]:
    """Lignes d'une table (liste d'objets ou DataFrame), colonnes obligatoires vérifiées."""
    if table is None:
        raise ValueError(f"Entrée refusée : table {name} absente")
    if hasattr(table, "to_dict") and hasattr(table, "columns"):
        present = set(table.columns)
        rows = table.to_dict("records")
    elif isinstance(table, list):
        if not all(isinstance(row, Mapping) for row in table):
            raise ValueError(f"Entrée refusée : chaque ligne de {name} doit être un objet")
        rows = table
        present = set.intersection(*(set(row) for row in rows)) if rows else set(columns)
    else:
        raise ValueError(f"Entrée refusée : {name} doit être une liste de lignes ou un DataFrame")
    missing = [column for column in columns if column not in present]
    if missing:
        raise ValueError(f"Entrée refusée : {name}, colonnes manquantes {missing}")
    return [{str(key): _plain(value) for key, value in row.items()} for row in rows]


def _source_of(key: Any, name: str) -> str:
    if not isinstance(key, str) or ":" not in key or not key.split(":", 1)[0]:
        raise ValueError(
            f"Entrée refusée : clé client invalide dans {name} {key!r} (attendu <source>:<id>, DAT-01)"
        )
    return key.split(":", 1)[0]


def _optional_float(value: Any, field: str) -> float | None:
    if value is None:
        return None
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{field} doit être fini")
    return number


def _optional_bool(value: Any) -> bool | None:
    return None if value is None else bool(value)


def _optional_date(value: Any, field: str) -> date | None:
    return None if value is None else parse_date(value, field)


def normalize_input(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Copie JSON de l'entrée : métadonnées et tables churn, clv, segments, customer_state."""
    normalized: dict[str, Any] = {
        "schema_version": str(payload.get("schema_version", OFFERS_INPUT_SCHEMA)),
        "as_of": _plain(payload.get("as_of")),
        "is_simulated": bool(payload.get("is_simulated", False)),
        "provenance": str(payload.get("provenance", "non déclarée")),
    }
    for name, columns in INPUT_TABLES.items():
        normalized[name] = _records(payload.get(name), name, columns)
    return normalized


def check_inputs(tables: Mapping[str, Sequence[Mapping[str, Any]]]) -> str:
    """Contrôles T15 §5 ; renvoie la source unique de l'entrée ou lève ``ValueError``."""
    if not tables["churn"]:
        raise ValueError("Entrée refusée : la table churn doit contenir au moins un client")
    sources: dict[str, set[str]] = {}
    for name in INPUT_TABLES:
        counts = Counter(row["customer_key"] for row in tables[name])
        sources[name] = {_source_of(key, name) for key in counts}
        duplicates = sorted(key for key, count in counts.items() if count > 1)
        if duplicates:
            raise ValueError(f"Entrée refusée : clé client dupliquée dans {name} {duplicates}")
    all_sources = set().union(*sources.values())
    if len(all_sources) != 1:
        detail = ", ".join(f"{name} {sorted(found)}" for name, found in sources.items() if found)
        raise ValueError(f"Entrée refusée : une seule source par entrée, reçu {detail}")

    def reference_dates(name: str, column: str) -> set[date]:
        values = [row[column] for row in tables[name]]
        if any(value is None for value in values):
            raise ValueError(f"Entrée refusée : {name}.{column} manquante")
        return {parse_date(value, f"{name}.{column}") for value in values}

    prediction_dates = reference_dates("churn", "prediction_at")
    clv_dates = reference_dates("clv", "as_of")
    if prediction_dates != clv_dates:
        raise ValueError(
            "Entrée refusée : prediction_at churn différente de as_of CLV "
            f"({sorted(d.isoformat() for d in prediction_dates)} contre "
            f"{sorted(d.isoformat() for d in clv_dates)})"
        )

    origins = {
        row["data_origin"]
        for name in ("churn", "clv", "segments")
        for row in tables[name]
        if row.get("data_origin") is not None
    }
    if len(origins) > 1:
        raise ValueError(f"Entrée refusée : data_origin mélangées {sorted(origins)}")
    return all_sources.pop()


@dataclass(frozen=True)
class CustomerContext:
    """Client vu à travers les sorties T11/T13/T15 et son état opérationnel."""

    customer_key: str
    source: str
    prediction_at: date | None
    probability: float | None
    eligibility_reason: str | None
    model_version: str | None
    data_origin: str | None
    has_clv: bool
    revenue_clv: float | None
    clv_as_of: date | None
    amount_unit: str | None
    unavailable_reason: str | None
    clv_version: str | None
    segment: str | None
    active: bool | None
    proposal_in_progress: bool | None
    last_action_at: date | None
    no_prior_action: bool = False

    @classmethod
    def from_rows(
        cls,
        churn: Mapping[str, Any],
        clv: Mapping[str, Any] | None,
        segment: Mapping[str, Any] | None,
        state: Mapping[str, Any] | None,
    ) -> "CustomerContext":
        """Assemble les lignes T11, T13, T15 et l'état d'un même ``customer_key``."""
        customer_key = str(churn["customer_key"])
        clv_row = clv or {}
        state_row = state or {}
        return cls(
            customer_key=customer_key,
            source=_source_of(customer_key, "churn"),
            prediction_at=_optional_date(churn.get("prediction_at"), "prediction_at"),
            probability=_optional_float(churn.get("probability"), "probability"),
            eligibility_reason=churn.get("eligibility_reason"),
            model_version=churn.get("model_version"),
            data_origin=churn.get("data_origin"),
            has_clv=clv is not None,
            revenue_clv=_optional_float(clv_row.get("revenue_clv"), "revenue_clv"),
            clv_as_of=_optional_date(clv_row.get("as_of"), "as_of"),
            amount_unit=clv_row.get("amount_unit"),
            unavailable_reason=clv_row.get("unavailable_reason"),
            clv_version=clv_row.get("clv_version"),
            segment=(segment or {}).get("segment"),
            active=_optional_bool(state_row.get("active")),
            proposal_in_progress=_optional_bool(state_row.get("proposal_in_progress")),
            last_action_at=_optional_date(state_row.get("last_action_at"), "last_action_at"),
            no_prior_action=state_row.get("no_prior_action") is True,
        )


@dataclass(frozen=True)
class RejectedOffer:
    """Offre écartée avec des motifs explicites."""

    customer_key: str
    offer_id: str
    reasons: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "customer_key": self.customer_key,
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

    @property
    def cost(self) -> float:
        """Coût de l'offre dans l'unité de la source du client (défini, sinon offre écartée)."""
        cost = self.offer.cost_for(self.customer.source)
        if cost is None:
            raise ValueError(
                f"Offre {self.offer.id}: coût non défini pour la source {self.customer.source!r}"
            )
        return cost

    def as_selection(self, rank: int, rules: Rules) -> dict[str, Any]:
        gain = round(self.customer.revenue_clv * self.offer.hypothetical_retention_lift, 2)
        customer = self.customer
        return {
            "rank": rank,
            "customer_key": customer.customer_key,
            "source": customer.source,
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
                "amount": round(self.cost, 2),
                "currency": "source",
                "is_real_expense": False,
            },
            "scores_used": {
                "probability": customer.probability,
                "model_version": customer.model_version,
                "prediction_at": customer.prediction_at.isoformat() if customer.prediction_at else None,
                "revenue_clv": customer.revenue_clv,
                "amount_unit": customer.amount_unit,
                "clv_version": customer.clv_version,
                "as_of": customer.clv_as_of.isoformat() if customer.clv_as_of else None,
                "segment": customer.segment,
                "data_origin": customer.data_origin,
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
    """Scénario de comparaison : budget d'une seule source et politique."""

    name: str
    budget_amount: float | None
    source: str
    policy: str = "rank_greedy"

    def __post_init__(self) -> None:
        if not str(self.name).strip():
            raise ValueError("Le scénario doit avoir un nom")
        if self.budget_amount is not None:
            budget = float(self.budget_amount)
            if not math.isfinite(budget) or budget < 0:
                raise ValueError("budget_amount doit être fini et >= 0")
            object.__setattr__(self, "budget_amount", budget)
        source = str(self.source).strip() if self.source is not None else ""
        if not source:
            raise ValueError(
                f"Scénario {self.name!r} refusé : un budget porte sur une seule source, "
                "la source est obligatoire"
            )
        object.__setattr__(self, "source", source)
        if self.policy not in SUPPORTED_POLICIES:
            raise ValueError(f"Politique non prise en charge: {self.policy!r}")


def parse_customers(payload: Mapping[str, Any]) -> tuple[CustomerContext, ...]:
    """Contrôle et joint les sorties T11/T13/T15 : une ligne par clé churn (comme T15)."""
    normalized = normalize_input(payload)
    tables = {name: normalized[name] for name in INPUT_TABLES}
    check_inputs(tables)
    by_key = {
        name: {row["customer_key"]: row for row in tables[name]}
        for name in ("clv", "segments", "customer_state")
    }
    return tuple(
        CustomerContext.from_rows(
            row,
            by_key["clv"].get(row["customer_key"]),
            by_key["segments"].get(row["customer_key"]),
            by_key["customer_state"].get(row["customer_key"]),
        )
        for row in tables["churn"]
    )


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
    if customer.amount_unit is not None and customer.amount_unit != "source":
        reasons.append("unsupported_currency")
    if offer.cost_for(customer.source) is None:
        reasons.append("cost_not_defined_for_source")

    # Convention T15 : un score nul ou non éligible n'est jamais remplacé par 0.
    churn = customer.probability if customer.eligibility_reason is None else None
    if churn is None:
        reasons.append("no_churn_score")
    if not customer.model_version:
        reasons.append("missing_model_version")
    clv = None
    if not customer.has_clv:
        reasons.append("no_clv")
    elif customer.unavailable_reason is not None:
        reasons.append(f"{CLV_UNAVAILABLE_PREFIX}{customer.unavailable_reason}")
    elif customer.revenue_clv is None:
        reasons.append("no_clv")
    else:
        clv = customer.revenue_clv
    if customer.has_clv and not customer.clv_version:
        reasons.append("missing_clv_version")
    if customer.active is not True and offer.active_required:
        reasons.append("customer_inactive")
    if customer.proposal_in_progress is None and offer.exclude_in_progress:
        reasons.append("missing_proposal_state")
    if customer.proposal_in_progress is True and offer.exclude_in_progress:
        reasons.append("proposal_in_progress")

    if churn is not None and offer.churn_min is not None and churn < offer.churn_min:
        reasons.append("churn_below_min")
    if churn is not None and offer.churn_max is not None and churn > offer.churn_max:
        reasons.append("churn_above_max")
    clv_min = (offer.clv_min or {}).get(customer.source)
    if clv is not None and clv_min is not None and clv < clv_min:
        reasons.append("clv_below_min")

    if offer.segments:
        if not customer.segment:
            reasons.append("missing_segment")
        elif customer.segment not in offer.segments:
            reasons.append("segment_not_allowed")

    max_age = offer.max_score_age_days
    if max_age is None:
        max_age = int(rules.eligibility_defaults.get("max_score_age_days", 30))
    if customer.prediction_at is not None:
        age_days = (as_of - customer.prediction_at).days
        if age_days < 0:
            reasons.append("score_in_future")
        elif age_days > max_age:
            reasons.append("stale_score")

    min_days = offer.min_days_since_last_action
    if min_days is None:
        min_days = int(rules.eligibility_defaults.get("min_days_since_last_action", 90))
    if min_days > 0:
        if customer.last_action_at is None:
            # Historique lu et vide : aucun délai à respecter. Sans cette information, la date reste inconnue.
            if not customer.no_prior_action:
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
                rejected.append(RejectedOffer(customer.customer_key, offer.id, reasons))
    return candidates, rejected


def _normalize(value: float, bounds: tuple[float, float]) -> float:
    low, high = bounds
    if high == low:
        return 0.0
    return min(1.0, max(0.0, (value - low) / (high - low)))


def rank_candidates(candidates: Sequence[Candidate], rules: Rules) -> list[Candidate]:
    """Classe les offres avec la formule versionnée (NBO-02), bornes de la source du client."""
    ranking = rules.ranking
    scored: list[Candidate] = []
    for candidate in candidates:
        source = candidate.customer.source
        risk = _normalize(candidate.customer.probability, ranking.risk_bounds)
        value = _normalize(candidate.customer.revenue_clv, ranking.bounds_for("value_bounds", source))
        cost = _normalize(candidate.cost, ranking.bounds_for("cost_bounds", source))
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
        key=lambda item: (-item.score, item.customer.customer_key, item.offer.id),
    )


def _select(
    ranked: Sequence[Candidate],
    scenario: Scenario,
    rules: Rules,
    catalog: Catalog,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Sélection simulée sous budget, au plus une offre par client, sans engagement.

    Pour chaque client, l'offre retenue est celle de meilleur rang qui tient dans
    le budget restant ; ses autres offres éligibles sont listées avec le motif
    ``one_offer_per_customer``.
    """
    remaining = scenario.budget_amount
    selected: list[dict[str, Any]] = []
    chosen: dict[str, str] = {}
    for index, candidate in enumerate(ranked, start=1):
        key = candidate.customer.customer_key
        if key in chosen:
            continue
        if remaining is not None and candidate.cost > remaining:
            continue
        item = candidate.as_selection(index, rules)
        item["catalog_version"] = catalog.catalog_version
        selected.append(item)
        chosen[key] = candidate.offer.id
        if remaining is not None:
            remaining -= round(candidate.cost, 2)
    not_selected = [
        {
            "customer_key": candidate.customer.customer_key,
            "offer_id": candidate.offer.id,
            "reasons": [ONE_OFFER_PER_CUSTOMER],
            "eligible": True,
        }
        for candidate in ranked
        if chosen.get(candidate.customer.customer_key, candidate.offer.id) != candidate.offer.id
    ]
    return selected, not_selected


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
        scoped = [customer for customer in customers if customer.source == scenario.source]
        candidates, rejected = evaluate_candidates(scoped, catalog, rules, as_of)
        ranked = rank_candidates(candidates, rules)
        selected, not_selected = _select(ranked, scenario, rules, catalog)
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
                "source": scenario.source,
                "selection_policy": scenario.policy,
                "budget": {
                    "amount": scenario.budget_amount,
                    "currency": "source",
                    "is_cap_only": True,
                    "converted_from_other_source": False,
                },
                "selected": selected,
                "not_selected": not_selected,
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
    normalized = normalize_input(payload)
    reference = parse_date(as_of or normalized["as_of"], "as_of")
    customers = parse_customers(normalized)
    parsed_scenarios = _coerce_scenarios(scenarios)
    results = simulate(customers, parsed_scenarios, active_catalog, active_rules, reference)

    # Comparaisons uniquement entre scénarios d'une même source : aucun écart de
    # coût ni de gain n'est calculé entre deux sources.
    baselines: dict[str, dict[str, Any]] = {}
    comparisons: list[dict[str, Any]] = []
    for result in results:
        baseline = baselines.setdefault(result["source"], result)
        comparisons.append(
            {
                "scenario": result["name"],
                "source": result["source"],
                "compared_to": baseline["name"],
                "delta_selected_count": len(result["selected"]) - len(baseline["selected"]),
                "delta_simulated_cost": round(
                    result["cost"]["simulated_total"] - baseline["cost"]["simulated_total"], 2
                ),
                "delta_hypothetical_gain": round(
                    result["hypothetical_gain"]["total"] - baseline["hypothetical_gain"]["total"],
                    2,
                ),
                "is_simulated": True,
                "causal_effect_measured": False,
            }
        )

    return {
        "schema_version": SIMULATION_SCHEMA,
        "input_schema_version": normalized["schema_version"],
        "input_is_simulated": normalized["is_simulated"],
        "input_provenance": normalized["provenance"],
        "as_of": reference.isoformat(),
        "rules_version": active_rules.rules_version,
        "catalog_version": active_catalog.catalog_version,
        "rules_fingerprint": rules_fingerprint(active_rules, active_catalog),
        "input_fingerprint": fingerprint(normalized),
        "assumptions": {
            "currency_policy": "source",
            "no_currency_conversion": True,
            "retention_lift": "hypothèse de simulation issue du catalogue, non mesurée",
            "budget": "plafond de sélection d'une seule source, aucune réservation ni engagement",
            "one_offer_per_customer": True,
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
