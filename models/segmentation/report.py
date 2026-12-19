"""Rapport agrégé T15 : profils par segment, seuils comparés, stabilité entre dates.

Le rapport ne contient que des agrégats : effectifs, parts, profils médians/moyens,
couverture, stabilité, matrices de transition agrégées, aucun identifiant client.

- ``threshold_comparison`` : applique la règle comportementale à plusieurs seuils autour
  du seuil initial de 5 (`frequent_count` dans 3..10) sur une même date ;
- ``stability`` : applique la règle retenue sur plusieurs dates de référence, calcule
  parts par segment, transitions agrégées entre dates consécutives et stabilité des parts ;
- ``build_report`` : assemble le tout, plus l'évaluation des sources risque / valeur
  (T11/T13) : TTRS n'a ni churn ni CLV, AmEx est un score de défaut distinct.
"""

import argparse
import json
from datetime import date
from pathlib import Path
from statistics import mean

import duckdb

from .bank import (
    DEFAULT_BATCH_ID, DEFAULT_ORIGIN, SOURCE, aggregate_report, segment_bank,
)
from .registry import (
    BEHAVIOR_RULE, RISK_VALUE_RULE_VERSION, SEGMENTS, THRESHOLD_GRID,
    threshold_table,
)
from .risk_value import UNSUPPORTED_SOURCES, assess_source_support

#: Dates de référence par défaut pour la stabilité (couvrent 2019-12 à 2020-03).
DEFAULT_STABILITY_DATES = ("2019-12-01", "2020-01-01", "2020-02-01", "2020-03-01")


def threshold_comparison(db, transactions, customers, as_of, thresholds=THRESHOLD_GRID,
                         batch_id=DEFAULT_BATCH_ID, origin=DEFAULT_ORIGIN, *, base_rule=BEHAVIOR_RULE):
    """Compare plusieurs seuils ``frequent_count`` à la même date ``as_of``.

    Retourne une ligne par seuil : effectifs et parts par segment, profils médians,
    et variation du nombre de ``frequent`` par rapport au seuil précédent de la grille.
    """
    results = []
    previous_frequent = None
    for count in thresholds:
        rule = base_rule.with_threshold(count)
        table = segment_bank(db, transactions, customers, as_of, batch_id=batch_id,
                             origin=origin, rule=rule)
        report = aggregate_report(table, rule=rule, batch_id=batch_id, origin=origin)
        frequent = report["segments"]["frequent"]["clients"]
        row = {
            "frequent_count": int(count),
            "rule_version": rule.rule_version,
            "fingerprint": rule.fingerprint(),
            "comparison": rule.threshold_comparison,
            "eligible": report["population_eligible"],
            "segments": {name: {"clients": report["segments"][name]["clients"],
                                "share_of_eligible": report["segments"][name]["share_of_eligible"]}
                         for name in SEGMENTS},
            "median_operations_30d_frequent": report["segments"]["frequent"]["median_operations_30d"],
            "median_operations_30d_occasional": report["segments"]["occasional"]["median_operations_30d"],
            "frequent_change_vs_previous": None if previous_frequent is None else frequent - previous_frequent,
        }
        results.append(row)
        previous_frequent = frequent
    return results


