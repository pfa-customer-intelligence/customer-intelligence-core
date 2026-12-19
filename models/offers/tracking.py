"""Enregistrement optionnel des simulations T16 dans MLflow.

MLflow est utilisé dès les expérimentations (condition de passage Phase 3), mais
le moteur reste testable sans le paquet installé : l'import est volontairement
différé et une erreur explicite est renvoyée si l'option est demandée sans MLflow.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Mapping

DEFAULT_TRACKING_DIR = Path.home() / "code" / "pfa-ci" / "data" / "offers" / "mlflow"


def default_tracking_uri() -> str:
    """URI locale par défaut (SQLite), stockée hors du dépôt Git."""
    configured = os.environ.get("MLFLOW_TRACKING_URI")
    if configured:
        return configured
    return f"sqlite:///{(DEFAULT_TRACKING_DIR / 'tracking.db').resolve().as_posix()}"


def log_simulation(
    run_name: str,
    report: Mapping[str, Any],
    *,
    tracking_uri: str | None = None,
) -> str:
    """Journalise un rapport de simulation et renvoie l'identifiant du run."""
    try:
        import mlflow  # type: ignore[import-not-found]
    except ImportError as exc:  # pragma: no cover - dépend de l'environnement
        raise RuntimeError(
            "MLflow n'est pas installé. Utilisez 'pip install -r models/offers/requirements.txt' "
            "ou omettez --log-mlflow."
        ) from exc

    mlflow.set_tracking_uri(tracking_uri or default_tracking_uri())
    with mlflow.start_run(run_name=run_name) as run:
        mlflow.log_params(
            {
                "rules_version": report["rules_version"],
                "catalog_version": report["catalog_version"],
                "rules_fingerprint": report["rules_fingerprint"],
                "budget_engaged": str(report["budget_engaged"]).lower(),
                "scenario_count": len(report["scenarios"]),
            }
        )
        metrics: dict[str, float] = {}
        for scenario in report["scenarios"]:
            prefix = str(scenario["name"]).replace(":", "_").replace(" ", "_")
            metrics[f"{prefix}.simulated_cost"] = float(scenario["cost"]["simulated_total"])
            metrics[f"{prefix}.hypothetical_gain"] = float(
                scenario["hypothetical_gain"]["total"]
            )
            metrics[f"{prefix}.selected_count"] = float(len(scenario["selected"]))
        mlflow.log_metrics(metrics)
        mlflow.log_dict(dict(report), "offers_simulation.json")
    return str(run.info.run_id)
