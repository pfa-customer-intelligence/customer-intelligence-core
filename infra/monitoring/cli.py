"""CLI de surveillance des donnees et modeles (T26, EvidentlyAI).

Usage depuis la racine du depot :

    python -m infra.monitoring.cli --reference ... --current ... \
        --source kkbox --score-kind churn_probability --output-dir <hors depot>

Codes de sortie :
- 0 : execution reussie, aucune alerte metier ;
- 1 : execution reussie, au moins une alerte metier (derive, qualite ou degradation de performance) ;
- 2 : entree invalide, population incompatible, registre T25 incompatible ou erreur technique.

Les rapports et resumes sont toujours ecrits hors du depot Git. La sortie
standard est un objet JSON court ; le detail complet est dans
``monitoring_summary.json`` et ``monitoring_alerts.json``.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from .config import ERROR_SCHEMA_VERSION, RULE_VERSION
from .errors import MonitoringEngineError, MonitoringInputError
from .report import run_monitoring, validate_output_dir


def _configure_stdout() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, allow_nan=False) + "\n")
    sys.stdout.flush()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m infra.monitoring.cli",
        description=(
            "Surveillance T26 des donnees et modeles avec EvidentlyAI : qualite, "
            "distributions, derive par variable/score et performance observee sur labels matures."
        ),
    )
    parser.add_argument("--reference", required=True, help="Fichier de variables du lot de reference (Parquet/CSV/JSON).")
    parser.add_argument("--current", required=True, help="Fichier de variables du lot courant (Parquet/CSV/JSON).")
    parser.add_argument("--source", required=True, help="Source : kkbox, amex, telco ou bank.")
    parser.add_argument(
        "--score-kind", required=True,
        help=(
            "Type de score : churn_probability, default_probability, survival_3m/6m/12m, "
            "revenue_clv, margin_clv, monthly_revenue, segment, risk_value_segment."
        ),
    )
    parser.add_argument("--reference-scores", help="Fichier de scores du lot de reference (sortie T11/T14/T15 ou export model_metrics).")
    parser.add_argument("--current-scores", help="Fichier de scores du lot courant (sortie T11/T14/T15 ou export model_metrics).")
    parser.add_argument("--score-column", help="Colonne de score explicite si le fichier de scores en contient plusieurs.")
    parser.add_argument("--reference-batch-id", help="Lot de reference a selectionner si le fichier en contient plusieurs.")
    parser.add_argument("--current-batch-id", help="Lot courant a selectionner si le fichier en contient plusieurs.")
    parser.add_argument("--labels", help="Fichier de labels separes (verite terrain, colonne label_known_at obligatoire pour evaluer la maturite).")
    parser.add_argument(
        "--as-of",
        help=(
            "Instant ISO 8601 UTC de la surveillance pour la maturite des labels "
            "(defaut : fin de periode du lot courant)."
        ),
    )
    parser.add_argument("--data-origin", help="Origine des donnees si absente des fichiers : observed, synthetic ou replayed.")
    parser.add_argument("--model-version", help="Version du modele si absente des fichiers.")
    parser.add_argument(
        "--registry-uri",
        help=(
            "Base MLflow SQLite du registre T25 (chemin ou sqlite:///...) verifiee en lecture "
            "seule : la version enregistree doit correspondre au run model_version du lot."
        ),
    )
    parser.add_argument(
        "--registry-model",
        help="Nom du modele dans le registre T25 (optionnel si le run model_version est unique).",
    )
    parser.add_argument("--output-dir", required=True, help="Dossier de sortie HORS du depot Git (HTML Evidently + JSON).")
    return parser


def _error_payload(status: str, error: MonitoringInputError | MonitoringEngineError | Exception) -> dict[str, Any]:
    if isinstance(error, (MonitoringInputError, MonitoringEngineError)):
        error_payload = error.as_dict()
    else:  # pragma: no cover - filet de securite
        error_payload = {
            "code": "erreur_interne",
            "message": f"Erreur technique inattendue ({type(error).__name__}).",
        }
    return {
        "schema_version": ERROR_SCHEMA_VERSION,
        "status": status,
        "exit_code": 2,
        "rule_version": RULE_VERSION,
        "error": error_payload,
    }


def main(argv: list[str] | None = None) -> int:
    _configure_stdout()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        output_dir = Path(args.output_dir)
        # Valider le dossier de sortie avant tout chargement pour ne jamais
        # ecrire dans le depot, meme en cas d'erreur d'entree.
        validate_output_dir(output_dir)
        summary = run_monitoring(
            reference=Path(args.reference),
            current=Path(args.current),
            source=args.source,
            score_kind=args.score_kind,
            output_dir=output_dir,
            reference_scores=Path(args.reference_scores) if args.reference_scores else None,
            current_scores=Path(args.current_scores) if args.current_scores else None,
            score_column=args.score_column,
            reference_batch_id=args.reference_batch_id,
            current_batch_id=args.current_batch_id,
            labels=Path(args.labels) if args.labels else None,
            as_of=args.as_of,
            data_origin=args.data_origin,
            model_version=args.model_version,
            registry_uri=args.registry_uri,
            registry_model=args.registry_model,
        )
    except MonitoringInputError as exc:
        _emit(_error_payload("invalide", exc))
        return 2
    except MonitoringEngineError as exc:
        _emit(_error_payload("erreur_technique", exc))
        return 2
    except Exception as exc:  # pragma: no cover - filet de securite
        _emit(_error_payload("erreur_technique", exc))
        return 2

    exit_code = 1 if summary["status"] == "alerte" else 0
    out_dir = Path(args.output_dir).resolve()
    outputs = summary["outputs"]
    _emit({
        "schema_version": "monitoring_cli_result_v1",
        "status": summary["status"],
        "exit_code": exit_code,
        "rule_version": summary["rule_version"],
        "rule_fingerprint": summary["rule_fingerprint"],
        "source": summary["source"],
        "score_kind": summary["score_kind"],
        "data_origin": summary["data_origin"],
        "model_version": summary["model_version"],
        "registry_status": summary["registry"]["status"],
        "alert_counts": summary["alert_counts"],
        "alerts": summary["alert_counts"]["total"],
        "output_dir": str(out_dir),
        "files": {
            "report_html": str(out_dir / outputs["report_html"]),
            "summary_json": str(out_dir / outputs["summary_json"]),
            "alerts_json": str(out_dir / outputs["alerts_json"]),
        },
        "message": (
            "Execution reussie avec alerte(s) metier."
            if exit_code == 1
            else "Execution reussie sans alerte metier."
        ),
    })
    return exit_code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