def stability(db, transactions, customers, dates, rule=BEHAVIOR_RULE,
              batch_id=DEFAULT_BATCH_ID, origin=DEFAULT_ORIGIN, *, assignments=None):
    """Stabilité des segments sur plusieurs dates : parts, transitions, couverture.

    Pour chaque date : rapport agrégé (effectifs, parts, profils, couverture). Entre deux
    dates consécutives : nombre de clients éligibles aux deux dates, clients restés dans
    le même segment, clients ayant changé, matrice de transition agrégée (ancien segment
    × nouveau segment), taux de changement. Les clients inéligibles à une date ne sont
    jamais comptés dans les segments et ne créent pas de faux ``no_history``.
    """
    per_date = []
    previous = None
    transitions = []
    for current_date in dates:
        table = assignments[current_date] if assignments is not None else segment_bank(
            db, transactions, customers, current_date, batch_id=batch_id, origin=origin, rule=rule)
        report = aggregate_report(table, rule=rule, batch_id=batch_id, origin=origin)
        report["as_of"] = current_date.isoformat()
        per_date.append(report)
        rows = table.to_pylist()
        current = {row["customer_key"]: (row["segment"], row["eligible"]) for row in rows}
        if previous is not None:
            previous_rows, previous_date = previous
            common = sorted(set(previous_rows) & set(current))
            common = [key for key in common if previous_rows[key][1] and current[key][1]]
            matrix = {}
            changed = 0
            for key in common:
                old_segment, new_segment = previous_rows[key][0], current[key][0]
                matrix.setdefault(old_segment, {}).setdefault(new_segment, 0)
                matrix[old_segment][new_segment] += 1
                if old_segment != new_segment:
                    changed += 1
            transitions.append({
                "from": previous_date.isoformat(), "to": current_date.isoformat(),
                "common_eligible": len(common), "changed_segment": changed,
                "unchanged_segment": len(common) - changed,
                "change_rate": changed / len(common) if common else None,
                "transition_matrix": matrix,
                "newly_eligible": sum(1 for key in current
                                      if current[key][1]
                                      and (key not in previous_rows or not previous_rows[key][1])),
                "left_eligible": sum(1 for key in previous_rows
                                     if previous_rows[key][1]
                                     and (key not in current or not current[key][1])),
            })
        previous = (current, current_date)

    shares = {name: [report["segments"][name]["share_of_eligible"] for report in per_date]
              for name in SEGMENTS}
    summary = {}
    for name, values in shares.items():
        present = [value for value in values if value is not None]
        summary[name] = {
            "share_min": min(present) if present else None,
            "share_max": max(present) if present else None,
            "share_mean": sum(present) / len(present) if present else None,
        }
    return {"dates": per_date, "transitions": transitions, "share_summary": summary}


def threshold_stability(assignments, thresholds):
    """Reuse per-date measures to compute sensitivity without scanning all transactions again."""
    rows_by_date = [
        [row for row in table.select(["customer_key", "operations_30d", "segment"]).to_pylist()
         if row["segment"] is not None]
        for table in assignments
    ]
    results = []
    for threshold in thresholds:
        shares = []
        rates = []
        previous = {}
        for rows in rows_by_date:
            current = {}
            for row in rows:
                segment = row["segment"]
                if segment in ("frequent", "occasional"):
                    segment = "frequent" if row["operations_30d"] >= threshold else "occasional"
                current[row["customer_key"]] = segment
            if current:
                shares.append(sum(segment == "frequent" for segment in current.values()) / len(current))
            common = previous.keys() & current.keys()
            if common:
                rates.append(sum(previous[key] != current[key] for key in common) / len(common))
            previous = current
        results.append({
            "frequent_count": threshold,
            "share_frequent_min": min(shares, default=None),
            "share_frequent_max": max(shares, default=None),
            "share_frequent_mean": mean(shares) if shares else None,
            "mean_change_rate": mean(rates) if rates else None,
            "observed": bool(shares),
        })
    return results


def risk_value_assessment():
    """Résultat documenté par source pour la segmentation risque / valeur (T11/T13)."""
    return {
        "rule_version": RISK_VALUE_RULE_VERSION,
        "bank": {"supported": False, "reason": UNSUPPORTED_SOURCES["bank"],
                 "assessment": assess_source_support()},
        "amex": {"supported": False, "reason": UNSUPPORTED_SOURCES["amex"],
                 "assessment": {"supported": False, "source": "amex",
                                "reason": UNSUPPORTED_SOURCES["amex"]}},
        "kkbox": {
            "supported": True,
            "reason": "churn T11 (observed) et revenu T13 ; CLV de marge nulle avec motif "
                      "no_survival_model (aucun modèle de survie KKBox) : lignes unscored documentées",
            "requirements": "même source, même date de référence, même origine ; refus sinon",
        },
        "telco": {
            "supported": True,
            "reason": "churn T11 et CLV T13 sur Telco synthétique (data_origin = synthetic) ; "
                      "jamais croisé avec du observé",
        },
    }


