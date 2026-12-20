"""Mode démonstration du Retention Agent (CLI uniquement, jamais par l'API).

Depuis ``app/backend`` (variables ``APP_*`` et ``OLLAMA_*`` lues dans l'environnement ou ``.env``) ::

    python -m app.agents.retention.run --input ../../models/offers/examples/sample_scores.json --source telco
    python -m app.agents.retention.run --resume <run_id> --input ../../models/offers/examples/sample_scores.json

Les propositions de démonstration sont marquées ``is_simulated = true`` et reprennent la provenance de l'entrée.
"""

import argparse
import json
import sys
from pathlib import Path

from models.offers.engine import assess_source_support

from app.agents.retention import SUPPORTED, runner
from app.appdb import connect_app
from app.agents.retention import store
from app.core.config import get_settings

CLI_USER = "cli"


def load_demo_input(path: str, source: str) -> dict:
    """Entrée ``offers_input_v1`` d'une seule source, toujours étiquetée simulée (DAT-02)."""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("L'entrée doit être un objet JSON offers_input_v1.")
    keys = {row.get("customer_key", "") for name in ("churn", "clv", "segments", "customer_state")
            for row in payload.get(name) or [] if isinstance(row, dict)}
    if any(not str(key).startswith(f"{source}:") for key in keys):
        raise ValueError(f"Toutes les clés client doivent appartenir à la source {source} (DAT-01).")
    return {**payload, "is_simulated": True,
            "provenance": f"Démonstration T21 — {payload.get('provenance', 'provenance non déclarée')}"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", help="Fichier offers_input_v1 (jeu synthétique T16).")
    parser.add_argument("--source", help="Source de l'entrée : telco ou kkbox.")
    parser.add_argument("--resume", metavar="RUN_ID", help="Reprendre un run en échec (même proposition).")
    args = parser.parse_args(argv)
    settings = get_settings()
    if args.resume:
        with connect_app(settings) as db:
            run = store.get_run(db, args.resume)
        if run is None or run["kind"] != "retention" or run["user_sub"] != CLI_USER:
            parser.error("run inconnu ou non lancé par la CLI")
        payload = load_demo_input(args.input, run["source"]) if args.input else None
        result = runner.execute(settings, args.resume, payload=payload, resume=True)
    else:
        if not args.input or not args.source:
            parser.error("--input et --source sont obligatoires pour un nouveau run")
        if args.source not in SUPPORTED:
            parser.error(f"source non prise en charge : {assess_source_support(args.source)['reason']}")
        payload = load_demo_input(args.input, args.source)
        run_id = runner.create_run(settings, source=args.source, user_sub=CLI_USER, mode="demo")
        result = runner.execute(settings, run_id, payload=payload)
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0 if result.get("status") in ("succeeded", "no_eligible") else 1


if __name__ == "__main__":
    sys.exit(main())
