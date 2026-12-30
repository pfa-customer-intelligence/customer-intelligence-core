"""Choix des offres par le moteur T16, importé tel quel (aucune copie de ses règles).

Le moteur évalue et classe ; on retient la meilleure offre admissible par client.
Le LLM n'intervient pas ici.
"""

from collections import Counter
from datetime import date
from typing import Any

from models.offers.engine import (
    ONE_OFFER_PER_CUSTOMER,
    check_inputs,
    evaluate_candidates,
    evaluate_offer,
    normalize_input,
    parse_customers,
    rank_candidates,
)
from models.offers.rules import fingerprint, load_catalog, load_rules, parse_date, rules_fingerprint

from app.agents.retention import USAGE

TABLES = ("churn", "clv", "segments", "customer_state")


def idempotency_key(customer_key: str, input_fingerprint: str, rules_print: str) -> str:
    return fingerprint({"customer_key": customer_key, "usage": USAGE, "input_fingerprint": input_fingerprint,
                        "rules_fingerprint": rules_print})


def apply_operational_state(payload: dict[str, Any], state: dict[str, dict[str, Any]], *, real: bool) -> dict[str, Any]:
    """RET-02 : proposition en cours et dernière action viennent des propositions et du CRM.

    En mode réel, ``active`` vient du lot publié (``active_customers``) ; s'il est inconnu, le
    client est écarté, jamais supposé actif. Un client sans action enregistrée porte
    ``no_prior_action`` : aucune date n'est inventée. En démonstration, l'état fourni est
    conservé et complété : une proposition active ou plus récente l'emporte.
    """
    result = {**payload}
    reference = parse_date(payload["as_of"], "as_of")
    # Une proposition T21 postérieure à la date de référence de l'entrée compte comme une action à cette date (délai nul).
    state = {key: {**value, "last_action_at": min(parse_date(value["last_action_at"], "last_action_at"), reference).isoformat()
                   if value.get("last_action_at") else None} for key, value in state.items()}
    if real:
        active = payload.get("active_customers") or {}
        result["customer_state"] = [
            {"customer_key": row["customer_key"], "active": active.get(row["customer_key"]),
             "proposal_in_progress": row["customer_key"] in state and state[row["customer_key"]]["active"],
             "last_action_at": state.get(row["customer_key"], {}).get("last_action_at"),
             "no_prior_action": row["customer_key"] not in state}
            for row in payload["churn"]
        ]
        result.pop("active_customers", None)
        return result
    rows = []
    for row in payload.get("customer_state") or []:
        known = state.get(row.get("customer_key"))
        if known:
            row = {**row, "proposal_in_progress": bool(row.get("proposal_in_progress")) or known["active"]}
            dates = [value for value in (row.get("last_action_at"), known.get("last_action_at")) if value]
            row["last_action_at"] = max(dates, key=lambda value: parse_date(value, "last_action_at")) if dates else None
        rows.append(row)
    result["customer_state"] = rows
    return result


def snapshot(normalized: dict[str, Any], customer_key: str) -> dict[str, Any]:
    """Instantané d'un client : ses lignes d'entrée et les métadonnées, base des empreintes."""
    return {**{key: normalized[key] for key in ("schema_version", "as_of", "is_simulated", "provenance")},
            **{name: [row for row in normalized[name] if row["customer_key"] == customer_key] for name in TABLES}}


def _top_shap(row: dict[str, Any]) -> tuple[dict[str, float] | None, str | None]:
    values = row.get("shap_log_odds")
    if isinstance(values, dict) and values:
        top = sorted(values.items(), key=lambda item: abs(item[1]), reverse=True)[:5]
        return dict(top), None
    return None, "shap_not_provided"


