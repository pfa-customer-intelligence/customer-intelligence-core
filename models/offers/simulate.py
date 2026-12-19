"""CLI de simulation T16.

Exemple (depuis la racine du dépôt) ::

    python -m models.offers.simulate \\
      --input models/offers/examples/sample_scores.json \\
      --scenario reference:0:telco \\
      --scenario budget_25:25:telco \\
      --output "$HOME/code/pfa-ci/data/offers/simulation.json"

Aucun fichier n'est écrit dans le dépôt et aucun budget n'est engagé. Une entrée
refusée (contrôles T15 §5) produit un rapport ``status = refused`` avec son motif.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from .engine import SIMULATION_SCHEMA, Scenario, build_report, to_json
from .rules import load_catalog, load_rules
from .tracking import log_simulation

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_INPUT = Path(__file__).resolve().parent / "examples" / "sample_scores.json"


def ensure_outside_repo(path: str | Path) -> Path:
    """Refuse toute sortie à l'intérieur du dépôt Git."""
    resolved = Path(path).expanduser().resolve()
    if resolved.is_relative_to(REPOSITORY_ROOT):
        raise ValueError("Le rapport doit être écrit hors du dépôt Git")
    return resolved


def parse_scenario(text: str) -> Scenario:
    """Analyse ``nom:budget:source`` où budget vaut un nombre ou ``none``.

    La source est obligatoire : un budget porte sur une seule source.
    """
    parts = text.split(":")
    if len(parts) != 3 or not parts[2].strip():
        raise argparse.ArgumentTypeError(
            "Format attendu: nom:budget:source (source obligatoire), ex. budget_25:25:telco"
        )
    name, raw_budget = parts[0].strip(), parts[1].strip()
    if not name:
        raise argparse.ArgumentTypeError("Le nom du scénario ne peut pas être vide")
    if raw_budget.lower() == "none":
        budget: float | None = None
    else:
        try:
            budget = float(raw_budget)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"Budget invalide: {raw_budget!r}") from exc
        if budget < 0:
            raise argparse.ArgumentTypeError("Le budget ne peut pas être négatif")
    return Scenario(name=name, budget_amount=budget, source=parts[2].strip())


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Simulation T16 des offres et budgets")
    parser.add_argument(
        "--input",
        type=Path,
        default=DEFAULT_INPUT,
        help="Sorties T11 (churn), T13 (clv), T15 (segments) et état client, en JSON",
    )
    parser.add_argument(
        "--scenario",
        type=parse_scenario,
        action="append",
        required=True,
        help="Scénario nom:budget:source (source obligatoire), répétable",
    )
    parser.add_argument("--as-of", help="Date de référence ISO (défaut: champ as_of de l'entrée)")
    parser.add_argument("--rules", type=Path, help="Fichier de règles alternatif")
    parser.add_argument("--catalog", type=Path, help="Catalogue alternatif")
    parser.add_argument("--output", required=True, help="Rapport JSON, hors du dépôt Git")
    parser.add_argument("--log-mlflow", action="store_true", help="Journaliser dans MLflow")
    parser.add_argument("--tracking-uri", help="URI MLflow (défaut: MLFLOW_TRACKING_URI ou local)")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    with args.input.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError("L'entrée doit contenir un objet JSON")

    catalog = load_catalog(args.catalog) if args.catalog else None
    rules = load_rules(args.rules) if args.rules else None
    output = ensure_outside_repo(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    try:
        report = build_report(
            payload,
            args.scenario,
            catalog=catalog,
            rules=rules,
            as_of=args.as_of,
        )
    except ValueError as exc:
        refusal = {
            "schema_version": SIMULATION_SCHEMA,
            "status": "refused",
            "refusal_reason": str(exc),
            "budget_engaged": False,
        }
        output.write_text(to_json(refusal), encoding="utf-8")
        print(f"Refus: {exc}", file=sys.stderr)
        print(f"Rapport: {output}")
        return 2

    output.write_text(to_json(report), encoding="utf-8")

    if args.log_mlflow:
        run_id = log_simulation(
            run_name=f"offers_simulation_{report['rules_fingerprint'][:8]}",
            report=report,
            tracking_uri=args.tracking_uri,
        )
        print(f"MLflow run: {run_id}")

    for scenario in report["scenarios"]:
        print(
            f"{scenario['name']}: {len(scenario['selected'])} offre(s) retenue(s), "
            f"coût simulé {scenario['cost']['simulated_total']}, "
            f"budget engagé {scenario['cost']['budget_committed']}"
        )
    print(f"Rapport: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