def build_report(db, transactions, customers, as_of, stability_dates=DEFAULT_STABILITY_DATES,
                 thresholds=THRESHOLD_GRID, rule=BEHAVIOR_RULE, batch_id=DEFAULT_BATCH_ID,
                 origin=DEFAULT_ORIGIN):
    """Assemble le rapport T15 complet (agrégé, sans identifiant)."""
    table = segment_bank(db, transactions, customers, as_of, batch_id=batch_id,
                         origin=origin, rule=rule)
    aggregate = aggregate_report(table, rule=rule, batch_id=batch_id, origin=origin)
    aggregate["as_of"] = as_of.isoformat()
    thresholds = tuple(thresholds)
    parsed_dates = []
    for value in stability_dates:
        parsed = value if isinstance(value, date) else date.fromisoformat(str(value))
        if parsed not in parsed_dates:
            parsed_dates.append(parsed)
    parsed_dates.sort()
    assignments = {day: table if day == as_of else segment_bank(
        db, transactions, customers, day, batch_id=batch_id, origin=origin, rule=rule
    ) for day in parsed_dates}
    return {
        "source": SOURCE,
        "data_origin": aggregate["data_origin"],
        "rule": aggregate["rule"],
        "threshold_grid": threshold_table(rule, thresholds),
        "stability_by_threshold": threshold_stability(assignments.values(), thresholds),
        "threshold_comparison": threshold_comparison(
            db, transactions, customers, as_of, thresholds, batch_id=batch_id, origin=origin,
            base_rule=rule),
        "aggregate": aggregate,
        "stability": stability(db, transactions, customers, parsed_dates, rule=rule,
                               batch_id=batch_id, origin=origin, assignments=assignments),
        "risk_value": risk_value_assessment(),
        "notes": [
            "Devise et unité monétaire TTRS inconnues : aucun agrégat en montant.",
            "L'absence d'activité récente n'est pas une résiliation.",
            "Les clients observés seulement à ou après as_of sont hors population (eligible = false).",
            "Les profils sont des médianes/moyennes agrégées, sans identifiant client.",
        ],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--transactions", type=Path, required=True)
    parser.add_argument("--customers", type=Path, required=True)
    parser.add_argument("--as-of", type=date.fromisoformat, required=True)
    parser.add_argument("--stability-dates", nargs="*", default=list(DEFAULT_STABILITY_DATES))
    parser.add_argument("--thresholds", type=int, nargs="*", default=list(THRESHOLD_GRID))
    parser.add_argument("--batch-id", default=DEFAULT_BATCH_ID)
    parser.add_argument("--origin", default=DEFAULT_ORIGIN)
    parser.add_argument("--memory-limit", default="2GB")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    if output.is_relative_to(Path(__file__).resolve().parents[2]) or output.exists():
        parser.error("Choisir un nouveau fichier de rapport hors du dépôt.")
    with duckdb.connect(config={"memory_limit": args.memory_limit, "threads": 2}) as db:
        report = build_report(db, args.transactions, args.customers, args.as_of,
                              stability_dates=args.stability_dates, thresholds=args.thresholds,
                              batch_id=args.batch_id, origin=args.origin)
    output.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str) + "\n",
                      encoding="utf-8")
    aggregate = report["aggregate"]
    print(f"Date {aggregate['as_of']} : {aggregate['population_eligible']} éligibles sur "
          f"{aggregate['population_total']} clients (couverture {aggregate['coverage']:.3f}).")
    for name in SEGMENTS:
        item = aggregate["segments"][name]
        print(f"{name}: {item['clients']} ({item['share_of_eligible']})")


if __name__ == "__main__":
    main()