def select(payload: dict[str, Any]) -> dict[str, Any]:
    """Évalue l'entrée ``offers_input_v1`` et renvoie les brouillons de propositions et les motifs d'écart."""
    normalized = normalize_input(payload)
    check_inputs({name: normalized[name] for name in TABLES})
    as_of = parse_date(normalized["as_of"], "as_of")
    catalog, rules = load_catalog(), load_rules()
    rules_print = rules_fingerprint(rules, catalog)
    customers = parse_customers(normalized)
    candidates, rejected = evaluate_candidates(customers, catalog, rules, as_of)
    ranked = rank_candidates(candidates, rules)
    rejected_by_customer: dict[str, list[dict[str, Any]]] = {}
    for item in rejected:
        rejected_by_customer.setdefault(item.customer_key, []).append(
            {"offer_id": item.offer_id, "reasons": list(item.reasons)})
    best: dict[str, Any] = {}
    others: dict[str, list[dict[str, Any]]] = {}
    for position, candidate in enumerate(ranked, start=1):
        key = candidate.customer.customer_key
        if key in best:
            others[key].append({"offer_id": candidate.offer.id, "rank_score": candidate.score,
                                "reasons": [ONE_OFFER_PER_CUSTOMER]})
        else:
            best[key] = (position, candidate)
            others[key] = []
    drafts = []
    for key, (position, candidate) in best.items():
        selection = candidate.as_selection(position, rules)
        customer_snapshot = snapshot(normalized, key)
        input_print = fingerprint(customer_snapshot)
        shap, shap_reason = _top_shap(customer_snapshot["churn"][0])
        drafts.append({
            "customer_key": key,
            "source": candidate.customer.source,
            "offer_id": candidate.offer.id,
            "offer_version": candidate.offer.version,
            "offer_label": candidate.offer.label,
            "cost": selection["cost"]["amount"],
            "amount_unit": "source",
            "rank_score": candidate.score,
            "scores": {**selection["scores_used"], "score_components": selection["score_components"],
                       "top_shap": shap, "top_shap_reason": shap_reason},
            "rejected_offers": rejected_by_customer.get(key, []),
            "not_selected": others[key],
            "assumption": candidate.offer.assumption,
            "hypothetical_retention_lift": candidate.offer.hypothetical_retention_lift,
            "rules_version": rules.rules_version,
            "catalog_version": catalog.catalog_version,
            "rules_fingerprint": rules_print,
            "input_fingerprint": input_print,
            "idempotency_key": idempotency_key(key, input_print, rules_print),
            "input_snapshot": customer_snapshot,
            "is_simulated": normalized["is_simulated"],
            "provenance": normalized["provenance"],
        })
    ineligible = {customer.customer_key for customer in customers} - set(best)
    reasons = Counter(reason for key in ineligible
                      for reason in sorted({reason for item in rejected_by_customer.get(key, []) for reason in item["reasons"]}))
    return {
        "as_of": as_of.isoformat(),
        "evaluated": len(customers),
        "drafts": sorted(drafts, key=lambda draft: draft["customer_key"]),
        "ineligible": {
            "count": len(ineligible),
            "reasons": dict(sorted(reasons.items())),
            "examples": [{"customer_key": key, "rejected_offers": rejected_by_customer.get(key, [])}
                         for key in sorted(ineligible)[:20]],
        },
        "rules_version": rules.rules_version,
        "catalog_version": catalog.catalog_version,
        "rules_fingerprint": rules_print,
    }


def recheck(draft: dict[str, Any]) -> list[str]:
    """Contrôles métier avant mise en attente : même instantané, mêmes règles, offre toujours la meilleure admissible."""
    catalog, rules = load_catalog(), load_rules()
    if rules_fingerprint(rules, catalog) != draft["rules_fingerprint"]:
        return ["rules_changed"]
    if fingerprint(draft["input_snapshot"]) != draft["input_fingerprint"]:
        return ["input_changed"]
    normalized = normalize_input(draft["input_snapshot"])
    as_of: date = parse_date(normalized["as_of"], "as_of")
    (customer,) = parse_customers(normalized)
    offer = next((item for item in catalog.offers if item.id == draft["offer_id"]), None)
    if offer is None or offer.version != draft["offer_version"]:
        return ["offer_changed"]
    eligible, reasons = evaluate_offer(customer, offer, rules, as_of)
    if not eligible:
        return [f"offer_not_eligible:{reason}" for reason in reasons]
    candidates, _ = evaluate_candidates([customer], catalog, rules, as_of)
    ranked = rank_candidates(candidates, rules)
    if not ranked or ranked[0].offer.id != draft["offer_id"]:
        return ["offer_not_best"]
    return []
