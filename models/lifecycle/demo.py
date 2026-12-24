"""Démonstration T25 reproductible hors dépôt.

Copie une base MLflow SQLite existante, crée un run de référence à partir des
métriques agrégées T14 déjà présentes (aucune donnée client), enregistre deux
versions compatibles, les compare, promeut la version 2 puis revient à la 1.
La base source n'est jamais modifiée. Les alias sont vérifiés avec le client
MLflow réel lorsque le paquet ``mlflow`` est installé.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
from pathlib import Path
from typing import Any

from .registry import ModelRegistry, resolve_sqlite_tracking_uri

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
REFERENCE_RUN_NAME = "t14-amex-default-reference"
EXPERIMENT_NAME = "t14-amex-default"
KEY_METRICS = (
    "validation_average_precision",
    "test_average_precision",
    "test_roc_auc",
    "test_f1",
    "test_brier",
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_outside_repo(output_dir: Path) -> None:
    resolved = output_dir.resolve()
    if resolved == REPOSITORY_ROOT or REPOSITORY_ROOT in resolved.parents:
        raise SystemExit("Refus : le dossier de sortie doit être hors du dépôt Git.")


def _find_run_with_xgboost(client: Any, experiment_id: str, expected_feature: str, run_id: str | None) -> str:
    if run_id:
        run = client.get_run(run_id)
        if run.info.status != "FINISHED":
            raise SystemExit("Le run indiqué n'est pas terminé.")
        return run_id
    runs = client.search_runs([experiment_id], order_by=["attributes.start_time DESC"], max_results=100)
    for run in runs:
        params = run.data.params
        if params.get("feature_version") == expected_feature and "xgboost_best_iteration" in params:
            return run.info.run_id
    raise SystemExit("Aucun run XGBoost T14 terminé trouvé dans la base copiée.")


def _find_reference_run(client: Any, experiment_id: str) -> str | None:
    runs = client.search_runs([experiment_id], max_results=200)
    for run in runs:
        if run.data.tags.get("mlflow.runName") == REFERENCE_RUN_NAME and run.info.status == "FINISHED":
            return run.info.run_id
    return None


def _log_reference_run(mlflow: Any, client: Any, experiment_id: str, metadata: dict[str, Any],
                       evaluation: dict[str, Any], experience_dir: Path) -> str:
    existing = _find_reference_run(client, experiment_id)
    if existing:
        return existing
    reference = evaluation["reference_logistique"]
    decision = reference["decision_config"]
    with mlflow.start_run(experiment_id=experiment_id, run_name=REFERENCE_RUN_NAME) as run:
        mlflow.log_params({
            "source": metadata["source"],
            "data_origin": metadata["data_origin"],
            "feature_version": metadata["feature_version"],
            "label_version": metadata["label_version"],
            "decision_version": decision["decision_version"],
            "decision_fingerprint": decision["fingerprint"],
            "threshold": reference["threshold"],
            "rows": metadata["rows"],
            "seed": metadata["seed"],
            "dataset_sha256": metadata["dataset_sha256"],
            "code_revision": metadata["code_revision"],
        })
        metrics: dict[str, float] = {}
        for split in ("validation", "test"):
            for key, value in reference[split].items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    metrics[f"reference_logistique_{split}_{key}"] = float(value)
        metrics["reference_logistique_threshold"] = float(reference["threshold"])
        mlflow.log_metrics(metrics)
        artifact = experience_dir / "reference_logistique.joblib"
        if not artifact.is_file():
            raise SystemExit(f"Artefact T14 introuvable : {artifact}")
        mlflow.log_artifact(str(artifact))
        return str(run.info.run_id)


def run_demo(source_db: Path, experience_dir: Path, output_dir: Path, *, actor: str,
             model_name: str, run_id: str | None) -> dict[str, Any]:
    _check_outside_repo(output_dir)
    source_db = resolve_sqlite_tracking_uri(source_db)
    if not source_db.is_file():
        raise SystemExit(f"Base MLflow source introuvable : {source_db}")
    if output_dir.exists() and any(output_dir.iterdir()):
        raise SystemExit("Le dossier de sortie doit être vide ou inexistant (aucune suppression).")
    os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
    try:
        import mlflow
        from mlflow.tracking import MlflowClient
    except ImportError as exc:  # pragma: no cover - dépend de l'environnement
        raise SystemExit("MLflow est requis pour la démonstration (models/default/requirements.txt).") from exc

    metadata = json.loads((experience_dir / "model_metadata.json").read_text(encoding="utf-8"))
    evaluation = json.loads((experience_dir / "evaluation.json").read_text(encoding="utf-8"))
    source_hash_before = _sha256(source_db)

    output_dir.mkdir(parents=True, exist_ok=True)
    copied_db = output_dir / "tracking.db"
    shutil.copy2(source_db, copied_db)
    artifact_dir = output_dir / "artifacts"
    # La base copiée écrit ses nouveaux artefacts dans le dossier de sortie, pas dans T14.
    with sqlite3.connect(copied_db) as conn:
        conn.execute(
            "UPDATE experiments SET artifact_location=? WHERE name=?",
            (artifact_dir.as_uri(), EXPERIMENT_NAME),
        )
    tracking_uri = f"sqlite:///{copied_db.as_posix()}"
    mlflow.set_tracking_uri(tracking_uri)
    client = MlflowClient(tracking_uri=tracking_uri)
    experiment = client.get_experiment_by_name(EXPERIMENT_NAME)
    if experiment is None:
        raise SystemExit(f"Expérience MLflow absente : {EXPERIMENT_NAME}")

    xgboost_run_id = _find_run_with_xgboost(
        client, experiment.experiment_id, metadata["feature_version"], run_id
    )
    reference_run_id = _log_reference_run(mlflow, client, experiment.experiment_id, metadata,
                                          evaluation, experience_dir)
    registry = ModelRegistry(tracking_uri=tracking_uri)
    version_1 = registry.register_version(
        model_name,
        reference_run_id,
        actor=actor,
        artifact="reference_logistique.joblib",
        description="Référence logistique T14 (métriques agrégées réelles du rapport T14)",
    )
    version_2 = registry.register_version(
        model_name,
        xgboost_run_id,
        actor=actor,
        artifact="model.ubj",
        description="XGBoost T14 (run réel T14)",
    )
    comparison = registry.compare_versions(model_name, 1, 2)
    if not comparison["compatibility"]["compatible"]:
        raise SystemExit("La démonstration exige deux versions compatibles.")
    initial_promotion = registry.promote(
        model_name,
        1,
        actor=actor,
        expected_champion=None,
        reason="Démonstration T25 : mise en service initiale de la référence compatible",
    )
    promotion = registry.promote(
        model_name,
        2,
        actor=actor,
        expected_champion=1,
        reason="Démonstration T25 : promotion du candidat XGBoost compatible",
    )
    rollback = registry.rollback(
        model_name,
        actor=actor,
        expected_champion=2,
        reason="Démonstration T25 : retour arrière vers la référence compatible",
    )
    champion = client.get_model_version_by_alias(model_name, "champion")
    previous = client.get_model_version_by_alias(model_name, "previous")
    source_hash_after = _sha256(source_db)
    if source_hash_after != source_hash_before:
        raise SystemExit("La base MLflow source a été modifiée : démonstration interrompue.")
    selected_deltas = {
        key: comparison["metric_deltas"][key]
        for key in KEY_METRICS
        if key in comparison["metric_deltas"]
    }
    return {
        "task": "T25",
        "source_tracking_db": str(source_db),
        "source_tracking_db_sha256": source_hash_before,
        "source_untouched": source_hash_before == source_hash_after,
        "tracking_db_copy": str(copied_db),
        "output_dir": str(output_dir),
        "mlflow_version": mlflow.__version__,
        "registered_model": model_name,
        "versions": {
            "1": version_1["version"],
            "2": version_2["version"],
        },
        "comparison": {
            "compatible": comparison["compatibility"]["compatible"],
            "blocking_reasons": comparison["compatibility"]["blocking_reasons"],
            "left_feature_version": comparison["compatibility"]["left_feature_version"],
            "right_feature_version": comparison["compatibility"]["right_feature_version"],
            "selected_metric_deltas": selected_deltas,
        },
        "initial_promotion": initial_promotion,
        "promotion": promotion,
        "rollback": rollback,
        "verified_with_mlflow_client": {
            "champion_version": int(champion.version),
            "previous_version": int(previous.version),
            "version_tags": {
                str(item.version): item.tags
                for item in client.search_model_versions(f"name='{model_name}'")
            },
        },
        "events": registry.events(model_name)["items"],
        "limits": [
            "Démonstration sur une copie SQLite locale de la base T14 ; aucun serveur MLflow distant.",
            "La version 1 réutilise les métriques agrégées réelles de la référence logistique T14.",
            "Aucune donnée client n'est copiée dans le rapport de démonstration.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Démonstration T25 promotion et retour arrière")
    parser.add_argument("--source-tracking-db", required=True)
    parser.add_argument("--experience-dir", required=True, help="Dossier T14 hors dépôt")
    parser.add_argument("--output-dir", required=True, help="Nouveau dossier hors dépôt")
    parser.add_argument("--actor", default="demo-admin-t25")
    parser.add_argument("--model", default="amex-default")
    parser.add_argument("--run-id", default=None)
    args = parser.parse_args(argv)
    result = run_demo(
        Path(args.source_tracking_db),
        Path(args.experience_dir),
        Path(args.output_dir),
        actor=args.actor,
        model_name=args.model,
        run_id=args.run_id,
    )
    report = Path(args.output_dir) / "demo_result.json"
    report.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
