"""Demonstration reproductible et deterministe de la surveillance T26.

Aucune donnee privee n'est utilisee : les lots synthetiques KKBox
(``kkbox_behavior_v1``, score ``churn_probability``) sont generes avec une
graine fixe dans un dossier de sortie hors du depot Git. La demo execute la
vraie CLI ``python -m infra.monitoring.cli`` (donc le vrai moteur EvidentlyAI)
sur cinq scenarios (temoin stable, derive, qualite sans verite terrain, labels
differes, degradation de performance sans derive) et verifie les statuts,
codes de sortie, alertes et blocs de degradation.

Usage depuis la racine du depot :

    python -m infra.monitoring.demo
    python -m infra.monitoring.demo --output-dir C:\\Users\\...\\Temp\\opencode\\t26-demo
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .report import validate_output_dir

SEED = 20261224
N_ROWS = 240
SOURCE = "kkbox"
SCORE_KIND = "churn_probability"
DATA_ORIGIN = "synthetic"
MODEL_VERSION = "demo-kkbox-model-v1"
FEATURE_VERSION = "kkbox_behavior_v1"
DECISION_VERSION = "demo_kkbox_decision_v1"
THRESHOLD = 0.25
LABEL_VERSION = "kkbox_churn_label_v1"
REPO_ROOT = Path(__file__).resolve().parents[2]


def _repo_relative_batch_names() -> dict[str, str]:
    return {
        "reference": "demo-kkbox-2026-01",
        "current": "demo-kkbox-2026-02",
    }


def _future_labels_frame(
    keys: list[str],
    prediction_at: pd.Timestamp,
    labels: np.ndarray,
) -> pd.DataFrame:
    n = len(keys)
    return pd.DataFrame({
        "customer_key": keys,
        "prediction_at": [prediction_at] * n,
        "expires_at": [prediction_at + pd.Timedelta(10, unit="D")] * n,
        "label_known_at": [prediction_at + pd.Timedelta(40, unit="D")] * n,
        "is_churn": labels.astype(int),
    })


def _base_components(seed: int) -> dict[str, Any]:
    rng = np.random.default_rng(seed)
    n = N_ROWS
    u = (np.arange(n, dtype=float) + 0.5) / n
    permutation = rng.permutation(n)
    transaction = 4.0 + 10.0 * u
    paid_amount = 80.0 + 140.0 * u
    listening_days = 4.0 + 12.0 * u
    listening_seconds = 1000.0 + 4000.0 * u
    probability = 0.08 + 0.54 * u
    noise = rng.normal(0.0, 0.38, n)
    observed = ((probability + noise) >= 0.36).astype(int)
    # Garantir la presence des deux classes observees.
    if observed.min() == observed.max():
        observed[0] = 0
        observed[-1] = 1
    return {
        "transaction": transaction,
        "paid_amount": paid_amount,
        "listening_days": listening_days,
        "listening_seconds": listening_seconds,
        "probability": probability,
        "observed": observed,
        "permutation": permutation,
    }


def _batch_frames(
    components: dict[str, Any],
    *,
    batch_id: str,
    prediction_at: pd.Timestamp,
    result: str,
    labels: np.ndarray,
    missing_mask: np.ndarray | None = None,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    n = N_ROWS
    keys = [f"kkbox:demo-{index:04d}" for index in range(1, n + 1)]
    permutation = components["permutation"]
    if result == "stable":
        transaction = components["transaction"][permutation]
        paid_amount = components["paid_amount"][permutation]
        listening_days = components["listening_days"][permutation]
        listening_seconds = components["listening_seconds"][permutation]
        probability = components["probability"][permutation]
    elif result == "drift":
        transaction = components["transaction"][permutation] + 5.0
        paid_amount = components["paid_amount"][permutation]
        listening_days = components["listening_days"][permutation]
        listening_seconds = components["listening_seconds"][permutation]
        probability = np.clip(components["probability"][permutation] + 0.18, 0.0, 1.0)
    elif result == "missing":
        transaction = components["transaction"][permutation]
        paid_amount = components["paid_amount"][permutation].copy()
        listening_days = components["listening_days"][permutation]
        listening_seconds = components["listening_seconds"][permutation]
        probability = components["probability"][permutation]
        if missing_mask is not None:
            paid_amount[missing_mask] = np.nan
    else:  # pragma: no cover - defensif
        raise ValueError(f"Resultat de scenario inconnu : {result}")
    if result == "stable" or result == "missing":
        paid_amount = np.asarray(paid_amount, dtype=float)

    observed_through = prediction_at
    expires_at = prediction_at + pd.Timedelta(10, unit="D")
    features = pd.DataFrame({
        "customer_key": keys,
        "prediction_at": [prediction_at] * n,
        "transaction_count_30d": np.round(np.asarray(transaction, dtype=float), 6),
        "paid_amount_30d": np.round(np.asarray(paid_amount, dtype=float), 6),
        "listening_days_30d": np.round(np.asarray(listening_days, dtype=float), 6),
        "listening_seconds_30d": np.round(np.asarray(listening_seconds, dtype=float), 6),
        "observed_through": [observed_through] * n,
        "available_at": [observed_through] * n,
        "observation_end": [observed_through] * n,
        "published_at": [observed_through] * n,
        "batch_id": [batch_id] * n,
        "feature_version": [FEATURE_VERSION] * n,
        "data_origin": [DATA_ORIGIN] * n,
    })
    risk_class = np.where(np.asarray(probability) >= THRESHOLD, "1", "0")
    scores = pd.DataFrame({
        "customer_key": keys,
        "prediction_at": [prediction_at] * n,
        "batch_id": [batch_id] * n,
        "feature_version": [FEATURE_VERSION] * n,
        "observed_through": [observed_through] * n,
        "available_at": [observed_through] * n,
        "published_at": [observed_through] * n,
        "observation_end": [observed_through] * n,
        "model_version": [MODEL_VERSION] * n,
        "data_origin": [DATA_ORIGIN] * n,
        "probability": np.round(np.asarray(probability, dtype=float), 8),
        "risk_class": risk_class,
        "horizon": ["30 jours apr\u00e8s expiration"] * n,
        "unit": ["ratio"] * n,
        "threshold": [THRESHOLD] * n,
        "decision_version": [DECISION_VERSION] * n,
        "expires_at": [expires_at] * n,
        "horizon_days_after_expiration": [30] * n,
        "effective_horizon_days": [10.0] * n,
        "eligibility_reason": [None] * n,
    })
    label_frame = _future_labels_frame(keys, prediction_at, labels)
    return features, scores, label_frame


def _run_cli(args: list[str]) -> tuple[int, dict[str, Any], str]:
    command = [sys.executable, "-m", "infra.monitoring.cli", *args]
    completed = subprocess.run(
        command,
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    stdout = completed.stdout.strip()
    payload: dict[str, Any] = {}
    if stdout:
        try:
            payload = json.loads(stdout.splitlines()[-1])
        except json.JSONDecodeError:
            payload = {"raw_stdout": stdout}
    if completed.returncode not in (0, 1, 2):
        raise RuntimeError(
            f"Code de sortie inattendu pour la CLI ({completed.returncode}) : {completed.stderr.strip()}"
        )
    if not payload:
        raise RuntimeError(f"Sortie JSON absente de la CLI : {completed.stderr.strip()}")
    return completed.returncode, payload, completed.stderr.strip()


def _scenario(
    name: str,
    *,
    inputs_dir: Path,
    output_root: Path,
    reference_features: Path,
    current_features: Path,
    reference_scores: Path,
    current_scores: Path,
    labels: Path | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    out_dir = output_root / name
    args = [
        "--reference", str(reference_features),
        "--current", str(current_features),
        "--reference-scores", str(reference_scores),
        "--current-scores", str(current_scores),
        "--source", SOURCE,
        "--score-kind", SCORE_KIND,
        "--output-dir", str(out_dir),
    ]
    if labels is not None:
        args.extend(["--labels", str(labels)])
    if as_of is not None:
        args.extend(["--as-of", as_of])
    exit_code, payload, stderr = _run_cli(args)
    summary_path = out_dir / "monitoring_summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    return {
        "name": name,
        "exit_code": exit_code,
        "status": payload.get("status"),
        "cli_payload": payload,
        "stderr": stderr or None,
        "summary_path": str(summary_path),
        "report_html_path": str(out_dir / "evidently_report.html"),
        "alerts_path": str(out_dir / "monitoring_alerts.json"),
        "summary": summary,
    }


def _alert_brief(summary: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "alert_id": alert["alert_id"],
            "rule_id": alert["rule_id"],
            "severity": alert["severity"],
            "target_name": alert["target_name"],
            "method": alert["method"],
            "measured_value": alert["measured_value"],
            "threshold": alert["threshold"],
            "comparison": alert["comparison"],
        }
        for alert in summary["alerts"]
    ]


def _degradation_brief(summary: dict[str, Any]) -> dict[str, Any]:
    block = summary["performance"]["degradation"]
    return {
        "rule_id": block["rule_id"],
        "status": block["status"],
        "reason": block["reason"],
        "min_matured_samples": block["min_matured_samples"],
        "triggered_metrics": block["triggered_metrics"],
        "checks": {
            name: {
                "measured_value": check["measured_value"],
                "threshold": check["threshold"],
                "degraded": check["degraded"],
            }
            for name, check in block["checks"].items()
        },
    }


def run_demo(output_dir: Path | None = None) -> dict[str, Any]:
    if output_dir is None:
        output_dir = Path(tempfile.gettempdir()) / "opencode" / "t26-monitoring-demo"
    out_dir = validate_output_dir(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    inputs_dir = out_dir / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)
    components = _base_components(SEED)
    reference_prediction = pd.Timestamp("2026-01-20T00:00:00Z")
    current_prediction = pd.Timestamp("2026-02-20T00:00:00Z")
    names = _repo_relative_batch_names()
    path_ref_features = inputs_dir / "reference_features.parquet"
    path_cur_features = inputs_dir / "current_features.parquet"
    path_ref_scores = inputs_dir / "reference_scores.parquet"
    path_cur_scores = inputs_dir / "current_scores.parquet"
    path_labels = inputs_dir / "labels.parquet"
    labels_as_of = "2026-05-01T00:00:00Z"
    labels_early_as_of = "2026-03-15T00:00:00Z"
    # Les cles demo-0001..0240 sont associees aux lignes permutees : les labels
    # observes suivent la meme permutation pour rester alignes sur chaque cle.
    labels = components["observed"][components["permutation"]]

    def write_pair(
        *,
        result: str,
        cur_labels: np.ndarray,
        missing_mask: np.ndarray | None = None,
    ) -> None:
        ref_f, ref_s, ref_l = _batch_frames(
            components,
            batch_id=names["reference"],
            prediction_at=reference_prediction,
            result="stable",
            labels=labels,
        )
        cur_f, cur_s, cur_l = _batch_frames(
            components,
            batch_id=names["current"],
            prediction_at=current_prediction,
            result=result,
            labels=cur_labels,
            missing_mask=missing_mask,
        )
        # Le fichier de variables/scores contient un seul lot a la fois : les
        # lots de reference et courant sont ecrits dans des fichiers separes.
        ref_f.to_parquet(path_ref_features, index=False)
        ref_s.to_parquet(path_ref_scores, index=False)
        cur_f.to_parquet(path_cur_features, index=False)
        cur_s.to_parquet(path_cur_scores, index=False)
        pd.concat([ref_l, cur_l], ignore_index=True).to_parquet(path_labels, index=False)

    scenarios: list[dict[str, Any]] = []
    checks: dict[str, bool] = {}

    # 1) Temoin stable + labels matures : aucune alerte, performance evaluee.
    write_pair(result="stable", cur_labels=labels)
    stable = _scenario(
        "temoin_stable",
        inputs_dir=inputs_dir,
        output_root=out_dir,
        reference_features=path_ref_features,
        current_features=path_cur_features,
        reference_scores=path_ref_scores,
        current_scores=path_cur_scores,
        labels=path_labels,
        as_of=labels_as_of,
    )
    stable_summary = stable["summary"]
    checks["temoin_stable_sans_alerte"] = (
        stable["exit_code"] == 0
        and stable["status"] == "sans_alerte"
        and stable_summary["alert_counts"]["total"] == 0
        and stable_summary["drift"]["global"]["status"] == "calcule"
        and stable_summary["drift"]["global"]["drifted"] is False
        and stable_summary["performance"]["reference"]["status"] == "calcule"
        and stable_summary["performance"]["current"]["status"] == "calcule"
        and stable_summary["performance"]["degradation"]["status"] == "non_detectee"
        and stable_summary["performance"]["degradation"]["triggered_metrics"] == []
        and stable_summary["registry"]["status"] == "non_configure"
    )
    scenarios.append({
        "name": stable["name"],
        "exit_code": stable["exit_code"],
        "status": stable["status"],
        "alert_counts": stable_summary["alert_counts"],
        "alerts": _alert_brief(stable_summary),
        "drift": {
            "global_status": stable_summary["drift"]["global"]["status"],
            "global_share": stable_summary["drift"]["global"]["share"],
            "global_drifted": stable_summary["drift"]["global"]["drifted"],
            "columns": {
                key: {
                    "status": value["status"],
                    "measured_value": value["measured_value"],
                    "threshold": value["threshold"],
                    "drifted": value["drifted"],
                }
                for key, value in stable_summary["drift"]["columns"].items()
            },
        },
        "performance": {
            side: {
                "status": stable_summary["performance"][side]["status"],
                "reason": stable_summary["performance"][side]["reason"],
                "metrics": stable_summary["performance"][side]["metrics"],
            }
            for side in ("reference", "current")
        },
        "degradation": _degradation_brief(stable_summary),
        "registry_status": stable_summary["registry"]["status"],
        "files": {
            "report_html": stable["report_html_path"],
            "summary_json": stable["summary_path"],
            "alerts_json": stable["alerts_path"],
        },
    })

    # 2) Derive ciblee d'une variable numerique et du score (dans [0,1]).
    write_pair(result="drift", cur_labels=labels)
    drift = _scenario(
        "derive_variable_et_score",
        inputs_dir=inputs_dir,
        output_root=out_dir,
        reference_features=path_ref_features,
        current_features=path_cur_features,
        reference_scores=path_ref_scores,
        current_scores=path_cur_scores,
        labels=path_labels,
        as_of=labels_as_of,
    )
    drift_summary = drift["summary"]
    rule_ids = {(a["rule_id"], a["target_name"]) for a in drift_summary["alerts"]}
    checks["derive_variable_et_score_detectees"] = (
        drift["exit_code"] == 1
        and drift["status"] == "alerte"
        and ("derive_variable", "transaction_count_30d") in rule_ids
        and ("derive_score", "churn_probability") in rule_ids
        # La derive statistique ne declenche pas a elle seule l'alerte de
        # degradation : celle-ci reste gouvernee par les labels matures.
        and drift_summary["performance"]["degradation"]["status"] == "non_detectee"
        and all(alert["rule_id"] != "degradation_performance" for alert in drift_summary["alerts"])
    )
    scenarios.append({
        "name": drift["name"],
        "exit_code": drift["exit_code"],
        "status": drift["status"],
        "alert_counts": drift_summary["alert_counts"],
        "alerts": _alert_brief(drift_summary),
        "drift": {
            "global_status": drift_summary["drift"]["global"]["status"],
            "global_share": drift_summary["drift"]["global"]["share"],
            "global_drifted": drift_summary["drift"]["global"]["drifted"],
            "columns": {
                key: {
                    "status": value["status"],
                    "measured_value": value["measured_value"],
                    "threshold": value["threshold"],
                    "drifted": value["drifted"],
                }
                for key, value in drift_summary["drift"]["columns"].items()
            },
        },
        "performance": {
            side: {
                "status": drift_summary["performance"][side]["status"],
                "reason": drift_summary["performance"][side]["reason"],
                "metrics": drift_summary["performance"][side]["metrics"],
            }
            for side in ("reference", "current")
        },
        "degradation": _degradation_brief(drift_summary),
        "registry_status": drift_summary["registry"]["status"],
        "files": {
            "report_html": drift["report_html_path"],
            "summary_json": drift["summary_path"],
            "alerts_json": drift["alerts_path"],
        },
    })

    # 3) Qualite : taux de valeurs manquantes > seuil et absence de labels.
    missing_mask = np.zeros(N_ROWS, dtype=bool)
    missing_mask[: int(round(0.12 * N_ROWS))] = True
    write_pair(result="missing", cur_labels=labels, missing_mask=missing_mask)
    quality = _scenario(
        "qualite_et_sans_verite_terrain",
        inputs_dir=inputs_dir,
        output_root=out_dir,
        reference_features=path_ref_features,
        current_features=path_cur_features,
        reference_scores=path_ref_scores,
        current_scores=path_cur_scores,
        labels=None,
        as_of=None,
    )
    quality_summary = quality["summary"]
    quality_rules = {(a["rule_id"], a["target_name"]) for a in quality_summary["alerts"]}
    checks["qualite_manquants_detectee_et_performance_non_evaluable"] = (
        quality["exit_code"] == 1
        and quality["status"] == "alerte"
        and ("taux_valeurs_manquantes_depasse", "paid_amount_30d") in quality_rules
        and quality_summary["performance"]["current"]["status"] == "non_evaluable"
        and quality_summary["performance"]["current"]["reason"] == "verite_terrain_absente"
        and quality_summary["performance"]["current"]["metrics"] is None
        and quality_summary["performance"]["degradation"]["status"] == "non_evaluable"
        and quality_summary["performance"]["degradation"]["reason"] == "verite_terrain_absente"
        and all(alert["rule_id"] != "degradation_performance" for alert in quality_summary["alerts"])
    )
    scenarios.append({
        "name": quality["name"],
        "exit_code": quality["exit_code"],
        "status": quality["status"],
        "alert_counts": quality_summary["alert_counts"],
        "alerts": _alert_brief(quality_summary),
        "performance": {
            side: {
                "status": quality_summary["performance"][side]["status"],
                "reason": quality_summary["performance"][side]["reason"],
                "metrics": quality_summary["performance"][side]["metrics"],
            }
            for side in ("reference", "current")
        },
        "degradation": _degradation_brief(quality_summary),
        "registry_status": quality_summary["registry"]["status"],
        "files": {
            "report_html": quality["report_html_path"],
            "summary_json": quality["summary_path"],
            "alerts_json": quality["alerts_path"],
        },
    })

    # 4) Labels differes : le lot courant n'est pas encore mature a as_of.
    write_pair(result="stable", cur_labels=labels)
    delayed = _scenario(
        "labels_differes",
        inputs_dir=inputs_dir,
        output_root=out_dir,
        reference_features=path_ref_features,
        current_features=path_cur_features,
        reference_scores=path_ref_scores,
        current_scores=path_cur_scores,
        labels=path_labels,
        as_of=labels_early_as_of,
    )
    delayed_summary = delayed["summary"]
    checks["labels_differes_exclus_et_reference_mature"] = (
        delayed["exit_code"] == 0
        and delayed["status"] == "sans_alerte"
        and delayed_summary["performance"]["reference"]["status"] == "calcule"
        and delayed_summary["performance"]["current"]["status"] == "non_evaluable"
        and delayed_summary["performance"]["current"]["reason"] == "horizon_non_atteint"
        and delayed_summary["performance"]["current"]["coverage"]["horizon_non_atteint"] == N_ROWS
        and delayed_summary["performance"]["degradation"]["status"] == "non_evaluable"
        and delayed_summary["performance"]["degradation"]["reason"] == "metriques_matures_insuffisantes"
        and all(alert["rule_id"] != "degradation_performance" for alert in delayed_summary["alerts"])
    )
    scenarios.append({
        "name": delayed["name"],
        "exit_code": delayed["exit_code"],
        "status": delayed["status"],
        "alert_counts": delayed_summary["alert_counts"],
        "alerts": _alert_brief(delayed_summary),
        "performance": {
            side: {
                "status": delayed_summary["performance"][side]["status"],
                "reason": delayed_summary["performance"][side]["reason"],
                "metrics": delayed_summary["performance"][side]["metrics"],
                "coverage": delayed_summary["performance"][side]["coverage"],
            }
            for side in ("reference", "current")
        },
        "degradation": _degradation_brief(delayed_summary),
        "registry_status": delayed_summary["registry"]["status"],
        "files": {
            "report_html": delayed["report_html_path"],
            "summary_json": delayed["summary_path"],
            "alerts_json": delayed["alerts_path"],
        },
    })

    # 5) Degradation de performance observee sans derive statistique :
    # variables et score strictement identiques au temoin, labels observes
    # inverses (anomalie de collecte simulee). Seuls ROC AUC et le score de
    # Brier depassent les seuils ; aucune alerte de derive n'est emise.
    write_pair(result="stable", cur_labels=1 - labels)
    degraded = _scenario(
        "degradation_performance_sans_derive",
        inputs_dir=inputs_dir,
        output_root=out_dir,
        reference_features=path_ref_features,
        current_features=path_cur_features,
        reference_scores=path_ref_scores,
        current_scores=path_cur_scores,
        labels=path_labels,
        as_of=labels_as_of,
    )
    degraded_summary = degraded["summary"]
    degradation_rule_ids = {
        (alert["rule_id"], alert["target_name"]) for alert in degraded_summary["alerts"]
    }
    degraded_block = degraded_summary["performance"]["degradation"]
    checks["degradation_performance_sans_derive"] = (
        degraded["exit_code"] == 1
        and degraded["status"] == "alerte"
        and degraded_summary["drift"]["global"]["drifted"] is False
        and degraded_summary["drift"]["global"]["share"] == 0.0
        and degraded_block["status"] == "detectee"
        and degraded_block["triggered_metrics"] == ["roc_auc", "brier_score"]
        and degradation_rule_ids == {
            ("degradation_performance", "roc_auc"),
            ("degradation_performance", "brier_score"),
        }
        and all(
            alert["rule_id"] == "degradation_performance"
            and alert["is_simulated"] is True
            and alert["report_ref"]["section"] == "performance"
            for alert in degraded_summary["alerts"]
        )
    )
    scenarios.append({
        "name": degraded["name"],
        "exit_code": degraded["exit_code"],
        "status": degraded["status"],
        "alert_counts": degraded_summary["alert_counts"],
        "alerts": _alert_brief(degraded_summary),
        "drift": {
            "global_status": degraded_summary["drift"]["global"]["status"],
            "global_share": degraded_summary["drift"]["global"]["share"],
            "global_drifted": degraded_summary["drift"]["global"]["drifted"],
            "columns": {
                key: {
                    "status": value["status"],
                    "measured_value": value["measured_value"],
                    "threshold": value["threshold"],
                    "drifted": value["drifted"],
                }
                for key, value in degraded_summary["drift"]["columns"].items()
            },
        },
        "performance": {
            side: {
                "status": degraded_summary["performance"][side]["status"],
                "reason": degraded_summary["performance"][side]["reason"],
                "metrics": degraded_summary["performance"][side]["metrics"],
            }
            for side in ("reference", "current")
        },
        "degradation": _degradation_brief(degraded_summary),
        "registry_status": degraded_summary["registry"]["status"],
        "files": {
            "report_html": degraded["report_html_path"],
            "summary_json": degraded["summary_path"],
            "alerts_json": degraded["alerts_path"],
        },
    })

    result = {
        "schema_version": "monitoring_demo_v1",
        "description": (
            "Demonstration reproductible T26 : donnees synthetiques generees localement "
            "avec une graine fixe, aucun identifiant ni jeu prive."
        ),
        "deterministic": True,
        "seed": SEED,
        "source": SOURCE,
        "score_kind": SCORE_KIND,
        "data_origin": DATA_ORIGIN,
        "model_version": MODEL_VERSION,
        "feature_version": FEATURE_VERSION,
        "rule_version": stable_summary["rule_version"],
        "rule_fingerprint": stable_summary["rule_fingerprint"],
        "evidently_version": stable_summary["engine"]["version"],
        "output_dir": str(out_dir),
        "inputs": {
            "reference_features": str(path_ref_features),
            "current_features": str(path_cur_features),
            "reference_scores": str(path_ref_scores),
            "current_scores": str(path_cur_scores),
            "labels": str(path_labels),
            "as_of_mature": labels_as_of,
            "as_of_early": labels_early_as_of,
        },
        "scenarios": scenarios,
        "checks": checks,
        "all_expected": all(checks.values()),
    }
    result_path = out_dir / "demo_result.json"
    result_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    result["result_path"] = str(result_path)
    return result


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except Exception:
            pass
    parser = argparse.ArgumentParser(
        prog="python -m infra.monitoring.demo",
        description=__doc__,
    )
    parser.add_argument(
        "--output-dir",
        help="Dossier de sortie HORS du depot Git (defaut : %TEMP%/opencode/t26-monitoring-demo).",
    )
    args = parser.parse_args(argv)
    try:
        result = run_demo(Path(args.output_dir) if args.output_dir else None)
    except Exception as exc:
        sys.stderr.write(json.dumps({
            "status": "erreur_technique",
            "error": {"code": getattr(exc, "code", "erreur_demo"), "message": str(exc)},
        }, ensure_ascii=False) + "\n")
        return 2
    sys.stdout.write(json.dumps({
        "schema_version": result["schema_version"],
        "status": "ok" if result["all_expected"] else "echec_verification",
        "all_expected": result["all_expected"],
        "checks": result["checks"],
        "evidently_version": result["evidently_version"],
        "result_path": result["result_path"],
        "output_dir": result["output_dir"],
        "scenarios": [
            {
                "name": scenario["name"],
                "exit_code": scenario["exit_code"],
                "status": scenario["status"],
                "alerts": len(scenario["alerts"]),
                "rules": sorted({alert["rule_id"] for alert in scenario["alerts"]}),
            }
            for scenario in result["scenarios"]
        ],
    }, ensure_ascii=False, indent=2) + "\n")
    return 0 if result["all_expected"] else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
