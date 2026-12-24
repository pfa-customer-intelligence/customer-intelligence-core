"""CLI locale de cycle de vie des modèles versionnés T25.

Exemple :
    python -m models.lifecycle.cli --tracking-uri sqlite:///.../tracking.db models
    python -m models.lifecycle.cli --tracking-uri ... compare --model amex-default --left 1 --right 2
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from .registry import LifecycleError, ModelRegistry


def _print(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Cycle de vie MLflow (T25)")
    parser.add_argument(
        "--tracking-uri",
        default=os.environ.get("MLFLOW_TRACKING_URI"),
        help="Base MLflow SQLite (sqlite:///.../tracking.db ou chemin)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("models", help="Lister les modèles enregistrés")

    show = sub.add_parser("show", help="Détail d'un modèle et de ses versions")
    show.add_argument("--model", required=True)

    register = sub.add_parser("register", help="Enregistrer une version depuis un run MLflow")
    register.add_argument("--model", required=True)
    register.add_argument("--run-id", required=True)
    register.add_argument("--actor", required=True)
    register.add_argument("--artifact", default=None, help="Artefact du run (ex. model.ubj)")
    register.add_argument("--description", default=None)

    compare = sub.add_parser("compare", help="Comparer deux versions")
    compare.add_argument("--model", required=True)
    compare.add_argument("--left", required=True, type=int)
    compare.add_argument("--right", required=True, type=int)

    promote = sub.add_parser("promote", help="Promouvoir une version comme champion")
    promote.add_argument("--model", required=True)
    promote.add_argument("--version", required=True, type=int)
    promote.add_argument("--actor", required=True)
    promote.add_argument("--expected-champion", type=int, default=None)
    promote.add_argument("--reason", default=None)

    rollback = sub.add_parser("rollback", help="Revenir à la version précédente ou ciblée")
    rollback.add_argument("--model", required=True)
    rollback.add_argument("--actor", required=True)
    rollback.add_argument("--to-version", type=int, default=None)
    rollback.add_argument("--expected-champion", type=int, default=None)
    rollback.add_argument("--reason", default=None)

    events = sub.add_parser("events", help="Journal des actions de cycle de vie")
    events.add_argument("--model", default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        registry = ModelRegistry(tracking_uri=args.tracking_uri)
        if args.command == "models":
            result = registry.list_models()
        elif args.command == "show":
            result = registry.get_model(args.model)
        elif args.command == "register":
            result = registry.register_version(
                args.model,
                args.run_id,
                actor=args.actor,
                artifact=args.artifact,
                description=args.description,
            )
        elif args.command == "compare":
            result = registry.compare_versions(args.model, args.left, args.right)
        elif args.command == "promote":
            result = registry.promote(
                args.model,
                args.version,
                actor=args.actor,
                expected_champion=args.expected_champion,
                reason=args.reason,
            )
        elif args.command == "rollback":
            result = registry.rollback(
                args.model,
                actor=args.actor,
                to_version=args.to_version,
                expected_champion=args.expected_champion,
                reason=args.reason,
            )
        elif args.command == "events":
            result = registry.events(args.model)
        else:  # pragma: no cover - argparse impose les commandes
            raise LifecycleError("invalid_command", "Commande inconnue.", status_code=422)
    except LifecycleError as exc:
        print(json.dumps({"error": {"code": exc.code, "message": exc.message}}, ensure_ascii=False), file=sys.stderr)
        return 1
    _print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
