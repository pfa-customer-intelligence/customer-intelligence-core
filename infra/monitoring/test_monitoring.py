"""Tests T26 de la surveillance des donnees et modeles (EvidentlyAI).

Chaque test construit ses propres lots synthetiques avec une graine fixe et
appelle le vrai moteur EvidentlyAI via ``infra.monitoring``. Les sorties sont
ecrites dans ``tmp_path`` (hors du depot Git).
"""

from __future__ import annotations

import ast
import copy
import hashlib
import importlib.util
import json
import math
import re
import sqlite3
import subprocess
import sys
import types
import warnings
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from infra.monitoring import cli, report as report_module
from infra.monitoring.alerts import alert_id
from infra.monitoring.config import RULES, RULES_FINGERPRINT, load_rules, rule_fingerprint
from infra.monitoring.contracts import (
    source_contract,
    AMEX_CATEGORICAL_FEATURES,
    AMEX_NUMERIC_FEATURES,
    BANK_SEGMENTS,
    SCORE_KINDS,
    SOURCE_CONTRACTS,
    TELCO_CATEGORICAL_FEATURES,
    TELCO_NUMERIC_FEATURES,
    resolve_score,
)
from infra.monitoring.errors import MonitoringEngineError, MonitoringInputError
from infra.monitoring.inputs import load_batch, parse_utc_series
from infra.monitoring.performance import (
    _binary_metrics,
    _multiclass_metrics,
    _regression_metrics,
    evaluate_performance_degradation,
)
from infra.monitoring.quality import (
    _quality_findings_for_batch,
    evaluate_quality_and_distributions,
    monitored_columns,
    summarize_batch_distributions,
)
from infra.monitoring.registry import disabled_registry, verify_registry_model
from infra.monitoring.report import (
    ALERTS_FILENAME,
    HTML_FILENAME,
    SUMMARY_FILENAME,
    _assert_no_identifiers,
    _sample_identifiers,
    run_monitoring,
    validate_output_dir,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SEED = 261226
N_ROWS = 160
SOURCE = "kkbox"
SCORE_KIND = "churn_probability"
DATA_ORIGIN = "synthetic"
MODEL_VERSION = "t26-kkbox-model-v1"
FEATURE_VERSION = "kkbox_behavior_v1"
DECISION_VERSION = "t26_kkbox_decision_v1"
THRESHOLD = 0.45
HORIZON = "30 jours apr\u00e8s expiration"
REF_BATCH = "t26-ref-2026-01"
CUR_BATCH = "t26-cur-2026-02"
REF_PRED = pd.Timestamp("2026-01-20T00:00:00Z")
CUR_PRED = pd.Timestamp("2026-02-20T00:00:00Z")
DEFAULT_AS_OF = "2026-05-01T00:00:00Z"
FEATURE_COLUMNS = (
    "transaction_count_30d",
    "paid_amount_30d",
    "listening_days_30d",
    "listening_seconds_30d",
)
T24_ALERT_FIELDS = {
    "alert_id", "rule_id", "rule_version", "rule_fingerprint", "severity",
    "status", "source", "resource_type", "resource_id", "customer_key",
    "title", "message", "occurred_at", "details",
}
T26_ALERT_FIELDS = {
    "period", "target_role", "target_name", "variable", "score", "method",
    "measured_value", "threshold", "comparison", "action", "report_ref",
}


def _components(seed: int = SEED, n: int = N_ROWS) -> dict[str, np.ndarray]:
    rng = np.random.default_rng(seed)
    transaction = rng.normal(8.0, 2.0, n).clip(0.0, None)
    paid = rng.gamma(4.0, 35.0, n)
    listening_days = rng.uniform(2.0, 18.0, n)
    listening_seconds = rng.normal(3000.0, 800.0, n).clip(0.0, None)
    signal = (
        0.8 * (transaction - 8.0) / 2.0
        + 0.6 * (paid - 140.0) / 70.0
        + 0.4 * (listening_days - 10.0) / 5.0
    )
    probability = 1.0 / (1.0 + np.exp(-(-0.15 + 0.6 * signal)))
    noise = rng.normal(0.0, 0.18, n)
    observed = ((probability + noise) >= 0.5).astype(int)
    permutation = rng.permutation(n)
    return {
        "transaction": transaction,
        "paid": paid,
        "listening_days": listening_days,
        "listening_seconds": listening_seconds,
        "probability": probability,
        "observed": observed,
        "permutation": permutation,
    }


def _batch_frames(
    components: dict[str, np.ndarray],
    *,
    batch_id: str,
    prediction_at: pd.Timestamp,
    key_prefix: str,
    result: str,
    labels: np.ndarray,
    missing_mask: np.ndarray | None = None,
    label_known_at: list[pd.Timestamp] | np.ndarray | None = None,
    expires_at: list[pd.Timestamp] | None = None,
    include_label_known_at: bool = True,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    n = N_ROWS
    permutation = components["permutation"]
    transaction = components["transaction"][permutation].copy()
    paid = components["paid"][permutation].copy()
    listening_days = components["listening_days"][permutation].copy()
    listening_seconds = components["listening_seconds"][permutation].copy()
    probability = components["probability"][permutation].copy()
    if result == "drift_variable":
        transaction = transaction + 3.0
    elif result == "drift_score":
        probability = np.clip(probability + 0.18, 0.001, 0.999)
    elif result == "drift_all":
        transaction = transaction + 3.5
        paid = paid + 130.0
        listening_days = listening_days + 3.0
        listening_seconds = listening_seconds + 1600.0
        probability = np.clip(probability + 0.18, 0.001, 0.999)
    elif result != "stable":
        raise ValueError(f"Resultat inconnu : {result}")
    if missing_mask is not None:
        paid = paid.copy()
        paid[np.asarray(missing_mask, dtype=bool)] = np.nan

    keys = [f"{SOURCE}:{key_prefix}-{index:04d}" for index in range(1, n + 1)]
    default_expires = prediction_at + pd.Timedelta(1, unit="D")
    default_known = prediction_at + pd.Timedelta(31, unit="D")
    expires_values = [default_expires] * n if expires_at is None else list(expires_at)
    known_values = [default_known] * n if label_known_at is None else list(label_known_at)

    features = pd.DataFrame({
        "customer_key": keys,
        "prediction_at": [prediction_at] * n,
        "transaction_count_30d": transaction,
        "paid_amount_30d": paid,
        "listening_days_30d": listening_days,
        "listening_seconds_30d": listening_seconds,
        "observed_through": [prediction_at] * n,
        "available_at": [prediction_at] * n,
        "observation_end": [prediction_at] * n,
        "published_at": [prediction_at] * n,
        "batch_id": [batch_id] * n,
        "feature_version": [FEATURE_VERSION] * n,
        "data_origin": [DATA_ORIGIN] * n,
    })
    risk_class = np.where(probability >= THRESHOLD, "1", "0")
    scores = pd.DataFrame({
        "customer_key": keys,
        "prediction_at": [prediction_at] * n,
        "batch_id": [batch_id] * n,
        "feature_version": [FEATURE_VERSION] * n,
        "observed_through": [prediction_at] * n,
        "available_at": [prediction_at] * n,
        "published_at": [prediction_at] * n,
        "observation_end": [prediction_at] * n,
        "model_version": [MODEL_VERSION] * n,
        "data_origin": [DATA_ORIGIN] * n,
        "probability": probability,
        "risk_class": risk_class,
        "horizon": [HORIZON] * n,
        "unit": ["ratio"] * n,
        "threshold": [THRESHOLD] * n,
        "decision_version": [DECISION_VERSION] * n,
        "expires_at": expires_values,
        "horizon_days_after_expiration": [30] * n,
        "effective_horizon_days": [1.0] * n,
        "eligibility_reason": [None] * n,
    })
    labels_frame = pd.DataFrame({
        "customer_key": keys,
        "prediction_at": [prediction_at] * n,
        "expires_at": expires_values,
        "label_known_at": known_values,
        "is_churn": np.asarray(labels, dtype=int),
    })
    if not include_label_known_at:
        labels_frame = labels_frame.drop(columns=["label_known_at"])
    return features, scores, labels_frame


def _make_case(
    *,
    result: str = "stable",
    missing_mask: np.ndarray | None = None,
    current_labels: np.ndarray | None = None,
    ref_labels: np.ndarray | None = None,
    current_label_known_at: list[pd.Timestamp] | None = None,
    ref_label_known_at: list[pd.Timestamp] | None = None,
    current_expires_at: list[pd.Timestamp] | None = None,
    ref_expires_at: list[pd.Timestamp] | None = None,
    include_label_known_at: bool = True,
) -> dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]]:
    components = _components()
    aligned_observed = components["observed"][components["permutation"]]
    reference = _batch_frames(
        components,
        batch_id=REF_BATCH,
        prediction_at=REF_PRED,
        key_prefix="t26-ref",
        result="stable",
        labels=aligned_observed if ref_labels is None else ref_labels,
        label_known_at=ref_label_known_at,
        expires_at=ref_expires_at,
        include_label_known_at=include_label_known_at,
    )
    current = _batch_frames(
        components,
        batch_id=CUR_BATCH,
        prediction_at=CUR_PRED,
        key_prefix="t26-cur",
        result=result,
        labels=aligned_observed if current_labels is None else current_labels,
        missing_mask=missing_mask,
        label_known_at=current_label_known_at,
        expires_at=current_expires_at,
        include_label_known_at=include_label_known_at,
    )
    return {"reference": reference, "current": current}


def _write_case(
    base: Path,
    case: dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]],
    *,
    include_labels: bool = True,
) -> dict[str, Path]:
    base.mkdir(parents=True, exist_ok=True)
    paths: dict[str, Path] = {}
    ref_features, ref_scores, ref_labels = case["reference"]
    cur_features, cur_scores, cur_labels = case["current"]
    targets = {
        "reference_features": ref_features,
        "reference_scores": ref_scores,
        "current_features": cur_features,
        "current_scores": cur_scores,
    }
    if include_labels:
        targets["reference_labels"] = ref_labels
        targets["current_labels"] = cur_labels
    for name, frame in targets.items():
        path = base / f"{name}.parquet"
        frame.to_parquet(path, index=False)
        paths[name] = path
    if include_labels:
        labels = pd.concat([ref_labels, cur_labels], ignore_index=True)
        labels_path = base / "labels.parquet"
        labels.to_parquet(labels_path, index=False)
        paths["labels"] = labels_path
    return paths


def _run_case(
    base: Path,
    paths: dict[str, Path],
    *,
    labels: bool = True,
    as_of: str | None = DEFAULT_AS_OF,
    out_name: str = "out",
    reference_batch_id: str | None = REF_BATCH,
    current_batch_id: str | None = CUR_BATCH,
    reference: Path | None = None,
    current: Path | None = None,
    reference_scores: Path | None = None,
    current_scores: Path | None = None,
    source: str = SOURCE,
    score_kind: str = SCORE_KIND,
    score_column: str | None = None,
    data_origin: str | None = None,
    model_version: str | None = None,
    registry_uri: str | Path | None = None,
    registry_model: str | None = None,
    rules: dict | None = None,
) -> tuple[dict, Path]:
    out = base / out_name
    summary = run_monitoring(
        reference=reference if reference is not None else paths["reference_features"],
        current=current if current is not None else paths["current_features"],
        reference_scores=reference_scores if reference_scores is not None else paths["reference_scores"],
        current_scores=current_scores if current_scores is not None else paths["current_scores"],
        reference_batch_id=reference_batch_id,
        current_batch_id=current_batch_id,
        source=source,
        score_kind=score_kind,
        score_column=score_column,
        labels=paths.get("labels") if labels else None,
        as_of=as_of,
        data_origin=data_origin,
        model_version=model_version,
        registry_uri=registry_uri,
        registry_model=registry_model,
        rules=rules,
        output_dir=out,
    )
    return summary, out


def _cli_argv(
    paths: dict[str, Path],
    out: Path,
    *,
    labels: bool = True,
    as_of: str | None = DEFAULT_AS_OF,
    source: str = SOURCE,
    score_kind: str = SCORE_KIND,
    extra: list[str] | None = None,
    reference_batch_id: str = REF_BATCH,
    current_batch_id: str = CUR_BATCH,
) -> list[str]:
    args = [
        "--reference", str(paths["reference_features"]),
        "--current", str(paths["current_features"]),
        "--reference-scores", str(paths["reference_scores"]),
        "--current-scores", str(paths["current_scores"]),
        "--reference-batch-id", reference_batch_id,
        "--current-batch-id", current_batch_id,
        "--source", source,
        "--score-kind", score_kind,
        "--output-dir", str(out),
    ]
    if labels and paths.get("labels") is not None:
        args.extend(["--labels", str(paths["labels"])])
    if as_of is not None:
        args.extend(["--as-of", as_of])
    if extra:
        args.extend(extra)
    return args


def _call_cli(capsys: pytest.CaptureFixture[str], argv: list[str]) -> tuple[int, dict, str]:
    code = cli.main(argv)
    captured = capsys.readouterr()
    lines = [line for line in captured.out.splitlines() if line.strip()]
    assert lines, f"Sortie standard vide (stderr={captured.err!r})"
    payload = json.loads(lines[-1])
    return code, payload, captured.err


def _read_outputs(out: Path) -> tuple[dict, dict, str]:
    summary = json.loads((out / SUMMARY_FILENAME).read_text(encoding="utf-8"))
    alerts = json.loads((out / ALERTS_FILENAME).read_text(encoding="utf-8"))
    html = (out / HTML_FILENAME).read_text(encoding="utf-8")
    return summary, alerts, html


def _alerts_by_rule(summary: dict) -> dict[str, dict]:
    result: dict[str, dict] = {}
    for alert in summary["alerts"]:
        result.setdefault(alert["rule_id"], alert)
    return result


def _check_alert_contract(alert: dict, *, source: str = SOURCE) -> None:
    assert T24_ALERT_FIELDS <= set(alert)
    assert T26_ALERT_FIELDS <= set(alert)
    assert re.fullmatch(r"[0-9a-f]{64}", alert["alert_id"])
    assert alert["source"] == source
    assert alert["status"] == "active"
    assert alert["severity"] in {"haute", "moyenne", "basse"}
    assert alert["customer_key"] is None
    assert alert["rule_version"] == "monitoring_rules_v1"
    assert len(alert["rule_fingerprint"]) == 64
    assert set(alert["period"]) >= {"batch_id", "batch_role", "start", "end"}
    assert isinstance(alert["report_ref"], dict)
    assert alert["report_ref"]["html"] == HTML_FILENAME
    assert alert["report_ref"]["summary"] == SUMMARY_FILENAME
    assert alert["report_ref"]["alerts"] == ALERTS_FILENAME
    assert alert["report_ref"]["section"] in {"drift", "quality", "performance"}
    assert alert["action"].strip()
    assert alert["title"].strip()
    assert alert["message"].strip()


def test_01_temoin_stable_sans_alerte(tmp_path, capsys):
    case = _make_case()
    paths = _write_case(tmp_path / "inputs", case)
    out = tmp_path / "out"
    code, payload, stderr = _call_cli(capsys, _cli_argv(paths, out))
    assert code == 0
    assert stderr.strip() == ""
    assert payload["schema_version"] == "monitoring_cli_result_v1"
    assert payload["status"] == "sans_alerte"
    assert payload["exit_code"] == 0
    assert payload["alerts"] == 0
    assert Path(payload["files"]["report_html"]).exists()
    assert Path(payload["files"]["summary_json"]).exists()
    assert Path(payload["files"]["alerts_json"]).exists()

    summary, alerts_payload, html = _read_outputs(out)
    assert summary["schema_version"] == "monitoring_summary_v1"
    assert summary["status"] == "sans_alerte"
    assert summary["alert_counts"] == {"total": 0, "haute": 0, "moyenne": 0, "basse": 0}
    assert summary["alerts"] == []
    assert alerts_payload["schema_version"] == "monitoring_alerts_v1"
    assert alerts_payload["alerts"] == []
    assert summary["source"] == SOURCE
    assert summary["score_kind"] == SCORE_KIND
    assert summary["data_origin"] == DATA_ORIGIN
    assert summary["model_version"] == MODEL_VERSION
    assert summary["feature_version"] == FEATURE_VERSION
    assert summary["period"]["reference"]["batch_id"] == REF_BATCH
    assert summary["period"]["current"]["batch_id"] == CUR_BATCH
    assert summary["population"]["compatible"] is True
    for side in ("reference", "current"):
        batch_block = summary["batches"][side]
        assert batch_block["score_input_format"] == "tuples_scores"
        assert batch_block["score_column"] == "probability"
        assert batch_block["score_rows_matched"] == N_ROWS
        assert batch_block["rows_without_score"] == 0

    # Parametres centralises et versionnes.
    params = summary["drift"]["parameters"]
    assert params["numerical"]["method"] == "wasserstein"
    assert params["numerical"]["threshold"] == 0.2
    assert params["numerical"]["min_samples"] == 50
    assert params["numerical"]["comparison"] == ">="
    assert params["numerical"]["metric_direction"] == "higher_is_more_drifted"
    assert params["categorical"]["method"] == "jensen_shannon"
    assert params["categorical"]["threshold"] == 0.15
    assert params["probability"]["threshold"] == 0.2
    assert summary["drift"]["evidently_version"] == summary["engine"]["version"]

    # Toutes les distributions sont identiques : zero est une mesure reelle.
    columns = summary["drift"]["columns"]
    assert set(columns) == {*FEATURE_COLUMNS, SCORE_KIND, "label"}
    for name, item in columns.items():
        assert item["status"] == "calcule", name
        assert item["reason"] is None, name
        assert item["measured_value"] == 0.0, name
        assert item["drifted"] is False, name
        assert item["reference_count"] == N_ROWS
        assert item["current_count"] == N_ROWS
    assert columns[SCORE_KIND]["role"] == "score"
    assert columns["label"]["role"] == "classe_predite_ou_segment"

    global_block = summary["drift"]["global"]
    assert global_block["status"] == "calcule"
    assert global_block["evaluated_count"] == 5
    assert global_block["drifted_count"] == 0
    assert global_block["share"] == 0.0
    assert global_block["drifted"] is False

    quality = summary["quality"]
    assert quality["reference"]["schema"]["row_count"] == N_ROWS
    assert quality["current"]["schema"]["row_count"] == N_ROWS
    for name in (*FEATURE_COLUMNS, SCORE_KIND, "label"):
        assert quality["current"]["columns"][name]["missing_rate"] == 0.0
        assert quality["current"]["columns"][name]["status"] == "calcule"
    distributions = summary["distributions"]
    assert distributions["score_availability"]["status"] == "calcule"
    assert distributions["score_availability"]["reference"]["available"] == N_ROWS
    assert distributions["current"][SCORE_KIND]["min"] >= 0.0
    assert distributions["current"][SCORE_KIND]["max"] <= 1.0

    for side in ("reference", "current"):
        block = summary["performance"][side]
        assert block["status"] == "calcule"
        assert block["status_label"] == "performance observée calculée"
        assert block["reason"] is None
        assert block["metrics"]["n"] == N_ROWS
        assert block["metrics"]["accuracy"] is not None
        assert block["metrics"]["roc_auc"] is not None
        assert block["coverage"]["evaluated_rows"] == N_ROWS
    assert summary["performance"]["comparison"]["status"] == "calcule"
    assert summary["performance"]["comparison"]["metrics_delta_courant_moins_reference"]["accuracy"] == 0.0

    # Registre T25 non configure : bloc deterministe, aucune ecriture.
    assert summary["registry"]["enabled"] is False
    assert summary["registry"]["status"] == "non_configure"
    assert summary["registry"]["reason"] == "registre_non_fourni"
    assert summary["registry"]["model"] is None
    assert summary["registry"]["compatibility"] is None
    assert summary["rules_snapshot"]["performance"]["degradation"]["rule_id"] == "degradation_performance"
    assert summary["rules_snapshot"]["performance"]["degradation"]["min_matured_samples"] == 100

    # Aucune degradation : lots identiques, ecarts nuls sur chaque metrique configuree.
    degradation = summary["performance"]["degradation"]
    assert degradation["rule_id"] == "degradation_performance"
    assert degradation["enabled"] is True
    assert degradation["evaluation"] == "binary"
    assert degradation["status"] == "non_detectee"
    assert degradation["reason"] is None
    assert degradation["min_matured_samples"] == 100
    assert degradation["comparison"] == ">="
    assert degradation["metric_direction"] == "higher_is_more_degraded"
    assert degradation["thresholds"] == {
        "roc_auc": 0.05, "accuracy": 0.15, "f1": 0.15, "brier_score": 0.05,
    }
    assert degradation["reference_evaluated_rows"] == N_ROWS
    assert degradation["current_evaluated_rows"] == N_ROWS
    assert set(degradation["checks"]) == {"roc_auc", "accuracy", "f1", "brier_score"}
    assert degradation["triggered_metrics"] == []
    assert degradation["unavailable_metrics"] == []
    for name, check in degradation["checks"].items():
        assert check["metric"] == name
        assert check["reference"] == check["current"]
        assert check["delta_courant_moins_reference"] == 0.0
        assert check["measured_value"] == 0.0
        assert check["degraded"] is False
        assert check["comparison"] == ">="
    assert degradation["checks"]["roc_auc"]["threshold"] == 0.05
    assert degradation["checks"]["roc_auc"]["direction"] == "higher_is_better"
    assert degradation["checks"]["brier_score"]["direction"] == "lower_is_better"
    assert degradation["checks"]["accuracy"]["threshold"] == 0.15
    assert "validation humaine" in degradation["interpretation"]

    # Rapport Evidently reel, sans identifiant client.
    assert html.lstrip().startswith("<!DOCTYPE html>")
    assert "</html>" in html[-200:]
    assert len(html.encode("utf-8")) > 500_000
    assert "Value Drift" in html
    assert "kkbox:t26-ref-" not in html
    assert "kkbox:t26-cur-" not in html
    assert "kkbox:t26-ref-" not in (out / SUMMARY_FILENAME).read_text(encoding="utf-8")
    assert "kkbox:t26-cur-" not in (out / ALERTS_FILENAME).read_text(encoding="utf-8")


def test_02_derive_variable_numerique(tmp_path):
    case = _make_case(result="drift_variable")
    paths = _write_case(tmp_path / "inputs", case)
    summary, out = _run_case(tmp_path, paths)

    assert summary["status"] == "alerte"
    assert summary["alert_counts"]["total"] == 1
    alert = summary["alerts"][0]
    _check_alert_contract(alert)
    assert alert["rule_id"] == "derive_variable"
    assert alert["severity"] == "moyenne"
    assert alert["target_role"] == "variable"
    assert alert["target_name"] == "transaction_count_30d"
    assert alert["variable"] == "transaction_count_30d"
    assert alert["score"] == SCORE_KIND
    assert alert["method"] == "wasserstein"
    assert alert["comparison"] == ">="
    assert alert["threshold"] == 0.2
    assert alert["measured_value"] >= 0.2
    assert alert["period"]["batch_id"] == CUR_BATCH
    assert alert["period"]["batch_role"] == "current"
    assert alert["period"]["reference_batch_id"] == REF_BATCH
    assert alert["period"]["current_batch_id"] == CUR_BATCH
    assert alert["occurred_at"] == "2026-02-20T00:00:00Z"
    assert alert["report_ref"]["summary_path"] == "/drift/columns/transaction_count_30d"
    assert alert["report_ref"]["target"] == "transaction_count_30d"
    assert "reentrainement" in alert["action"]
    assert "validation humaine" in alert["action"]
    assert "ne mesure pas la performance" in alert["message"]
    assert alert["is_simulated"] is True

    column = summary["drift"]["columns"]["transaction_count_30d"]
    assert column["status"] == "calcule"
    assert column["drifted"] is True
    assert column["measured_value"] == alert["measured_value"]
    assert column["threshold"] == 0.2
    assert column["metric_direction"] == "higher_is_more_drifted"
    assert column["evidently_test_status"] == "TestStatus.FAIL"
    for name in ("paid_amount_30d", "listening_days_30d", "listening_seconds_30d", SCORE_KIND):
        assert summary["drift"]["columns"][name]["measured_value"] == 0.0
        assert summary["drift"]["columns"][name]["drifted"] is False
    global_block = summary["drift"]["global"]
    assert global_block["status"] == "calcule"
    assert global_block["evaluated_count"] == 5
    assert global_block["drifted_count"] == 1
    assert global_block["share"] == 0.2
    assert global_block["drifted"] is False
    assert summary["performance"]["current"]["status"] == "calcule"
    assert (out / HTML_FILENAME).exists()


def test_03_derive_score_dans_intervalle_zero_un(tmp_path):
    case = _make_case(result="drift_score")
    paths = _write_case(tmp_path / "inputs", case)
    summary, out = _run_case(tmp_path, paths)

    assert summary["status"] == "alerte"
    by_rule = _alerts_by_rule(summary)
    assert "derive_score" in by_rule
    alert = by_rule["derive_score"]
    _check_alert_contract(alert)
    assert alert["severity"] == "haute"
    assert alert["target_role"] == "score"
    assert alert["target_name"] == SCORE_KIND
    assert alert["variable"] is None
    assert alert["score"] == SCORE_KIND
    assert alert["method"] == "wasserstein"
    assert alert["threshold"] == 0.2
    assert alert["comparison"] == ">="
    assert alert["measured_value"] >= 0.2
    assert alert["period"]["batch_id"] == CUR_BATCH
    assert alert["report_ref"]["summary_path"] == f"/drift/columns/{SCORE_KIND}"

    column = summary["drift"]["columns"][SCORE_KIND]
    assert column["role"] == "score"
    assert column["type"] == "numerique"
    assert column["status"] == "calcule"
    assert column["drifted"] is True
    assert column["measured_value"] == alert["measured_value"]
    assert column["threshold"] == 0.2
    assert column["min_samples"] == 50
    assert column["reference_count"] == N_ROWS
    assert column["current_count"] == N_ROWS

    score_dist = summary["distributions"]["current"][SCORE_KIND]
    assert 0.0 <= score_dist["min"] <= score_dist["max"] <= 1.0
    assert summary["performance"]["current"]["metrics"] is not None
    assert "derive_score" not in {
        item["rule_id"]
        for item in summary["alerts"]
        if item["rule_id"] == "derive_globale" and item["target_name"] != "global"
    }
    assert summary["drift"]["global"]["drifted"] is False
    assert summary["drift"]["global"]["share"] == 0.2
    assert (out / SUMMARY_FILENAME).exists()


def test_03b_regle_globale_derive(tmp_path):
    case = _make_case(result="drift_all")
    paths = _write_case(tmp_path / "inputs", case)
    summary, _ = _run_case(tmp_path, paths)

    by_rule = _alerts_by_rule(summary)
    assert "derive_globale" in by_rule
    alert = by_rule["derive_globale"]
    _check_alert_contract(alert)
    assert alert["severity"] == "haute"
    assert alert["target_role"] == "global"
    assert alert["target_name"] == "global"
    assert alert["method"] == "part_colonnes_derivees"
    assert alert["threshold"] == 0.5
    assert alert["comparison"] == ">="
    assert alert["measured_value"] >= 0.5
    assert alert["report_ref"]["summary_path"] == "/drift/global"
    global_block = summary["drift"]["global"]
    assert global_block["status"] == "calcule"
    assert global_block["drifted"] is True
    assert global_block["share"] == alert["measured_value"]
    assert global_block["drifted_count"] / global_block["evaluated_count"] == global_block["share"]
    assert global_block["evaluated_count"] == 5
    assert set(global_block["drifted_columns"]) == {
        "transaction_count_30d", "paid_amount_30d", "listening_days_30d",
        "listening_seconds_30d", SCORE_KIND,
    }


def test_04_qualite_taux_valeurs_manquantes(tmp_path):
    mask = np.zeros(N_ROWS, dtype=bool)
    mask[:20] = True
    case = _make_case(result="stable", missing_mask=mask)
    paths = _write_case(tmp_path / "inputs", case)
    summary, _ = _run_case(tmp_path, paths)

    by_rule = _alerts_by_rule(summary)
    assert "taux_valeurs_manquantes_depasse" in by_rule
    alert = by_rule["taux_valeurs_manquantes_depasse"]
    _check_alert_contract(alert)
    assert alert["severity"] == "moyenne"
    assert alert["target_role"] == "variable"
    assert alert["target_name"] == "paid_amount_30d"
    assert alert["variable"] == "paid_amount_30d"
    assert alert["method"] == "taux_valeurs_manquantes"
    assert alert["measured_value"] == 0.125
    assert alert["threshold"] == 0.05
    assert alert["comparison"] == ">"
    assert alert["period"]["batch_id"] == CUR_BATCH
    assert alert["report_ref"]["section"] == "quality"
    assert alert["report_ref"]["summary_path"] == "/quality/current/columns/paid_amount_30d"

    quality = summary["quality"]
    block = quality["current"]["columns"]["paid_amount_30d"]
    assert block["status"] == "calcule"
    assert block["missing_count"] == 20
    assert block["missing_rate"] == 0.125
    assert block["availability_rate"] == 0.875
    assert block["all_null"] is False
    assert quality["reference"]["columns"]["paid_amount_30d"]["missing_rate"] == 0.0
    assert quality["current"]["columns"]["transaction_count_30d"]["missing_rate"] == 0.0
    # Aucune valeur nulle n'est confondue avec une indisponibilite.
    assert summary["drift"]["columns"]["paid_amount_30d"]["status"] == "calcule"
    assert summary["drift"]["columns"]["paid_amount_30d"]["measured_value"] is not None


def _export_model_metrics(scores: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({
        "customer_key": scores["customer_key"],
        "source": SOURCE,
        "batch_id": scores["batch_id"],
        "kind": SCORE_KIND,
        "as_of": scores["prediction_at"],
        "value": scores["probability"],
        "label": scores["risk_class"],
        "unit": "ratio",
        "horizon": HORIZON,
        "version": MODEL_VERSION,
        "data_origin": DATA_ORIGIN,
        "reason": None,
        "explanations": [json.dumps({"threshold": THRESHOLD, "decision_version": DECISION_VERSION})] * len(scores),
    })


def test_05_absence_verite_terrain_label_classe_predite(tmp_path):
    case = _make_case(result="drift_all")
    paths = _write_case(tmp_path / "inputs", case, include_labels=False)
    ref_features, ref_scores, _ = case["reference"]
    cur_features, cur_scores, _ = case["current"]
    export_ref = _export_model_metrics(ref_scores)
    export_cur = _export_model_metrics(cur_scores)
    export_ref_path = tmp_path / "inputs" / "reference_model_metrics.parquet"
    export_cur_path = tmp_path / "inputs" / "current_model_metrics.parquet"
    export_ref.to_parquet(export_ref_path, index=False)
    export_cur.to_parquet(export_cur_path, index=False)

    out = tmp_path / "out"
    summary = run_monitoring(
        reference=paths["reference_features"],
        current=paths["current_features"],
        reference_scores=export_ref_path,
        current_scores=export_cur_path,
        reference_batch_id=REF_BATCH,
        current_batch_id=CUR_BATCH,
        source=SOURCE,
        score_kind=SCORE_KIND,
        labels=None,
        as_of=None,
        output_dir=out,
    )
    assert summary["status"] == "alerte"
    assert summary["alert_counts"]["total"] >= 1
    assert summary["batches"]["current"]["score_input_format"] == "model_metrics"
    assert summary["batches"]["current"]["score_column"] == "value"
    assert summary["batches"]["reference"]["score_column"] == "value"
    assert summary["batches"]["current"]["score_rows_matched"] == N_ROWS
    assert summary["batches"]["current"]["score_present"] is True
    assert summary["batches"]["current"]["predicted_label_present"] is True

    # --score-column explicite introuvable dans l'export model_metrics : refus.
    with pytest.raises(MonitoringInputError) as excinfo:
        run_monitoring(
            reference=paths["reference_features"],
            current=paths["current_features"],
            reference_scores=export_ref_path,
            current_scores=export_cur_path,
            reference_batch_id=REF_BATCH,
            current_batch_id=CUR_BATCH,
            source=SOURCE,
            score_kind=SCORE_KIND,
            score_column="colonne_inexistante",
            labels=None,
            as_of=None,
            output_dir=tmp_path / "out_absente",
        )
    assert excinfo.value.code == "colonne_obligatoire_absente"
    assert excinfo.value.details["column"] == "colonne_inexistante"
    assert not (tmp_path / "out_absente" / SUMMARY_FILENAME).exists()

    # La colonne label de l'export est une classe predite, jamais une verite terrain.
    assert summary["drift"]["columns"]["label"]["role"] == "classe_predite_ou_segment"
    assert "jamais une verite terrain" in summary["performance"]["label_policy"]
    assert summary["performance"]["not_evaluable_label"] == "performance non évaluable"
    for side in ("reference", "current"):
        block = summary["performance"][side]
        assert block["status"] == "non_evaluable"
        assert block["status_label"] == "performance non évaluable"
        assert block["reason"] == "verite_terrain_absente"
        assert block["metrics"] is None
        assert block["coverage"]["matured_rows"] == 0
        assert block["label_column"] is None
        assert "accuracy" not in block
        assert "precision" not in block
    assert summary["performance"]["comparison"] == {
        "status": "non_evaluable",
        "reason": "verite_terrain_absente",
        "metrics_delta_courant_moins_reference": None,
    }
    degradation = summary["performance"]["degradation"]
    assert degradation["status"] == "non_evaluable"
    assert degradation["reason"] == "verite_terrain_absente"
    assert degradation["checks"] == {}
    assert degradation["triggered_metrics"] == []
    assert "degradation_performance" not in _alerts_by_rule(summary)

    by_rule = _alerts_by_rule(summary)
    assert "derive_score" in by_rule
    assert by_rule["derive_score"]["measured_value"] >= 0.2
    assert "derive_classe_predite" in by_rule
    assert by_rule["derive_classe_predite"]["target_role"] == "classe_predite_ou_segment"
    assert by_rule["derive_classe_predite"]["target_name"] == "label"
    assert "classe predite" in by_rule["derive_classe_predite"]["message"]
    assert summary["drift"]["global"]["drifted"] is True
    assert summary["drift"]["global"]["share"] >= 0.5

    # Aucune alerte ne pretend mesurer une baisse de precision.
    serialized_alerts = json.dumps(summary["alerts"], ensure_ascii=False).lower()
    assert "baisse" not in serialized_alerts
    assert "precision" not in serialized_alerts
    assert "accuracy" not in serialized_alerts
    for alert in summary["alerts"]:
        _check_alert_contract(alert)
        if alert["rule_id"].startswith("derive_"):
            assert "ne mesure pas la performance" in alert["message"]
            assert "validation humaine" in alert["action"]


def _expected_binary_metrics(labels: np.ndarray, probabilities: np.ndarray, threshold: float) -> dict:
    from sklearn.metrics import roc_auc_score

    y_true = labels.astype(int)
    y_pred = (probabilities >= threshold).astype(int)
    tp = int(((y_pred == 1) & (y_true == 1)).sum())
    fp = int(((y_pred == 1) & (y_true == 0)).sum())
    tn = int(((y_pred == 0) & (y_true == 0)).sum())
    fn = int(((y_pred == 0) & (y_true == 1)).sum())
    total = int(len(y_true))
    accuracy = (tp + tn) / total
    precision = tp / (tp + fp) if (tp + fp) else None
    recall = tp / (tp + fn) if (tp + fn) else None
    specificity = tn / (tn + fp) if (tn + fp) else None
    f1 = 2 * precision * recall / (precision + recall) if (precision is not None and recall is not None and (precision + recall)) else 0.0
    return {
        "n": total,
        "positives": int((y_true == 1).sum()),
        "negatives": int((y_true == 0).sum()),
        "confusion_matrix": {"tn": tn, "fp": fp, "fn": fn, "tp": tp},
        "accuracy": round(accuracy, 6),
        "precision": round(precision, 6),
        "recall": round(recall, 6),
        "specificity": round(specificity, 6) if specificity is not None else None,
        "f1": round(f1, 6),
        "roc_auc": round(float(roc_auc_score(y_true, probabilities)), 6),
        "brier_score": round(float(np.mean((probabilities - y_true) ** 2)), 6),
        "observed_rate": round(float(np.mean(y_true)), 6),
        "predicted_positive_rate": round(float(np.mean(y_pred)), 6),
        "mean_predicted_event_probability": round(float(np.mean(probabilities)), 6),
        "decision_threshold": round(threshold, 6),
    }


def test_06_labels_differes_maturite_et_une_seule_classe(tmp_path):
    components = _components()
    aligned_labels = components["observed"][components["permutation"]]
    aligned_probabilities = components["probability"][components["permutation"]]

    # A) 90 observations matures, 70 observations recentes exclues.
    as_of_partial = "2026-04-11T00:00:00Z"
    as_of_ts = pd.Timestamp(as_of_partial)
    mature_count = 90
    known_dates = (
        [CUR_PRED + pd.Timedelta(31, unit="D")] * mature_count
        + [as_of_ts + pd.Timedelta(5, unit="D")] * (N_ROWS - mature_count)
    )
    case = _make_case(result="stable", current_label_known_at=known_dates)
    paths = _write_case(tmp_path / "partial", case)
    summary, _ = _run_case(tmp_path / "partial", paths, as_of=as_of_partial)

    ref_block = summary["performance"]["reference"]
    cur_block = summary["performance"]["current"]
    assert ref_block["status"] == "calcule"
    assert ref_block["coverage"]["matured_rows"] == N_ROWS
    assert cur_block["status"] == "calcule"
    assert cur_block["coverage"]["labeled_rows_matched"] == N_ROWS
    assert cur_block["coverage"]["matured_rows"] == mature_count
    assert cur_block["coverage"]["horizon_non_atteint"] == N_ROWS - mature_count
    assert cur_block["coverage"]["evaluated_rows"] == mature_count
    assert cur_block["coverage"]["coverage_rate_evaluated_vs_batch"] == round(mature_count / N_ROWS, 6)
    assert cur_block["coverage"]["coverage_rate_matured_vs_matched"] == round(mature_count / N_ROWS, 6)
    assert cur_block["coverage"]["coverage_rate_evaluated_vs_matured"] == 1.0

    expected_ref = _expected_binary_metrics(aligned_labels, aligned_probabilities, THRESHOLD)
    expected_cur = _expected_binary_metrics(
        aligned_labels[:mature_count], aligned_probabilities[:mature_count], THRESHOLD
    )
    for key, expected in expected_ref.items():
        assert ref_block["metrics"][key] == expected, f"reference {key}"
    for key, expected in expected_cur.items():
        assert cur_block["metrics"][key] == expected, f"current {key}"
    assert cur_block["metrics"]["n"] == mature_count
    assert cur_block["metrics"]["score_orientation"] == "probabilite_evenement"
    comparison = summary["performance"]["comparison"]
    assert comparison["status"] == "calcule"
    delta = comparison["metrics_delta_courant_moins_reference"]
    assert delta["accuracy"] == round(expected_cur["accuracy"] - expected_ref["accuracy"], 6)
    assert delta["f1"] == round(expected_cur["f1"] - expected_ref["f1"], 6)
    # 90 observations matures seulement : sous le plancher de 100 de la regle de
    # degradation, aucune alerte de degradation n'est produite.
    degradation_partial = summary["performance"]["degradation"]
    assert degradation_partial["status"] == "non_evaluable"
    assert degradation_partial["reason"] == "effectif_mature_insuffisant"
    assert degradation_partial["reference_evaluated_rows"] == N_ROWS
    assert degradation_partial["current_evaluated_rows"] == mature_count
    assert degradation_partial["min_matured_samples"] == 100
    assert degradation_partial["checks"] == {}
    assert degradation_partial["triggered_metrics"] == []
    assert "degradation_performance" not in _alerts_by_rule(summary)

    # B) Aucun label courant mature au 15/03 : exclusion complete, motif explicite.
    case = _make_case(result="stable")
    paths = _write_case(tmp_path / "early", case)
    summary_early, _ = _run_case(tmp_path / "early", paths, as_of="2026-03-15T00:00:00Z")
    assert summary_early["performance"]["reference"]["status"] == "calcule"
    current_early = summary_early["performance"]["current"]
    assert current_early["status"] == "non_evaluable"
    assert current_early["status_label"] == "performance non évaluable"
    assert current_early["reason"] == "horizon_non_atteint"
    assert current_early["metrics"] is None
    assert current_early["coverage"]["matured_rows"] == 0
    assert current_early["coverage"]["horizon_non_atteint"] == N_ROWS
    assert summary_early["performance"]["comparison"]["status"] == "non_evaluable"
    assert summary_early["performance"]["degradation"]["status"] == "non_evaluable"
    assert summary_early["performance"]["degradation"]["reason"] == "metriques_matures_insuffisantes"
    assert "degradation_performance" not in _alerts_by_rule(summary_early)

    # C) Une seule classe observee apres maturite : performance non evaluable.
    case = _make_case(result="stable", current_labels=np.zeros(N_ROWS, dtype=int))
    paths = _write_case(tmp_path / "one_class", case)
    summary_one, _ = _run_case(tmp_path / "one_class", paths)
    assert summary_one["performance"]["reference"]["status"] == "calcule"
    one_class = summary_one["performance"]["current"]
    assert one_class["status"] == "non_evaluable"
    assert one_class["status_label"] == "performance non évaluable"
    assert one_class["reason"] == "une_seule_classe"
    assert one_class["metrics"] is None
    assert one_class["observed_classes"] == {"0": N_ROWS}
    assert one_class["coverage"]["evaluated_rows"] == N_ROWS
    assert summary_one["performance"]["comparison"]["status"] == "non_evaluable"
    assert summary_one["performance"]["degradation"]["status"] == "non_evaluable"
    assert summary_one["performance"]["degradation"]["reason"] == "metriques_matures_insuffisantes"
    assert "degradation_performance" not in _alerts_by_rule(summary_one)

    # D) Colonne label_known_at absente : date de disponibilite inconnue.
    case = _make_case(result="stable", include_label_known_at=False)
    paths = _write_case(tmp_path / "no_known_at", case)
    summary_nodate, _ = _run_case(tmp_path / "no_known_at", paths)
    for side in ("reference", "current"):
        block = summary_nodate["performance"][side]
        assert block["status"] == "non_evaluable"
        assert block["status_label"] == "performance non évaluable"
        assert block["reason"] == "date_connaissance_label_absente"
        assert block["metrics"] is None
        assert block["coverage"]["date_connaissance_label_absente"] == N_ROWS
    assert summary_nodate["performance"]["provenance"]["metadata_fichier"].startswith("absentes_verifiees")
    assert summary_nodate["performance"]["degradation"]["status"] == "non_evaluable"
    assert summary_nodate["performance"]["degradation"]["reason"] == "metriques_matures_insuffisantes"
    assert "degradation_performance" not in _alerts_by_rule(summary_nodate)

    # E) --as-of omis avec labels : fin de periode du lot courant par defaut.
    case = _make_case(result="stable")
    paths = _write_case(tmp_path / "no_as_of", case)
    summary_default, _ = _run_case(tmp_path / "no_as_of", paths, as_of=None)
    assert summary_default["performance"]["as_of"] == "2026-02-20T00:00:00Z"
    # Reference : label connu exactement a J+31 (2026-02-20) -> mature a as_of.
    ref_default = summary_default["performance"]["reference"]
    assert ref_default["as_of"] == "2026-02-20T00:00:00Z"
    assert ref_default["status"] == "calcule"
    assert ref_default["reason"] is None
    assert ref_default["metrics"]["n"] == N_ROWS
    assert ref_default["coverage"]["matured_rows"] == N_ROWS
    assert ref_default["coverage"]["evaluated_rows"] == N_ROWS
    # Courant : label connu a J+31 (2026-03-23) > as_of -> exclu.
    cur_default = summary_default["performance"]["current"]
    assert cur_default["as_of"] == "2026-02-20T00:00:00Z"
    assert cur_default["status"] == "non_evaluable"
    assert cur_default["reason"] == "horizon_non_atteint"
    assert cur_default["coverage"]["horizon_non_atteint"] == N_ROWS
    assert cur_default["coverage"]["matured_rows"] == 0
    assert cur_default["metrics"] is None
    assert summary_default["performance"]["comparison"]["status"] == "non_evaluable"
    assert summary_default["performance"]["degradation"]["status"] == "non_evaluable"
    assert summary_default["performance"]["degradation"]["reason"] == "metriques_matures_insuffisantes"


def test_07_entrees_invalides_et_codes_sortie(tmp_path, capsys):
    def expect_cli_error(
        name: str,
        case: dict,
        expected_code: str,
        *,
        labels: bool = True,
        as_of: str | None = DEFAULT_AS_OF,
        source: str = SOURCE,
        score_kind: str = SCORE_KIND,
        extra: list[str] | None = None,
        include_labels: bool = True,
        message_contains: str | None = None,
    ) -> dict:
        base = tmp_path / name
        paths = _write_case(base / "inputs", case, include_labels=include_labels)
        out = base / "out"
        argv = _cli_argv(
            paths, out, labels=labels, as_of=as_of,
            source=source, score_kind=score_kind, extra=extra,
        )
        code, payload, _stderr = _call_cli(capsys, argv)
        assert code == 2
        assert payload["schema_version"] == "monitoring_error_v1"
        assert payload["status"] == "invalide"
        assert payload["exit_code"] == 2
        assert payload["rule_version"] == "monitoring_rules_v1"
        error = payload["error"]
        assert error["code"] == expected_code, error
        assert error["message"].strip()
        if message_contains:
            assert message_contains in error["message"]
        assert not (out / SUMMARY_FILENAME).exists()
        assert not (out / ALERTS_FILENAME).exists()
        assert not (out / HTML_FILENAME).exists()
        return error

    # Lot vide.
    case = _make_case()
    case["current"] = (case["current"][0].iloc[0:0].copy(), case["current"][1], case["current"][2])
    expect_cli_error("lot_vide", case, "lot_vide", message_contains="vide")

    # Colonne obligatoire absente.
    case = _make_case()
    case["current"] = (
        case["current"][0].drop(columns=["transaction_count_30d"]),
        case["current"][1], case["current"][2],
    )
    error = expect_cli_error("colonne_absente", case, "colonne_obligatoire_absente")
    assert "transaction_count_30d" in error["details"]["missing_columns"]

    # Colonne de variables entierement nulle : refus explicite, statut indisponible.
    case = _make_case()
    features = case["current"][0].copy()
    features["paid_amount_30d"] = np.nan
    case["current"] = (features, case["current"][1], case["current"][2])
    error = expect_cli_error("colonne_nulle", case, "colonne_entierement_nulle")
    assert error["details"]["measure_status"] == "indisponible"
    assert error["details"]["reason"] == "colonne_entierement_nulle"

    # Domaine contractuel : listening_days_30d doit rester dans [0, 30].
    case = _make_case()
    features = case["current"][0].copy()
    features.loc[0, "listening_days_30d"] = 45.0
    case["current"] = (features, case["current"][1], case["current"][2])
    error = expect_cli_error("domaine", case, "valeur_hors_domaine")
    assert error["details"]["column"] == "listening_days_30d"

    # Doublons de cle dans les variables.
    case = _make_case()
    features = case["current"][0]
    case["current"] = (
        pd.concat([features, features.iloc[[0]]], ignore_index=True),
        case["current"][1], case["current"][2],
    )
    expect_cli_error("doublons_features", case, "doublons_cles")

    # Doublons de cle dans les labels.
    case = _make_case()
    labels_frame = pd.concat([case["current"][2], case["current"][2].iloc[[0]]], ignore_index=True)
    case["current"] = (case["current"][0], case["current"][1], labels_frame)
    error = expect_cli_error("doublons_labels", case, "doublons_cles")
    assert error["details"]["role"] == "labels"

    # Probabilite hors intervalle [0, 1].
    case = _make_case()
    scores = case["current"][1].copy()
    scores.loc[0, "probability"] = 1.25
    case["current"] = (case["current"][0], scores, case["current"][2])
    error = expect_cli_error("probabilite_hors_domaine", case, "probabilite_hors_domaine")
    assert error["details"]["count"] == 1

    # Source incompatible avec le type de score.
    case = _make_case()
    error = expect_cli_error(
        "source_score_incompatible", case, "source_incompatible",
        source="amex", score_kind=SCORE_KIND,
    )
    assert error["details"]["allowed_sources"] == ["kkbox", "telco"]

    # Version de variables incompatible avec la source declaree.
    case = _make_case()
    error = expect_cli_error(
        "source_donnees_incompatible", case, "versions_incompatibles",
        source="amex", score_kind="default_probability",
    )
    assert error["details"]["field"] == "feature_version"

    # Cle client incompatible avec la source declaree.
    case = _make_case()
    def _to_amex_keys(frame: pd.DataFrame) -> pd.DataFrame:
        copy = frame.copy()
        copy["customer_key"] = [
            f"amex:{str(key).split(':', 1)[1]}" for key in copy["customer_key"]
        ]
        return copy
    case["reference"] = tuple(_to_amex_keys(frame) for frame in case["reference"])
    case["current"] = tuple(_to_amex_keys(frame) for frame in case["current"])
    error = expect_cli_error("cle_client_invalide", case, "cle_client_invalide")
    assert error["details"]["source"] == SOURCE

    # Scores avec cles totalement disjointes du lot : jointure refusee.
    case = _make_case()
    scores = case["current"][1].copy()
    scores["customer_key"] = [f"kkbox:autre-{index:04d}" for index in range(1, N_ROWS + 1)]
    case["current"] = (case["current"][0], scores, case["current"][2])
    error = expect_cli_error("jointure_incompatible", case, "jointure_incompatible")
    assert "Aucune cle" in error["message"]

    # Colonne de score explicite absente.
    case = _make_case()
    error = expect_cli_error(
        "score_column_absente", case, "colonne_obligatoire_absente",
        extra=["--score-column", "colonne_inexistante"],
    )
    assert error["details"]["column"] == "colonne_inexistante"

    # Colonne de score explicite absente alors qu'aucun fichier de scores n'est fourni.
    case = _make_case()
    paths_inline = _write_case(tmp_path / "score_column_inline" / "inputs", case, include_labels=False)
    with pytest.raises(MonitoringInputError) as excinfo:
        run_monitoring(
            reference=paths_inline["reference_features"],
            current=paths_inline["current_features"],
            reference_scores=None,
            current_scores=None,
            reference_batch_id=REF_BATCH,
            current_batch_id=CUR_BATCH,
            source=SOURCE,
            score_kind=SCORE_KIND,
            score_column="colonne_inexistante",
            labels=None,
            as_of=None,
            output_dir=tmp_path / "score_column_inline" / "out",
        )
    assert excinfo.value.code == "colonne_obligatoire_absente"
    assert excinfo.value.details["column"] == "colonne_inexistante"

    # Fuite temporelle : label connu avant la prediction.
    case = _make_case()
    labels = case["current"][2].copy()
    labels["label_known_at"] = labels["prediction_at"] - pd.Timedelta(1, unit="D")
    case["current"] = (case["current"][0], case["current"][1], labels)
    error = expect_cli_error("fuite_label", case, "fuite_temporelle")
    assert "prediction_at" in error["details"]["relation"]

    # Horizon non respecte : label connu 25 jours apres expiration (attendu 30),
    # donc apres prediction_at + horizon mais avant expires_at + horizon.
    case = _make_case()
    labels = case["current"][2].copy()
    labels["label_known_at"] = labels["expires_at"] + pd.Timedelta(25, unit="D")
    case["current"] = (case["current"][0], case["current"][1], labels)
    error = expect_cli_error("horizon_label", case, "horizon_incompatible")
    assert error["details"]["relation"] == "expires_at + horizon <= label_known_at"

    # Furte temporelle sur les variables : available_at > prediction_at.
    case = _make_case()
    features = case["current"][0].copy()
    features["available_at"] = features["prediction_at"] + pd.Timedelta(1, unit="D")
    case["current"] = (features, case["current"][1], case["current"][2])
    error = expect_cli_error("fuite_features", case, "fuite_temporelle")
    assert error["details"]["relation"] == "available_at <= prediction_at"

    # Provenance des labels incompatible avec les lots.
    case = _make_case()
    labels = case["reference"][2].copy()
    labels["data_origin"] = "observed"
    case["reference"] = (case["reference"][0], case["reference"][1], labels)
    expect_cli_error("provenance_labels", case, "provenance_incompatible")

    # Fichier de variables contenant plusieurs lots sans selection explicite.
    case = _make_case()
    paths = _write_case(tmp_path / "melange" / "inputs", case, include_labels=False)
    combined = pd.concat(
        [case["reference"][0], case["current"][0]], ignore_index=True,
    )
    combined_path = tmp_path / "melange" / "inputs" / "combined_features.parquet"
    combined.to_parquet(combined_path, index=False)
    out = tmp_path / "melange" / "out"
    with pytest.raises(MonitoringInputError) as excinfo:
        run_monitoring(
            reference=paths["reference_features"],
            current=combined_path,
            reference_scores=paths["reference_scores"],
            current_scores=paths["current_scores"],
            reference_batch_id=REF_BATCH,
            current_batch_id=None,
            source=SOURCE,
            score_kind=SCORE_KIND,
            labels=None,
            as_of=None,
            output_dir=out,
        )
    assert excinfo.value.code == "melange_lots"
    assert not (out / SUMMARY_FILENAME).exists()

    # Sortie interdite dans le depot Git.
    forbidden = REPO_ROOT / "_t26_sortie_interdite_test"
    with pytest.raises(MonitoringInputError) as excinfo:
        validate_output_dir(forbidden)
    assert excinfo.value.code == "sortie_dans_depot"
    with pytest.raises(MonitoringInputError) as excinfo:
        run_monitoring(
            reference=tmp_path / "inconnu_ref.parquet",
            current=tmp_path / "inconnu_cur.parquet",
            source=SOURCE,
            score_kind=SCORE_KIND,
            output_dir=forbidden,
        )
    assert excinfo.value.code == "sortie_dans_depot"
    assert not forbidden.exists()


def test_07b_colonne_score_toute_nulle_et_score_absent(tmp_path):
    # Colonne de score entierement nulle : execution reussie avec alerte, statut indisponible.
    case = _make_case()
    scores = case["current"][1].copy()
    scores["probability"] = np.nan
    case["current"] = (case["current"][0], scores, case["current"][2])
    paths = _write_case(tmp_path / "score_nul" / "inputs", case)
    summary, out = _run_case(tmp_path / "score_nul", paths)

    assert summary["status"] == "alerte"
    by_rule = _alerts_by_rule(summary)
    assert "colonne_entierement_nulle" in by_rule
    alert = by_rule["colonne_entierement_nulle"]
    _check_alert_contract(alert)
    assert alert["severity"] == "haute"
    assert alert["target_role"] == "score"
    assert alert["target_name"] == SCORE_KIND
    assert alert["method"] == "taux_colonne_nulle"
    assert alert["measured_value"] == 1.0
    assert alert["threshold"] == 1.0
    assert alert["comparison"] == "=="
    assert alert["details"]["measure_status"] == "indisponible"
    assert "derive_score" not in by_rule

    score_drift = summary["drift"]["columns"][SCORE_KIND]
    assert score_drift["status"] == "indisponible"
    assert score_drift["reason"] == "colonne_entierement_nulle"
    assert score_drift["measured_value"] is None
    assert score_drift["drifted"] is None
    quality_score = summary["quality"]["current"]["columns"][SCORE_KIND]
    assert quality_score["status"] == "indisponible"
    assert quality_score["reason"] == "colonne_entierement_nulle"
    score_distribution = summary["distributions"]["current"][SCORE_KIND]
    assert score_distribution["status"] == "indisponible"
    assert score_distribution["reason"] == "colonne_entierement_nulle"
    assert score_distribution["count"] == 0
    assert score_distribution["missing_count"] == N_ROWS
    assert score_distribution["missing_rate"] == 1.0
    assert summary["batches"]["current"]["score_column"] == "probability"
    assert summary["batches"]["current"]["score_rows_matched"] == N_ROWS
    assert summary["batches"]["current"]["score_missing_reason"] == "colonne_entierement_nulle"
    assert summary["distributions"]["score_availability"]["status"] == "indisponible"
    assert summary["distributions"]["score_availability"]["reason"] == "courant:colonne_entierement_nulle"
    current_perf = summary["performance"]["current"]
    assert current_perf["status"] == "non_evaluable"
    assert current_perf["reason"] == "colonne_entierement_nulle"
    assert current_perf["metrics"] is None

    # Score totalement absent (aucun fichier de scores) : motif distinct score_absent.
    case = _make_case()
    paths = _write_case(tmp_path / "sans_score" / "inputs", case)
    out = tmp_path / "sans_score" / "out"
    summary_missing = run_monitoring(
        reference=paths["reference_features"],
        current=paths["current_features"],
        reference_scores=None,
        current_scores=None,
        reference_batch_id=REF_BATCH,
        current_batch_id=CUR_BATCH,
        source=SOURCE,
        score_kind=SCORE_KIND,
        labels=paths["labels"],
        as_of=DEFAULT_AS_OF,
        model_version=MODEL_VERSION,
        output_dir=out,
    )
    assert summary_missing["status"] == "alerte"
    missing_alerts = [a for a in summary_missing["alerts"] if a["rule_id"] == "score_absent"]
    assert len(missing_alerts) == 2
    assert {a["period"]["batch_role"] for a in missing_alerts} == {"reference", "current"}
    for alert in missing_alerts:
        assert alert["severity"] == "haute"
        assert alert["measured_value"] == 0.0
        assert alert["details"]["reason"] == "score_absent"
    score_drift = summary_missing["drift"]["columns"][SCORE_KIND]
    assert score_drift["status"] == "indisponible"
    assert score_drift["reason"] == "score_absent"
    assert score_drift["measured_value"] is None
    assert summary_missing["performance"]["current"]["status"] == "non_evaluable"
    assert summary_missing["performance"]["current"]["reason"] == "score_absent"
    assert summary_missing["performance"]["current"]["metrics"] is None
    for side in ("reference", "current"):
        batch_block = summary_missing["batches"][side]
        assert batch_block["score_present"] is False
        assert batch_block["score_input_format"] is None
        assert batch_block["score_column"] == SCORE_KIND
        assert batch_block["score_rows_matched"] == 0
        assert batch_block["rows_without_score"] == N_ROWS
    # Les variables restent evaluees et le rapport Evidently est produit.
    assert summary_missing["drift"]["columns"]["transaction_count_30d"]["status"] == "calcule"
    assert summary_missing["drift"]["columns"]["transaction_count_30d"]["measured_value"] == 0.0
    assert (out / HTML_FILENAME).exists()


def test_08_rejeu_stable_hors_horodatages(tmp_path):
    case = _make_case(result="drift_all")
    paths = _write_case(tmp_path / "inputs", case)
    summary_a, out_a = _run_case(tmp_path, paths, out_name="run_a")
    summary_b, out_b = _run_case(tmp_path, paths, out_name="run_b")

    file_summary_a = json.loads((out_a / SUMMARY_FILENAME).read_text(encoding="utf-8"))
    file_summary_b = json.loads((out_b / SUMMARY_FILENAME).read_text(encoding="utf-8"))
    file_alerts_a = json.loads((out_a / ALERTS_FILENAME).read_text(encoding="utf-8"))
    file_alerts_b = json.loads((out_b / ALERTS_FILENAME).read_text(encoding="utf-8"))
    assert summary_a == summary_b
    assert file_summary_a == file_summary_b
    assert file_alerts_a == file_alerts_b
    assert [a["alert_id"] for a in file_alerts_a["alerts"]] == [
        a["alert_id"] for a in file_alerts_b["alerts"]
    ]
    assert [a["measured_value"] for a in file_alerts_a["alerts"]] == [
        a["measured_value"] for a in file_alerts_b["alerts"]
    ]
    assert file_alerts_a["rule_fingerprint"] == file_alerts_b["rule_fingerprint"]
    assert file_summary_a["rule_fingerprint"] == file_summary_b["rule_fingerprint"]

    # Aucun horodatage d'execution n'est injecte dans les resumes.
    forbidden_keys = {"generated_at", "run_at", "executed_at", "created_at", "timestamp"}

    def collect_keys(value):
        if isinstance(value, dict):
            for key, item in value.items():
                yield key
                yield from collect_keys(item)
        elif isinstance(value, list):
            for item in value:
                yield from collect_keys(item)

    assert forbidden_keys.isdisjoint(set(collect_keys(file_summary_a)))
    assert forbidden_keys.isdisjoint(set(collect_keys(file_alerts_a)))
    # La degradation de performance observee fait partie des alertes rejouees
    # de facon identique (meme alert_id, meme valeur mesuree).
    degradation_a = [a for a in file_alerts_a["alerts"] if a["rule_id"] == "degradation_performance"]
    degradation_b = [a for a in file_alerts_b["alerts"] if a["rule_id"] == "degradation_performance"]
    assert degradation_a
    assert [a["alert_id"] for a in degradation_a] == [a["alert_id"] for a in degradation_b]
    assert [a["target_name"] for a in degradation_a] == [a["target_name"] for a in degradation_b]
    assert [a["measured_value"] for a in degradation_a] == [a["measured_value"] for a in degradation_b]
    assert summary_a["performance"]["degradation"] == summary_b["performance"]["degradation"]
    assert summary_a["registry"] == summary_b["registry"]
    assert (out_a / HTML_FILENAME).exists()
    assert (out_b / HTML_FILENAME).exists()


def test_integration_rapport_evidently_reel(tmp_path):
    case = _make_case(result="drift_all")
    paths = _write_case(tmp_path / "inputs", case)
    out = tmp_path / "out"
    base_paths = paths

    # Execution reelle de la CLI (meme chemin que l'utilisateur).
    argv = _cli_argv(base_paths, out)
    completed = subprocess.run(
        [sys.executable, "-m", "infra.monitoring.cli", *argv],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    assert completed.returncode == 1, completed.stderr
    payload = json.loads(completed.stdout.strip().splitlines()[-1])
    assert payload["status"] == "alerte"
    assert payload["exit_code"] == 1
    summary, alerts_payload, html = _read_outputs(out)

    # Rapport HTML Evidently reel, ouvrable et non vide.
    assert html.lstrip().startswith("<!DOCTYPE html>")
    assert "<html" in html
    assert "</html>" in html[-500:]
    assert "<script" in html
    assert len(html.encode("utf-8")) > 1_000_000
    assert "Value Drift" in html
    assert "Wasserstein" in html or "wasserstein" in html
    assert "Jensen-Shannon" in html or "jensenshannon" in html
    for name in (*FEATURE_COLUMNS, SCORE_KIND, "label"):
        assert name in html, f"colonne absente du rapport HTML : {name}"
    assert "Dataset Summary" in html
    assert summary["engine"]["name"] == "evidently"
    assert summary["engine"]["version"] == summary["drift"]["evidently_version"]
    assert summary["engine"]["metrics_computed"] == 6
    assert summary["engine"]["summary_preset"] is True
    assert "DataSummaryPreset" in summary["engine"]["scope_note"]
    assert summary["drift"]["rule_version"] == "monitoring_rules_v1"

    # La perturbation appliquee est retrouvee dans les mesures du resume JSON.
    columns = summary["drift"]["columns"]
    for name in (*FEATURE_COLUMNS, SCORE_KIND):
        assert columns[name]["status"] == "calcule"
        assert columns[name]["measured_value"] >= columns[name]["threshold"], name
        assert columns[name]["drifted"] is True, name
    assert summary["drift"]["global"]["share"] == 1.0
    assert summary["drift"]["global"]["drifted"] is True
    assert alerts_payload["schema_version"] == "monitoring_alerts_v1"
    assert alerts_payload["alerts"] == summary["alerts"]
    assert alerts_payload["counts"] == summary["alert_counts"]
    rules = {alert["rule_id"] for alert in alerts_payload["alerts"]}
    assert {"derive_variable", "derive_score", "derive_globale", "derive_classe_predite"} <= rules
    for alert in alerts_payload["alerts"]:
        _check_alert_contract(alert)
        assert alert["rule_fingerprint"] == summary["rule_fingerprint"]
    assert summary["alert_counts"]["haute"] >= 1

    # Aucun identifiant client dans le HTML, le resume ou les alertes.
    identifiers = (
        list(case["reference"][0]["customer_key"].astype(str))
        + list(case["current"][0]["customer_key"].astype(str))
    )
    summary_text = (out / SUMMARY_FILENAME).read_text(encoding="utf-8")
    alerts_text = (out / ALERTS_FILENAME).read_text(encoding="utf-8")
    for identifier in identifiers:
        assert identifier not in html
        assert identifier not in summary_text
        assert identifier not in alerts_text
    assert '"customer_key": "kkbox:' not in summary_text
    assert '"customer_key": "kkbox:' not in alerts_text
    assert "kkbox:t26-" not in html


def test_contrats_sources_et_model_metrics(tmp_path, monkeypatch):
    # 1) Les types de score T26 reprennent exactement MODEL_KINDS du backend.
    for module_name in ("duckdb", "app", "app.core", "app.core.config", "app.gold"):
        monkeypatch.setitem(sys.modules, module_name, types.ModuleType(module_name))
    sys.modules["app.core.config"].get_settings = lambda: None
    sys.modules["app.gold"].SOURCES = ("kkbox", "amex", "telco", "bank")
    sys.modules["app.gold"].CUSTOMER_TABLES = {}
    sys.modules["app.gold"].connect = lambda *args, **kwargs: None
    sys.modules["app.gold"].utc = lambda value: value
    spec = importlib.util.spec_from_file_location(
        "t26_model_metrics_reference",
        REPO_ROOT / "app" / "backend" / "app" / "model_metrics.py",
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)

    expected: dict[str, tuple[set[str], str, str | None]] = {}
    for _model, (sources, kinds) in module.MODEL_KINDS.items():
        for kind, _column, unit, horizon in kinds:
            expected[kind] = (set(sources), unit, horizon)
    assert sorted(SCORE_KINDS) == sorted(expected)
    for kind, (sources, unit, horizon) in expected.items():
        contract = SCORE_KINDS[kind]
        assert set(contract.sources) == sources, kind
        assert contract.unit == unit, kind
        if kind in {"revenue_clv", "margin_clv"}:
            assert all(contract.horizons[source] is None for source in sources)
        elif kind == "segment":
            assert contract.horizons["telco"] is None
            assert contract.horizons["bank"] == "30 jours"
        else:
            assert all(contract.horizons[source] == module.SOURCE_HORIZONS.get((kind, source), horizon)
                       for source in sources), kind
    assert module.TABLE == "app_read.model_metrics"
    for column in (
        "customer_key", "source", "batch_id", "kind", "as_of", "value",
        "label", "unit", "horizon", "version", "data_origin", "reason",
    ):
        assert column in module.SCHEMA

    # 2) Contrats de variables des autres sources verifies contre le depot.
    def literal_assignments(relative_path: str, names: set[str]) -> dict:
        tree = ast.parse((REPO_ROOT / relative_path).read_text(encoding="utf-8"))
        found: dict = {}
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in names:
                        found[target.id] = ast.literal_eval(node.value)
        return found

    amex = literal_assignments(
        "models/default/contract.py",
        {"CATEGORICAL_FEATURES", "FEATURES", "FEATURE_VERSION", "SOURCE"},
    )
    amex_contract = SOURCE_CONTRACTS["amex"]
    assert len(amex["FEATURES"]) == 188
    assert len(amex["CATEGORICAL_FEATURES"]) == 11
    assert amex_contract.feature_version == amex["FEATURE_VERSION"] == "amex_default_features_v1"
    assert amex_contract.categorical_features == tuple(amex["CATEGORICAL_FEATURES"])
    assert amex_contract.numerical_features == ("n_statements",) + tuple(
        name for name in amex["FEATURES"] if name not in amex["CATEGORICAL_FEATURES"]
    )

    # Le défaut AmEx v2 (T38) garde v1 : les variables attendues sont celles de la configuration figée.
    frozen = json.loads((REPO_ROOT / "models" / "default" / "configs" / "amex_default_v2.json").read_text(encoding="utf-8"))
    amex_v2 = source_contract("amex", "default_probability", "amex_default_features_v2")
    assert amex_v2.feature_version == frozen["feature_version"] == "amex_default_features_v2"
    assert sorted(amex_v2.features) == sorted(frozen["features"]) and len(set(amex_v2.features)) == len(amex_v2.features)
    assert source_contract("amex", "default_probability") is amex_contract
    assert source_contract("amex", "default_probability", "amex_default_features_v1") is amex_contract

    telco = literal_assignments(
        "models/survival/dataset.py",
        {"NUMERIC_FEATURES", "CATEGORICAL_FEATURES", "HORIZONS_MONTHS", "FEATURE_VERSION", "SOURCE"},
    )
    telco_contract = SOURCE_CONTRACTS["telco"]
    assert len(telco["NUMERIC_FEATURES"]) == 23
    assert len(telco["CATEGORICAL_FEATURES"]) == 4
    assert "Offer" not in telco_contract.features
    assert telco_contract.feature_version == telco["FEATURE_VERSION"] == "survival_features_v2"
    assert telco_contract.numerical_features == tuple(telco["NUMERIC_FEATURES"])
    assert telco_contract.categorical_features == tuple(telco["CATEGORICAL_FEATURES"])
    churn_contract = source_contract("telco", "churn_probability")
    assert churn_contract.feature_version == "telco_churn_features_v1"
    assert set(churn_contract.features) == set(telco_contract.features) | {"Tenure in Months"}
    assert resolve_score("churn_probability", "telco").horizon == "trimestre observé"
    for months in telco["HORIZONS_MONTHS"]:
        kind = f"survival_{months}m"
        assert resolve_score(kind, "telco").horizon == f"{months} mois"
    survival = literal_assignments(
        "models/survival/kkbox_train.py",
        {"NUMERIC_FEATURES", "CATEGORICAL_FEATURES", "HORIZONS_DAYS", "FEATURE_VERSION"},
    )
    for kind, days in zip(("survival_3m", "survival_6m", "survival_12m"), survival["HORIZONS_DAYS"]):
        contract = source_contract("kkbox", kind)
        assert contract.feature_version == survival["FEATURE_VERSION"]
        assert contract.numerical_features == tuple(survival["NUMERIC_FEATURES"])
        assert contract.categorical_features == tuple(survival["CATEGORICAL_FEATURES"])
        assert (resolve_score(kind, "kkbox").horizon, resolve_score(kind, "kkbox").horizon_days) == (f"{days} jours", days)

    kkbox_doc = (REPO_ROOT / "docs" / "contracts" / "kkbox-feast-v1.md").read_text(encoding="utf-8")
    kkbox_contract = SOURCE_CONTRACTS["kkbox"]
    assert kkbox_contract.numerical_features == FEATURE_COLUMNS
    assert kkbox_contract.categorical_features == ()
    for name in FEATURE_COLUMNS:
        assert f"| `{name}` |" in kkbox_doc
    assert kkbox_contract.feature_version == "kkbox_behavior_v1"

    # Le churn KKBox v2 (T37) garde v1 : la version du lot choisit les variables attendues.
    families = literal_assignments("pipelines/feast/feature_definitions.py", {"FEATURE_FAMILIES_V2"})["FEATURE_FAMILIES_V2"]
    for kind in ("churn_probability", "risk_value_segment"):
        assert source_contract("kkbox", kind) is kkbox_contract
        assert source_contract("kkbox", kind, "kkbox_behavior_v1") is kkbox_contract
        contract = source_contract("kkbox", kind, "kkbox_behavior_v2")
        assert contract.feature_version == "kkbox_behavior_v2"
        assert sorted(contract.features) == sorted(name for names in families.values() for name in names)
    assert source_contract("kkbox", "survival_3m", "kkbox_behavior_v2").feature_version == survival["FEATURE_VERSION"]

    bank_doc = (REPO_ROOT / "docs" / "contracts" / "segmentation-v1.md").read_text(encoding="utf-8")
    bank_contract = SOURCE_CONTRACTS["bank"]
    assert bank_contract.numerical_features == (
        "recency_days", "operations_30d", "active_days_30d", "categories_30d", "history_days",
    )
    assert bank_contract.feature_version == "bank_activity_v1"
    for name in bank_contract.numerical_features:
        assert f"`{name}`" in bank_doc
    for segment in BANK_SEGMENTS:
        assert f"`{segment}`" in bank_doc

    # 3) Toutes les sources et tous les types restent contractualises.
    assert set(SOURCE_CONTRACTS) == {"kkbox", "amex", "telco", "bank"}
    assert resolve_score("default_probability", "amex").horizon == "120 jours"
    assert resolve_score("churn_probability", "kkbox").horizon_days == 30
    with pytest.raises(MonitoringInputError) as excinfo:
        resolve_score("churn_probability", "amex")
    assert excinfo.value.code == "source_incompatible"


def test_churn_kkbox_v2_lot_et_bornes(tmp_path):
    """Un lot v2 exige les variables v2 ; une valeur absente est permise, une valeur hors bornes refusee."""
    contract = source_contract("kkbox", "churn_probability", "kkbox_behavior_v2")
    frame = pd.DataFrame({name: np.tile([1.0, np.nan], 20) for name in contract.numerical_features})
    for name in contract.categorical_features:
        frame[name] = 1.0
    frame.insert(0, "customer_key", [f"kkbox:{number}" for number in range(40)])
    frame.insert(1, "prediction_at", pd.Timestamp("2017-02-10", tz="UTC"))
    frame["batch_id"], frame["feature_version"] = "essai", "kkbox_behavior_v2"

    def load(content):
        path = tmp_path / "lot.parquet"
        content.to_parquet(path, index=False)
        return load_batch(role="current", path=path, batch_id="essai", source="kkbox", score_kind="churn_probability",
                          score_column=None, data_origin="observed", model_version="essai")

    batch = load(frame)
    assert batch.feature_version == "kkbox_behavior_v2"
    assert set(batch.feature_columns) == set(contract.features)
    for changed, code in ((frame.drop(columns="plan_days"), "colonne_obligatoire_absente"),
                          (frame.assign(listening_days_7d=8.0), "valeur_hors_domaine"),
                          (frame.assign(feature_version="kkbox_behavior_v1").drop(columns="paid_amount_30d"),
                           "colonne_obligatoire_absente")):
        with pytest.raises(MonitoringInputError) as excinfo:
            load(changed)
        assert excinfo.value.code == code


def test_defaut_amex_v2_lot_et_bornes(tmp_path):
    """Un lot AmEx v2 exige les variables v2 ; un client sans écart type reste accepté, un nombre de relevés impossible refusé."""
    contract = source_contract("amex", "default_probability", "amex_default_features_v2")
    values = {name: np.tile([1.0, np.nan], 20) for name in contract.numerical_features} | {"n_statements": np.full(40, 13.0)}
    frame = pd.DataFrame({
        "customer_key": [f"amex:{number}" for number in range(40)], "prediction_at": pd.Timestamp("2018-03-31", tz="UTC"),
        "batch_id": "essai", "feature_version": "amex_default_features_v2", **values,
        **{name: "1" for name in contract.categorical_features},
    })

    def load(content):
        path = tmp_path / "lot.parquet"
        content.to_parquet(path, index=False)
        return load_batch(role="current", path=path, batch_id="essai", source="amex", score_kind="default_probability",
                          score_column=None, data_origin="observed", model_version="essai")

    assert set(load(frame).feature_columns) == set(contract.features)
    for changed, code in ((frame.drop(columns="P_2_last"), "colonne_obligatoire_absente"),
                          (frame.assign(n_statements=14.0), "valeur_hors_domaine")):
        with pytest.raises(MonitoringInputError) as excinfo:
            load(changed)
        assert excinfo.value.code == code


def test_metriques_adaptees_binaire_regression_multiclasse():
    observed = np.array([0, 0, 1, 1, 1, 0], dtype=int)
    probabilities = np.array([0.1, 0.4, 0.8, 0.6, 0.3, 0.9], dtype=float)
    binary = _binary_metrics(observed, probabilities, 0.5)
    assert binary["n"] == 6
    assert binary["positives"] == 3
    assert binary["negatives"] == 3
    assert binary["confusion_matrix"] == {"tn": 2, "fp": 1, "fn": 1, "tp": 2}
    assert binary["accuracy"] == round(4 / 6, 6)
    assert binary["precision"] == round(2 / 3, 6)
    assert binary["recall"] == round(2 / 3, 6)
    assert binary["f1"] == round(2 / 3, 6)
    assert binary["brier_score"] == round(float(np.mean((probabilities - observed) ** 2)), 6)
    from sklearn.metrics import roc_auc_score

    assert binary["roc_auc"] == round(float(roc_auc_score(observed, probabilities)), 6)

    regression = _regression_metrics(
        np.array([1.0, 2.0, 3.0]), np.array([1.0, 2.0, 4.0])
    )
    assert regression["n"] == 3
    assert regression["mae"] == round(1 / 3, 6)
    assert regression["rmse"] == round(math.sqrt(1 / 3), 6)
    assert regression["r2"] == 0.5

    multiclass = _multiclass_metrics(
        ["a", "b", "a", "c"], ["a", "a", "b", "c"]
    )
    assert multiclass["n"] == 4
    assert multiclass["accuracy"] == 0.5
    assert multiclass["classes_observed"] == ["a", "b", "c"]
    assert multiclass["per_class"]["a"]["support"] == 2
    assert multiclass["macro_f1"] is not None


def test_alert_id_stable_et_conforme_t24():
    first = alert_id("derive_score", "kkbox", "monitoring_metrique", "lot:churn_probability")
    second = alert_id("derive_score", "kkbox", "monitoring_metrique", "lot:churn_probability")
    other = alert_id("derive_score", "kkbox", "monitoring_metrique", "autre:churn_probability")
    assert first == second
    assert first != other
    assert re.fullmatch(r"[0-9a-f]{64}", first)


def _collect_keys(value):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from _collect_keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from _collect_keys(item)


def test_09_degradation_performance_binaire_detectee(tmp_path):
    case = _make_case(result="drift_score")
    paths = _write_case(tmp_path / "inputs", case)
    summary, out = _run_case(tmp_path, paths)

    assert summary["status"] == "alerte"
    performance = summary["performance"]
    reference_metrics = performance["reference"]["metrics"]
    current_metrics = performance["current"]["metrics"]
    assert performance["reference"]["status"] == "calcule"
    assert performance["current"]["status"] == "calcule"

    block = performance["degradation"]
    assert block["rule_id"] == "degradation_performance"
    assert block["enabled"] is True
    assert block["evaluation"] == "binary"
    assert block["status"] == "detectee"
    assert block["reason"] is None
    assert block["min_matured_samples"] == 100
    assert block["comparison"] == ">="
    assert block["metric_direction"] == "higher_is_more_degraded"
    assert block["reference_evaluated_rows"] == N_ROWS
    assert block["current_evaluated_rows"] == N_ROWS
    assert set(block["checks"]) == {"roc_auc", "accuracy", "f1", "brier_score"}
    assert block["triggered_metrics"] == ["accuracy"]
    assert block["unavailable_metrics"] == []

    accuracy = block["checks"]["accuracy"]
    expected_drop = round(reference_metrics["accuracy"] - current_metrics["accuracy"], 6)
    assert expected_drop >= 0.15
    assert accuracy["metric"] == "accuracy"
    assert accuracy["direction"] == "higher_is_better"
    assert accuracy["form"] == "absolute"
    assert accuracy["reference"] == reference_metrics["accuracy"]
    assert accuracy["current"] == current_metrics["accuracy"]
    assert accuracy["delta_courant_moins_reference"] == round(
        current_metrics["accuracy"] - reference_metrics["accuracy"], 6
    )
    assert accuracy["measured_value"] == expected_drop
    assert accuracy["threshold"] == 0.15
    assert accuracy["comparison"] == ">="
    assert accuracy["metric_direction"] == "higher_is_more_degraded"
    assert accuracy["degraded"] is True
    assert accuracy["reference_evaluated_rows"] == N_ROWS
    assert accuracy["current_evaluated_rows"] == N_ROWS

    for name in ("roc_auc", "f1", "brier_score"):
        check = block["checks"][name]
        assert check["degraded"] is False, name
        assert check["measured_value"] < check["threshold"], name
        assert check["comparison"] == ">="
    brier = block["checks"]["brier_score"]
    assert brier["direction"] == "lower_is_better"
    assert brier["measured_value"] == round(
        current_metrics["brier_score"] - reference_metrics["brier_score"], 6
    )
    assert brier["metric_direction"] == "higher_is_more_degraded"
    comparison_delta = performance["comparison"]["metrics_delta_courant_moins_reference"]
    assert comparison_delta["accuracy"] == round(
        current_metrics["accuracy"] - reference_metrics["accuracy"], 6
    )

    degradation_alerts = [
        alert for alert in summary["alerts"] if alert["rule_id"] == "degradation_performance"
    ]
    assert len(degradation_alerts) == 1
    alert = degradation_alerts[0]
    _check_alert_contract(alert)
    assert alert["severity"] == "haute"
    assert alert["resource_type"] == "monitoring_performance"
    assert alert["resource_id"] == f"{CUR_BATCH}:accuracy"
    assert alert["alert_id"] == alert_id(
        "degradation_performance", SOURCE, "monitoring_performance", f"{CUR_BATCH}:accuracy"
    )
    assert alert["target_role"] == "performance"
    assert alert["target_name"] == "accuracy"
    assert alert["variable"] is None
    assert alert["score"] == SCORE_KIND
    assert alert["method"] == "comparaison_lots_matures"
    assert alert["measured_value"] == expected_drop
    assert alert["threshold"] == 0.15
    assert alert["comparison"] == ">="
    assert alert["period"]["batch_id"] == CUR_BATCH
    assert alert["period"]["batch_role"] == "current"
    assert alert["period"]["reference_batch_id"] == REF_BATCH
    assert alert["period"]["current_batch_id"] == CUR_BATCH
    assert alert["occurred_at"] == "2026-02-20T00:00:00Z"
    assert alert["report_ref"] == {
        "html": HTML_FILENAME,
        "summary": SUMMARY_FILENAME,
        "alerts": ALERTS_FILENAME,
        "section": "performance",
        "summary_path": "/performance/degradation/checks/accuracy",
        "target": "accuracy",
    }
    assert alert["is_simulated"] is True
    assert "labels separes et matures" in alert["message"]
    assert "ne resulte pas d'une derive statistique" in alert["message"]
    assert "validation humaine" in alert["action"]
    assert "Aucun reentrainement" in alert["action"]
    details = alert["details"]
    assert details["metric"] == "accuracy"
    assert details["metric_label"] == "accuracy"
    assert details["direction"] == "higher_is_better"
    assert details["form"] == "absolute"
    assert details["metric_direction"] == "higher_is_more_degraded"
    assert details["reference_value"] == reference_metrics["accuracy"]
    assert details["current_value"] == current_metrics["accuracy"]
    assert details["delta_courant_moins_reference"] == round(
        current_metrics["accuracy"] - reference_metrics["accuracy"], 6
    )
    assert details["measured_value"] == expected_drop
    assert details["threshold"] == 0.15
    assert details["reference_evaluated_rows"] == N_ROWS
    assert details["current_evaluated_rows"] == N_ROWS
    assert details["target_role"] == "performance"
    assert details["target_name"] == "accuracy"
    assert "degradation_performance" in _alerts_by_rule(summary)

    summary_text = (out / SUMMARY_FILENAME).read_text(encoding="utf-8")
    alerts_text = (out / ALERTS_FILENAME).read_text(encoding="utf-8")
    assert "kkbox:t26-" not in summary_text
    assert "kkbox:t26-" not in alerts_text


def _performance_stub(
    *,
    ref_metrics: dict | None,
    cur_metrics: dict | None,
    ref_rows: int = 160,
    cur_rows: int = 160,
    ref_status: str = "calcule",
    cur_status: str = "calcule",
    comparison_status: str = "calcule",
    comparison_reason: str | None = None,
):
    return {
        "reference": {
            "status": ref_status,
            "metrics": ref_metrics,
            "coverage": {"evaluated_rows": ref_rows},
        },
        "current": {
            "status": cur_status,
            "metrics": cur_metrics,
            "coverage": {"evaluated_rows": cur_rows},
        },
        "comparison": {
            "status": comparison_status,
            "reason": comparison_reason,
            "metrics_delta_courant_moins_reference": (
                {} if comparison_status == "calcule" else None
            ),
        },
    }


def test_10_degradation_regression_multiclasse_et_cas_non_evaluables():
    ref_batch = types.SimpleNamespace(batch_id=REF_BATCH)
    cur_batch = types.SimpleNamespace(batch_id=CUR_BATCH)
    rules = copy.deepcopy(RULES)

    # Regression : hausse relative RMSE/MAE (seuil 0.25), baisse absolue R2 (seuil 0.1).
    clv = resolve_score("revenue_clv", "telco")
    regression_perf = _performance_stub(
        ref_metrics={"mae": 10.0, "rmse": 20.0, "r2": 0.6},
        cur_metrics={"mae": 11.0, "rmse": 26.0, "r2": 0.45},
    )
    block, findings = evaluate_performance_degradation(
        regression_perf, reference=ref_batch, current=cur_batch, score=clv, rules=rules,
    )
    assert block["evaluation"] == "regression"
    assert block["status"] == "detectee"
    assert block["reason"] is None
    assert block["thresholds"] == {"rmse": 0.25, "mae": 0.25, "r2": 0.1}
    assert set(block["checks"]) == {"rmse", "mae", "r2"}
    assert block["checks"]["rmse"]["direction"] == "lower_is_better"
    assert block["checks"]["rmse"]["form"] == "relative"
    assert block["checks"]["rmse"]["measured_value"] == 0.3
    assert block["checks"]["rmse"]["degraded"] is True
    assert block["checks"]["mae"]["measured_value"] == 0.1
    assert block["checks"]["mae"]["degraded"] is False
    assert block["checks"]["r2"]["direction"] == "higher_is_better"
    assert block["checks"]["r2"]["form"] == "absolute"
    assert block["checks"]["r2"]["measured_value"] == 0.15
    assert block["checks"]["r2"]["degraded"] is True
    assert block["triggered_metrics"] == ["rmse", "r2"]
    assert block["unavailable_metrics"] == []
    assert [finding["column"] for finding in findings] == ["rmse", "r2"]
    for finding in findings:
        assert finding["rule_id"] == "degradation_performance"
        assert finding["role"] == "performance"
        assert finding["batch"] == "current"
        assert finding["severity"] == "haute"
        assert finding["comparison"] == ">="
        assert finding["method"] == "comparaison_lots_matures"
        assert finding["target_identifier"] == f"performance:{finding['column']}"
        assert finding["details"]["direction"] == block["checks"][finding["column"]]["direction"]
        assert finding["details"]["score_kind"] == "revenue_clv"
        assert "validation humaine" in finding["investigation_action"]
        assert "Aucun reentrainement" in finding["investigation_action"]
    assert "relative" in findings[0]["message"]
    assert "absolue" in findings[1]["message"]

    # Multiclasse : egalite exacte au seuil (>=) declenche l'alerte.
    segment = resolve_score("segment", "bank")
    multiclass_perf = _performance_stub(
        ref_metrics={"accuracy": 0.9, "macro_f1": 0.9},
        cur_metrics={"accuracy": 0.75, "macro_f1": 0.8},
    )
    block_mc, findings_mc = evaluate_performance_degradation(
        multiclass_perf, reference=ref_batch, current=cur_batch, score=segment, rules=rules,
    )
    assert block_mc["evaluation"] == "multiclass"
    assert block_mc["status"] == "detectee"
    assert block_mc["thresholds"] == {"accuracy": 0.15, "macro_f1": 0.15}
    assert block_mc["checks"]["accuracy"]["measured_value"] == 0.15
    assert block_mc["checks"]["accuracy"]["degraded"] is True
    assert block_mc["checks"]["macro_f1"]["measured_value"] == 0.1
    assert block_mc["checks"]["macro_f1"]["degraded"] is False
    assert block_mc["triggered_metrics"] == ["accuracy"]
    assert [finding["column"] for finding in findings_mc] == ["accuracy"]
    assert findings_mc[0]["details"]["score_kind"] == "segment"

    # Regle desactivee.
    disabled_rules = copy.deepcopy(rules)
    disabled_rules["performance"]["degradation"]["enabled"] = False
    block_disabled, findings_disabled = evaluate_performance_degradation(
        regression_perf, reference=ref_batch, current=cur_batch, score=clv, rules=disabled_rules,
    )
    assert block_disabled["status"] == "non_evaluable"
    assert block_disabled["reason"] == "regle_desactivee"
    assert block_disabled["checks"] == {}
    assert findings_disabled == []

    # Effectif mature sous le plancher de 100 : aucune alerte.
    insufficient = _performance_stub(
        ref_metrics={"accuracy": 0.9, "macro_f1": 0.9},
        cur_metrics={"accuracy": 0.1, "macro_f1": 0.1},
        cur_rows=99,
    )
    block_small, findings_small = evaluate_performance_degradation(
        insufficient, reference=ref_batch, current=cur_batch, score=segment, rules=rules,
    )
    assert block_small["status"] == "non_evaluable"
    assert block_small["reason"] == "effectif_mature_insuffisant"
    assert block_small["reference_evaluated_rows"] == 160
    assert block_small["current_evaluated_rows"] == 99
    assert block_small["checks"] == {}
    assert findings_small == []

    # Comparaison non evaluable : motif propage.
    no_labels = _performance_stub(
        ref_metrics=None,
        cur_metrics=None,
        ref_rows=0,
        cur_rows=0,
        ref_status="non_evaluable",
        cur_status="non_evaluable",
        comparison_status="non_evaluable",
        comparison_reason="aucun_label_apparie",
    )
    block_no, findings_no = evaluate_performance_degradation(
        no_labels, reference=ref_batch, current=cur_batch, score=clv, rules=rules,
    )
    assert block_no["status"] == "non_evaluable"
    assert block_no["reason"] == "aucun_label_apparie"
    assert findings_no == []

    # Metriques configurees absentes : listees sans etre inventees.
    binary = resolve_score("churn_probability", "kkbox")
    partial = _performance_stub(
        ref_metrics={"accuracy": 0.9},
        cur_metrics={"accuracy": 0.9},
    )
    block_partial, findings_partial = evaluate_performance_degradation(
        partial, reference=ref_batch, current=cur_batch, score=binary, rules=rules,
    )
    assert set(block_partial["checks"]) == {"accuracy"}
    assert block_partial["unavailable_metrics"] == ["roc_auc", "f1", "brier_score"]
    assert block_partial["status"] == "non_detectee"
    assert block_partial["triggered_metrics"] == []
    assert findings_partial == []

    no_metric = _performance_stub(
        ref_metrics={"precision": 0.9},
        cur_metrics={"precision": 0.1},
    )
    block_none, findings_none = evaluate_performance_degradation(
        no_metric, reference=ref_batch, current=cur_batch, score=binary, rules=rules,
    )
    assert block_none["status"] == "non_evaluable"
    assert block_none["reason"] == "aucune_metrique_comparable"
    assert block_none["checks"] == {}
    assert findings_none == []


_T25_DDL = """
CREATE TABLE experiments (
    experiment_id INTEGER PRIMARY KEY,
    name VARCHAR(256) NOT NULL,
    artifact_location VARCHAR(256),
    lifecycle_stage VARCHAR(32),
    creation_time BIGINT,
    last_update_time BIGINT
);
CREATE TABLE runs (
    run_uuid VARCHAR(32) PRIMARY KEY,
    name VARCHAR(250),
    source_type VARCHAR(20),
    source_name VARCHAR(500),
    entry_point_name VARCHAR(50),
    user_id VARCHAR(256),
    status VARCHAR(9),
    start_time BIGINT,
    end_time BIGINT,
    source_version VARCHAR(50),
    lifecycle_stage VARCHAR(20),
    artifact_uri VARCHAR(200),
    experiment_id INTEGER
);
CREATE TABLE params (
    key VARCHAR(250) NOT NULL,
    value VARCHAR(8000) NOT NULL,
    run_uuid VARCHAR(32) NOT NULL,
    PRIMARY KEY (key, run_uuid)
);
CREATE TABLE latest_metrics (
    key VARCHAR(250) NOT NULL,
    value FLOAT NOT NULL,
    timestamp BIGINT,
    step BIGINT NOT NULL,
    is_nan BOOLEAN NOT NULL,
    run_uuid VARCHAR(32) NOT NULL,
    PRIMARY KEY (key, run_uuid)
);
CREATE TABLE tags (
    key VARCHAR(250) NOT NULL,
    value VARCHAR(8000),
    run_uuid VARCHAR(32) NOT NULL,
    PRIMARY KEY (key, run_uuid)
);
CREATE TABLE registered_models (
    name VARCHAR(256) NOT NULL,
    creation_time BIGINT,
    last_updated_time BIGINT,
    description VARCHAR(5000),
    workspace VARCHAR(63) DEFAULT 'default' NOT NULL,
    PRIMARY KEY (workspace, name)
);
CREATE TABLE model_versions (
    name VARCHAR(256) NOT NULL,
    version INTEGER NOT NULL,
    creation_time BIGINT,
    last_updated_time BIGINT,
    description VARCHAR(5000),
    user_id VARCHAR(256),
    current_stage VARCHAR(20),
    source VARCHAR(500),
    run_id VARCHAR(32),
    status VARCHAR(20),
    status_message VARCHAR(500),
    run_link VARCHAR(500),
    storage_location VARCHAR(500),
    workspace VARCHAR(63) DEFAULT 'default' NOT NULL,
    PRIMARY KEY (workspace, name, version)
);
CREATE TABLE model_version_tags (
    key VARCHAR(250) NOT NULL,
    value TEXT,
    name VARCHAR(256) NOT NULL,
    version INTEGER NOT NULL,
    workspace VARCHAR(63) DEFAULT 'default' NOT NULL,
    PRIMARY KEY (workspace, key, name, version)
);
CREATE TABLE registered_model_aliases (
    alias VARCHAR(256) NOT NULL,
    version INTEGER NOT NULL,
    name VARCHAR(256) NOT NULL,
    workspace VARCHAR(63) DEFAULT 'default' NOT NULL,
    PRIMARY KEY (workspace, name, alias)
);
"""


def _create_t25_tracking_db(path: Path, runs: dict[str, dict[str, str]]) -> Path:
    """Base SQLite au schema T25/MLflow minimal, sans donnee client."""
    conn = sqlite3.connect(path)
    conn.executescript(_T25_DDL)
    conn.execute(
        "INSERT INTO experiments (experiment_id, name, artifact_location, lifecycle_stage, "
        "creation_time, last_update_time) VALUES (1, 't26-monitoring', 'file:///tmp/artifacts', "
        "'active', 1, 1)"
    )
    for run_id, params in runs.items():
        conn.execute(
            "INSERT INTO runs (run_uuid, name, status, lifecycle_stage, experiment_id) "
            "VALUES (?, ?, 'FINISHED', 'active', 1)",
            (run_id, f"run-{run_id[:8]}"),
        )
        for key, value in params.items():
            conn.execute(
                "INSERT INTO params (key, value, run_uuid) VALUES (?, ?, ?)",
                (key, value, run_id),
            )
    conn.commit()
    conn.close()
    return path


def _t26_registry_fixture(base: Path) -> dict:
    from models.lifecycle import ModelRegistry

    run_ok = "a" * 32
    run_ambig = "b" * 32
    run_decision = "c" * 32
    run_no_origin = "d" * 32
    run_bad_source = "e" * 32
    run_bad_feature = "f" * 32
    run_bad_origin = "1" * 32
    unused_run = "2" * 32
    base_params = {
        "source": SOURCE,
        "feature_version": FEATURE_VERSION,
        "label_version": "kkbox_churn_label_v1",
        "decision_version": DECISION_VERSION,
        "data_origin": DATA_ORIGIN,
    }
    runs = {
        run_ok: dict(base_params),
        run_ambig: dict(base_params),
        run_decision: {**base_params, "decision_version": "ancienne_decision_v1"},
        run_no_origin: {k: v for k, v in base_params.items() if k != "data_origin"},
        run_bad_source: {**base_params, "source": "amex"},
        run_bad_feature: {**base_params, "feature_version": "kkbox_behavior_v2"},
        run_bad_origin: {**base_params, "data_origin": "observed"},
    }
    db = _create_t25_tracking_db(base / "tracking.db", runs)
    registry = ModelRegistry(db_path=db)
    registered = registry.register_version("kkbox-churn", run_ok, actor="t26-test")
    assert registered["created"] is True
    promoted = registry.promote("kkbox-churn", 1, actor="t26-test")
    assert promoted["aliases"]["champion"] == 1
    for model_name, run_id in (
        ("kkbox-ambig-a", run_ambig),
        ("kkbox-ambig-b", run_ambig),
        ("kkbox-decision-old", run_decision),
        ("kkbox-no-origin", run_no_origin),
        ("kkbox-bad-source", run_bad_source),
        ("kkbox-bad-feature", run_bad_feature),
        ("kkbox-bad-origin", run_bad_origin),
    ):
        registry.register_version(model_name, run_id, actor="t26-test")
    return {
        "db": db,
        "run_ok": run_ok,
        "run_ambig": run_ambig,
        "run_decision": run_decision,
        "run_no_origin": run_no_origin,
        "run_bad_source": run_bad_source,
        "run_bad_feature": run_bad_feature,
        "run_bad_origin": run_bad_origin,
        "unused_run": unused_run,
    }


def _case_with_model_version(case: dict, model_version: str) -> dict:
    updated = {}
    for side in ("reference", "current"):
        features, scores, labels = case[side]
        features = features.copy()
        features["model_version"] = model_version
        scores = scores.copy()
        scores["model_version"] = model_version
        updated[side] = (features, scores, labels)
    return updated


def test_11_registre_t25_lecture_seule_et_contrats(tmp_path, capsys):
    fixture = _t26_registry_fixture(tmp_path)
    db: Path = fixture["db"]
    uri = f"sqlite:///{db.as_posix()}"
    before_hash = hashlib.sha256(db.read_bytes()).hexdigest()
    before_mtime = db.stat().st_mtime_ns

    case = _case_with_model_version(_make_case(), fixture["run_ok"])
    paths = _write_case(tmp_path / "success" / "inputs", case)
    out = tmp_path / "success" / "out"
    code, payload, stderr = _call_cli(
        capsys,
        _cli_argv(paths, out, extra=["--registry-uri", uri]),
    )
    assert code == 0
    assert stderr.strip() == ""
    assert payload["status"] == "sans_alerte"
    assert payload["registry_status"] == "verifie"
    assert payload["model_version"] == fixture["run_ok"]

    summary, _alerts_payload, html = _read_outputs(out)
    expected_block = {
        "enabled": True,
        "status": "verifie",
        "reason": None,
        "backend": "mlflow_sqlite",
        "tracking_file": "tracking.db",
        "resolution": "run_id_egal_model_version",
        "model": {
            "name": "kkbox-churn",
            "version": 1,
            "run_id": fixture["run_ok"],
            "artifact_source": f"runs:/{fixture['run_ok']}",
            "lifecycle_status": "READY",
            "aliases": {"champion": 1},
            "is_champion": True,
            "champion_version": 1,
            "data_source": SOURCE,
            "feature_version": FEATURE_VERSION,
            "label_version": "kkbox_churn_label_v1",
            "decision_version": DECISION_VERSION,
            "data_origin": DATA_ORIGIN,
        },
        "compatibility": {
            "compatible": True,
            "source_compatible": True,
            "feature_version_compatible": True,
            "data_origin_compatible": True,
            "decision_version_compatible": True,
            "blocking_reasons": [],
            "warnings": [],
        },
    }
    assert summary["registry"] == expected_block
    assert summary["status"] == "sans_alerte"
    assert "kkbox:t26-" not in html
    summary_file = json.loads((out / SUMMARY_FILENAME).read_text(encoding="utf-8"))
    alerts_file = json.loads((out / ALERTS_FILENAME).read_text(encoding="utf-8"))
    forbidden_keys = {
        "generated_at", "run_at", "executed_at", "created_at", "updated_at", "timestamp",
    }
    assert forbidden_keys.isdisjoint(set(_collect_keys(summary_file)))
    assert forbidden_keys.isdisjoint(set(_collect_keys(alerts_file)))
    # Lecture seule : ni le contenu ni la date de modification de la base ne changent.
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before_hash
    assert db.stat().st_mtime_ns == before_mtime

    # Verification directe : resolution explicite, statut non configure et erreurs.
    def call(*, uri_value=uri, model=None, model_version=None, **overrides):
        kwargs = {
            "registry_uri": uri_value,
            "registry_model": model,
            "model_version": fixture["run_ok"] if model_version is None else model_version,
            "source": SOURCE,
            "feature_version": FEATURE_VERSION,
            "data_origin": DATA_ORIGIN,
            "decision_version": DECISION_VERSION,
        }
        kwargs.update(overrides)
        return verify_registry_model(**kwargs)

    def expect_error(expected_code: str, **kwargs) -> MonitoringInputError:
        with pytest.raises(MonitoringInputError) as excinfo:
            call(**kwargs)
        assert excinfo.value.code == expected_code, excinfo.value.details
        return excinfo.value

    assert call(model="kkbox-churn") == expected_block
    assert call(uri_value=None) == disabled_registry()
    assert disabled_registry()["status"] == "non_configure"

    error = expect_error("registre_invalide", model="")
    assert error.details["reason"] == "nom_modele_vide"
    error = expect_error("registre_invalide", model="Nom Invalide !")
    assert error.details["reason"] == "nom_modele_invalide"
    error = expect_error("registre_invalide", uri_value="")
    assert error.details["reason"] == "uri_vide"
    error = expect_error("registre_invalide", uri_value="postgresql://localhost/tracking")
    assert error.details["reason"] == "mlflow_unavailable"
    error = expect_error("registre_indisponible", uri_value=str(tmp_path / "absent.db"))
    assert error.details["reason"] == "fichier_absent"
    garbage = tmp_path / "pas_une_base.db"
    garbage.write_text("ceci n'est pas une base SQLite", encoding="utf-8")
    error = expect_error("registre_indisponible", uri_value=garbage)
    assert error.details["reason"] == "mlflow_unavailable"

    error = expect_error("modele_absent_registre", model="modele-inconnu")
    assert error.details["model_name"] == "modele-inconnu"
    error = expect_error("modele_absent_registre", model_version=fixture["unused_run"])
    assert error.details["model_version"] == fixture["unused_run"]

    error = expect_error("registre_ambigu", model_version=fixture["run_ambig"])
    assert {
        item["model_name"] for item in error.details["candidates"]
    } == {"kkbox-ambig-a", "kkbox-ambig-b"}
    explicit = call(model="kkbox-ambig-a", model_version=fixture["run_ambig"])
    assert explicit["status"] == "verifie"
    assert explicit["model"]["name"] == "kkbox-ambig-a"

    bad_source = expect_error(
        "registre_incompatible",
        model="kkbox-bad-source",
        model_version=fixture["run_bad_source"],
    )
    assert bad_source.details["model_name"] == "kkbox-bad-source"
    assert bad_source.details["version"] == 1
    assert any("source incompatible" in reason for reason in bad_source.details["blocking_reasons"])
    bad_feature = expect_error(
        "registre_incompatible",
        model="kkbox-bad-feature",
        model_version=fixture["run_bad_feature"],
    )
    assert any(
        "feature_version incompatible" in reason for reason in bad_feature.details["blocking_reasons"]
    )
    bad_origin = expect_error(
        "registre_incompatible",
        model="kkbox-bad-origin",
        model_version=fixture["run_bad_origin"],
    )
    assert any(
        "data_origin incompatible" in reason for reason in bad_origin.details["blocking_reasons"]
    )

    decision = call(model="kkbox-decision-old", model_version=fixture["run_decision"])
    assert decision["status"] == "verifie"
    assert decision["model"]["decision_version"] == "ancienne_decision_v1"
    assert decision["compatibility"]["compatible"] is True
    assert decision["compatibility"]["decision_version_compatible"] is False
    assert decision["compatibility"]["data_origin_compatible"] is True
    assert decision["compatibility"]["warnings"] == [
        "decision_version divergente entre le registre et le lot "
        "(registre='ancienne_decision_v1', lot='t26_kkbox_decision_v1')"
    ]

    no_origin = call(model="kkbox-no-origin", model_version=fixture["run_no_origin"])
    assert no_origin["status"] == "verifie"
    assert no_origin["compatibility"]["compatible"] is True
    assert no_origin["compatibility"]["data_origin_compatible"] is None
    assert no_origin["compatibility"]["warnings"] == [
        "data_origin non declaree dans la version enregistree"
    ]

    # CLI : erreurs de registre -> code 2, aucune sortie ecrite.
    def expect_cli_registry_error(name: str, case_dict: dict, registry_args: list[str]) -> dict:
        base = tmp_path / name
        case_paths = _write_case(base / "inputs", case_dict)
        out_dir = base / "out"
        cli_code, cli_payload, _stderr = _call_cli(
            capsys, _cli_argv(case_paths, out_dir, extra=registry_args)
        )
        assert cli_code == 2
        assert cli_payload["schema_version"] == "monitoring_error_v1"
        assert cli_payload["status"] == "invalide"
        assert cli_payload["exit_code"] == 2
        assert not (out_dir / SUMMARY_FILENAME).exists()
        assert not (out_dir / ALERTS_FILENAME).exists()
        assert not (out_dir / HTML_FILENAME).exists()
        return cli_payload["error"]

    error_payload = expect_cli_registry_error(
        "cli_absent", _make_case(), ["--registry-uri", str(tmp_path / "absent.db")]
    )
    assert error_payload["code"] == "registre_indisponible"

    error_payload = expect_cli_registry_error(
        "cli_modele_absent",
        _make_case(),
        ["--registry-uri", uri, "--registry-model", "modele-inconnu"],
    )
    assert error_payload["code"] == "modele_absent_registre"

    error_payload = expect_cli_registry_error(
        "cli_incompatible",
        _case_with_model_version(_make_case(), fixture["run_bad_source"]),
        ["--registry-uri", uri, "--registry-model", "kkbox-bad-source"],
    )
    assert error_payload["code"] == "registre_incompatible"
    assert error_payload["details"]["blocking_reasons"]

    error_payload = expect_cli_registry_error(
        "cli_modele_vide",
        _make_case(),
        ["--registry-uri", uri, "--registry-model", "Nom Invalide !"],
    )
    assert error_payload["code"] == "registre_invalide"

    # Aucune ecriture dans le registre sur l'ensemble du test.
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before_hash
    assert db.stat().st_mtime_ns == before_mtime


def _make_bank_case() -> dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]]:
    rng = np.random.default_rng(SEED + 1501)
    n = N_ROWS
    predicted = np.array(["frequent", "occasional", "no_recent_activity"])[np.arange(n) % 3]
    feature_values = {
        "recency_days": rng.integers(0, 60, n).astype(float),
        "operations_30d": rng.integers(0, 120, n).astype(float),
        "active_days_30d": rng.integers(0, 30, n).astype(float),
        "categories_30d": rng.integers(1, 25, n).astype(float),
        "history_days": rng.integers(0, 1500, n).astype(float),
    }
    rotated = np.array([
        {"frequent": "occasional", "occasional": "no_recent_activity",
         "no_recent_activity": "frequent"}[value]
        for value in predicted
    ])
    cases: dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]] = {}
    for side, batch_id, prediction_at, prefix, observed in (
        ("reference", "bank-ref-2026-01", REF_PRED, "syn-ref", predicted),
        ("current", "bank-cur-2026-02", CUR_PRED, "syn-cur", rotated),
    ):
        keys = [f"bank:{prefix}-{index:04d}" for index in range(1, n + 1)]
        features = pd.DataFrame({
            "customer_key": keys,
            "prediction_at": [prediction_at] * n,
            "batch_id": [batch_id] * n,
            "feature_version": ["bank_activity_v1"] * n,
            "data_origin": ["synthetic"] * n,
        })
        for name, values in feature_values.items():
            features[name] = values
        scores = pd.DataFrame({
            "customer_key": keys,
            "source": ["bank"] * n,
            "batch_id": [batch_id] * n,
            "kind": ["segment"] * n,
            "as_of": [prediction_at] * n,
            "value": predicted,
            "label": predicted,
            "unit": ["cat\u00e9gorie"] * n,
            "horizon": ["30 jours"] * n,
            "version": ["t26-bank-segment-v1"] * n,
            "data_origin": ["synthetic"] * n,
            "reason": [None] * n,
        })
        labels = pd.DataFrame({
            "customer_key": keys,
            "prediction_at": [prediction_at] * n,
            "label_known_at": [prediction_at + pd.Timedelta(35, unit="D")] * n,
            "segment": observed,
            "label_version": ["bank_segment_label_v1"] * n,
            "data_origin": ["synthetic"] * n,
        })
        cases[side] = (features, scores, labels)
    return cases


def test_12_source_banque_segment_bout_en_bout(tmp_path, capsys):
    case = _make_bank_case()
    paths = _write_case(tmp_path / "inputs", case)
    out = tmp_path / "out"
    batch_ids = {
        "reference_batch_id": "bank-ref-2026-01",
        "current_batch_id": "bank-cur-2026-02",
    }
    code, payload, stderr = _call_cli(capsys, _cli_argv(
        paths, out, source="bank", score_kind="segment", extra=[], **batch_ids,
    ))
    assert code == 1
    assert stderr.strip() == ""
    assert payload["status"] == "alerte"
    assert payload["source"] == "bank"
    assert payload["score_kind"] == "segment"
    assert payload["registry_status"] == "non_configure"
    summary, alerts_payload, html = _read_outputs(out)

    # Contrat Banque : 5 variables numeriques + score categoriel segment.
    assert summary["source"] == "bank"
    assert summary["score_kind"] == "segment"
    assert summary["feature_version"] == "bank_activity_v1"
    assert summary["batches"]["current"]["score_input_format"] == "model_metrics"
    assert summary["batches"]["current"]["score_column"] == "value"
    assert summary["batches"]["reference"]["score_column"] == "value"
    assert summary["batches"]["current"]["score_rows_matched"] == N_ROWS
    assert summary["batches"]["current"]["rows_without_score"] == 0
    assert summary["batches"]["current"]["numeric_features"] == [
        "recency_days", "operations_30d", "active_days_30d", "categories_30d", "history_days",
    ]
    columns = summary["drift"]["columns"]
    assert {"recency_days", "operations_30d", "active_days_30d", "categories_30d", "history_days"} <= set(columns)
    assert "segment" in columns and "label" in columns
    assert columns["recency_days"]["type"] == "numerique"
    assert columns["segment"]["role"] == "score"
    assert columns["segment"]["type"] == "categoriel"
    assert columns["label"]["role"] == "classe_predite_ou_segment"
    for name, item in columns.items():
        assert item["status"] == "calcule", name
        assert item["measured_value"] == 0.0, name
        assert item["drifted"] is False, name
    assert summary["drift"]["global"]["drifted"] is False

    # Performance multiclasse sur labels separes matures : labels inversees -> 0.
    for side in ("reference", "current"):
        block = summary["performance"][side]
        assert block["status"] == "calcule"
        assert block["metrics"]["n"] == N_ROWS
    reference = summary["performance"]["reference"]["metrics"]
    current = summary["performance"]["current"]["metrics"]
    assert reference["accuracy"] == 1.0
    assert reference["macro_f1"] == 1.0
    assert current["accuracy"] == 0.0
    assert current["macro_f1"] == 0.0
    assert current["classes_observed"] == ["frequent", "no_recent_activity", "occasional"]
    delta = summary["performance"]["comparison"]["metrics_delta_courant_moins_reference"]
    assert delta["accuracy"] == -1.0
    assert delta["macro_f1"] == -1.0

    degradation = summary["performance"]["degradation"]
    assert degradation["evaluation"] == "multiclass"
    assert degradation["status"] == "detectee"
    assert degradation["thresholds"] == {"accuracy": 0.15, "macro_f1": 0.15}
    assert degradation["triggered_metrics"] == ["accuracy", "macro_f1"]
    assert degradation["checks"]["accuracy"]["measured_value"] == 1.0
    assert degradation["checks"]["macro_f1"]["measured_value"] == 1.0

    assert len(summary["alerts"]) == 2
    for alert in summary["alerts"]:
        _check_alert_contract(alert, source="bank")
        assert alert["rule_id"] == "degradation_performance"
        assert alert["severity"] == "haute"
        assert alert["target_role"] == "performance"
        assert alert["target_name"] in {"accuracy", "macro_f1"}
        assert alert["score"] == "segment"
        assert alert["is_simulated"] is True
        assert alert["report_ref"]["section"] == "performance"
        assert alert["report_ref"]["summary_path"] == (
            f"/performance/degradation/checks/{alert['target_name']}"
        )
    assert {a["target_name"] for a in summary["alerts"]} == {"accuracy", "macro_f1"}
    assert alerts_payload["alerts"] == summary["alerts"]

    assert html.lstrip().startswith("<!DOCTYPE html>")
    assert "Value Drift" in html
    assert "Dataset Summary" in html
    assert "bank:syn-" not in html
    summary_text = (out / SUMMARY_FILENAME).read_text(encoding="utf-8")
    alerts_text = (out / ALERTS_FILENAME).read_text(encoding="utf-8")
    assert "bank:syn-" not in summary_text
    assert "bank:syn-" not in alerts_text
    assert '"customer_key": "bank:' not in summary_text


def _make_telco_case() -> dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]]:
    rng = np.random.default_rng(SEED + 1201)
    n = N_ROWS
    feature_values: dict[str, object] = {}
    for name in TELCO_NUMERIC_FEATURES:
        feature_values[name] = np.round(rng.normal(50.0, 15.0, n), 6)
    category_options = {
        "Contract": ["Month-to-Month", "One Year", "Two Year"],
        "Gender": ["Female", "Male"],
        "Internet Type": ["Cable", "DSL", "Fiber Optic"],
        "Payment Method": ["Bank Withdrawal", "Credit Card", "Mailed Check"],
    }
    for name in TELCO_CATEGORICAL_FEATURES:
        options = category_options[name]
        feature_values[name] = np.array(options)[np.arange(n) % len(options)]
    is_churn = (np.arange(n) % 2).astype(int)
    jitter = rng.uniform(-0.02, 0.02, n)
    survival = np.clip(np.where(is_churn == 1, 0.2, 0.8) + jitter, 0.0, 1.0)
    risk_class = np.where(survival < 0.5, "1", "0")
    cases: dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]] = {}
    for side, batch_id, prediction_at, prefix, observed in (
        ("reference", "telco-ref-2026-01", REF_PRED, "syn-ref", is_churn),
        ("current", "telco-cur-2026-02", CUR_PRED, "syn-cur", 1 - is_churn),
    ):
        keys = [f"telco:{prefix}-{index:04d}" for index in range(1, n + 1)]
        features = pd.DataFrame({
            "customer_key": keys,
            "prediction_at": [prediction_at] * n,
            "batch_id": [batch_id] * n,
            "feature_version": ["survival_features_v2"] * n,
            "data_origin": ["synthetic"] * n,
        })
        for name, values in feature_values.items():
            features[name] = values
        scores = pd.DataFrame({
            "customer_key": keys,
            "prediction_at": [prediction_at] * n,
            "batch_id": [batch_id] * n,
            "model_version": ["t26-telco-survival-v1"] * n,
            "data_origin": ["synthetic"] * n,
            "survival_3m": survival,
            "risk_class": risk_class,
            "horizon": ["3 mois"] * n,
            "unit": ["ratio"] * n,
            "threshold": [0.5] * n,
            "decision_version": ["t26_telco_decision_v1"] * n,
        })
        labels = pd.DataFrame({
            "customer_key": keys,
            "prediction_at": [prediction_at] * n,
            "label_known_at": [prediction_at + pd.Timedelta(95, unit="D")] * n,
            "Churn": observed.astype(int),
            "label_version": ["telco_churn_label_v1"] * n,
            "data_origin": ["synthetic"] * n,
        })
        cases[side] = (features, scores, labels)
    return cases


def test_13_source_telco_survie_bout_en_bout(tmp_path):
    case = _make_telco_case()
    paths = _write_case(tmp_path / "inputs", case)
    summary, out = _run_case(
        tmp_path,
        paths,
        source="telco",
        score_kind="survival_3m",
        reference_batch_id="telco-ref-2026-01",
        current_batch_id="telco-cur-2026-02",
        as_of="2026-06-05T00:00:00Z",
    )

    assert summary["status"] == "alerte"
    assert summary["source"] == "telco"
    assert summary["score_kind"] == "survival_3m"
    assert summary["feature_version"] == "survival_features_v2"
    assert summary["batches"]["current"]["score_input_format"] == "tuples_scores"
    assert summary["batches"]["current"]["predicted_label_present"] is True
    assert len(summary["batches"]["current"]["numeric_features"]) == 23
    assert len(summary["batches"]["current"]["categorical_features"]) == 4
    assert summary["batches"]["current"]["score_column"] == "survival_3m"

    columns = summary["drift"]["columns"]
    assert len(columns) == 29
    assert columns["survival_3m"]["role"] == "score"
    assert columns["Contract"]["type"] == "categoriel"
    assert columns["Age"]["type"] == "numerique"
    assert columns["label"]["role"] == "classe_predite_ou_segment"
    for name, item in columns.items():
        assert item["status"] == "calcule", name
        assert item["measured_value"] == 0.0, name
        assert item["drifted"] is False, name
    assert summary["drift"]["global"]["evaluated_count"] == 28
    assert summary["drift"]["global"]["drifted_count"] == 0
    assert summary["drift"]["global"]["drifted"] is False

    # Le score publie est une probabilite de survie : orientation inversee.
    reference = summary["performance"]["reference"]
    current = summary["performance"]["current"]
    assert reference["status"] == "calcule"
    assert current["status"] == "calcule"
    assert reference["metrics"]["score_orientation"] == "probabilite_survie_inversee"
    assert current["metrics"]["score_orientation"] == "probabilite_survie_inversee"
    assert reference["metrics"]["n"] == N_ROWS
    assert reference["metrics"]["accuracy"] == 1.0
    assert reference["metrics"]["roc_auc"] == 1.0
    assert current["metrics"]["accuracy"] == 0.0
    assert current["metrics"]["roc_auc"] == 0.0
    assert current["metrics"]["n"] == N_ROWS

    degradation = summary["performance"]["degradation"]
    assert degradation["evaluation"] == "binary"
    assert degradation["status"] == "detectee"
    assert degradation["triggered_metrics"] == ["roc_auc", "accuracy", "f1", "brier_score"]
    assert all(check["degraded"] is True for check in degradation["checks"].values())

    assert len(summary["alerts"]) == 4
    assert summary["alert_counts"]["haute"] == 4
    for alert in summary["alerts"]:
        _check_alert_contract(alert, source="telco")
        assert alert["rule_id"] == "degradation_performance"
        assert alert["target_role"] == "performance"
        assert alert["score"] == "survival_3m"
        assert alert["report_ref"]["section"] == "performance"
        assert alert["report_ref"]["summary_path"] == (
            f"/performance/degradation/checks/{alert['target_name']}"
        )
        assert alert["is_simulated"] is True
    assert {alert["target_name"] for alert in summary["alerts"]} == {
        "roc_auc", "accuracy", "f1", "brier_score",
    }

    html = (out / HTML_FILENAME).read_text(encoding="utf-8")
    summary_text = (out / SUMMARY_FILENAME).read_text(encoding="utf-8")
    alerts_text = (out / ALERTS_FILENAME).read_text(encoding="utf-8")
    assert html.lstrip().startswith("<!DOCTYPE html>")
    assert "Value Drift" in html
    assert "telco:syn-" not in html
    assert "telco:syn-" not in summary_text
    assert "telco:syn-" not in alerts_text


def _make_amex_case(n: int = N_ROWS) -> dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]]:
    rng = np.random.default_rng(SEED + 1401)
    feature_values: dict[str, object] = {}
    for name in AMEX_NUMERIC_FEATURES:
        feature_values[name] = np.round(rng.normal(10.0, 3.0, n), 6)
    options = np.array(["A", "B", "C", "D"])
    for index, name in enumerate(AMEX_CATEGORICAL_FEATURES):
        feature_values[name] = options[(np.arange(n) + index) % len(options)]
    observed = (np.arange(n) % 2).astype(int)
    probability = np.clip(
        np.where(observed == 1, 0.8, 0.2) + rng.uniform(-0.05, 0.05, n), 0.001, 0.999
    )
    risk_class = np.where(probability >= 0.5, "1", "0")
    cases: dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]] = {}
    for side, batch_id, prediction_at, prefix in (
        ("reference", "amex-ref-2026-01", REF_PRED, "syn-ref"),
        ("current", "amex-cur-2026-02", CUR_PRED, "syn-cur"),
    ):
        keys = [f"amex:{prefix}-{index:04d}" for index in range(1, n + 1)]
        data: dict[str, object] = {
            "customer_key": keys,
            "prediction_at": [prediction_at] * n,
            "batch_id": [batch_id] * n,
            "feature_version": ["amex_default_features_v1"] * n,
            "data_origin": ["synthetic"] * n,
        }
        for name, values in feature_values.items():
            data[name] = values
        features = pd.DataFrame(data)
        scores = pd.DataFrame({
            "customer_key": keys,
            "prediction_at": [prediction_at] * n,
            "batch_id": [batch_id] * n,
            "feature_version": ["amex_default_features_v1"] * n,
            "model_version": ["t26-amex-default-v1"] * n,
            "data_origin": ["synthetic"] * n,
            "probability": probability,
            "risk_class": risk_class,
            "horizon": ["120 jours"] * n,
            "unit": ["ratio"] * n,
            "threshold": [0.5] * n,
            "decision_version": ["t26_amex_decision_v1"] * n,
        })
        labels = pd.DataFrame({
            "customer_key": keys,
            "prediction_at": [prediction_at] * n,
            "label_known_at": [prediction_at + pd.Timedelta(125, unit="D")] * n,
            "target": observed,
            "label_version": ["amex_default_label_v1"] * n,
            "data_origin": ["synthetic"] * n,
        })
        cases[side] = (features, scores, labels)
    return cases


def test_14_source_amex_defaut_bout_en_bout(tmp_path):
    case = _make_amex_case()
    paths = _write_case(tmp_path / "inputs", case)
    summary, out = _run_case(
        tmp_path,
        paths,
        source="amex",
        score_kind="default_probability",
        reference_batch_id="amex-ref-2026-01",
        current_batch_id="amex-cur-2026-02",
        as_of="2026-07-01T00:00:00Z",
    )

    assert summary["status"] == "sans_alerte"
    assert summary["alerts"] == []
    assert summary["source"] == "amex"
    assert summary["score_kind"] == "default_probability"
    assert summary["feature_version"] == "amex_default_features_v1"
    assert summary["batches"]["current"]["score_input_format"] == "tuples_scores"
    assert len(summary["batches"]["current"]["numeric_features"]) == 178
    assert len(summary["batches"]["current"]["categorical_features"]) == 11
    assert summary["engine"]["metrics_computed"] == 191
    columns = summary["drift"]["columns"]
    assert len(columns) == 191
    assert columns["n_statements"]["type"] == "numerique"
    assert columns["D_63"]["type"] == "categoriel"
    assert columns["default_probability"]["role"] == "score"
    assert columns["label"]["role"] == "classe_predite_ou_segment"
    for name, item in columns.items():
        assert item["status"] == "calcule", name
        assert item["measured_value"] == 0.0, name
        assert item["drifted"] is False, name
    assert summary["drift"]["global"]["evaluated_count"] == 190
    assert summary["drift"]["global"]["share"] == 0.0
    assert summary["drift"]["global"]["drifted"] is False

    for side in ("reference", "current"):
        block = summary["performance"][side]
        assert block["status"] == "calcule"
        assert block["metrics"]["n"] == N_ROWS
        assert block["metrics"]["accuracy"] == 1.0
        assert block["label_column"] == "target"
    degradation = summary["performance"]["degradation"]
    assert degradation["status"] == "non_detectee"
    assert degradation["triggered_metrics"] == []
    assert all(check["measured_value"] == 0.0 for check in degradation["checks"].values())

    html = (out / HTML_FILENAME).read_text(encoding="utf-8")
    summary_text = (out / SUMMARY_FILENAME).read_text(encoding="utf-8")
    alerts_text = (out / ALERTS_FILENAME).read_text(encoding="utf-8")
    assert html.lstrip().startswith("<!DOCTYPE html>")
    assert len(html.encode("utf-8")) > 5_000_000
    assert "Value Drift" in html
    assert "Dataset Summary" in html
    assert "n_statements" in html
    assert "amex:syn-" not in html
    assert "amex:syn-" not in summary_text
    assert "amex:syn-" not in alerts_text
    assert '"customer_key": "amex:' not in summary_text


def test_13b_churn_telco_lit_ses_propres_variables(tmp_path):
    """Churn Telco (T32) : variables de survie + anciennete, horizon « trimestre observé »."""
    case = {}
    for side, (features, scores, labels) in _make_telco_case().items():
        features = features.assign(feature_version="telco_churn_features_v1",
                                   **{"Tenure in Months": np.arange(len(features)) % 72 + 1})
        scores = scores.assign(probability=1 - scores["survival_3m"], horizon="trimestre observé",
                               model_version="t32-telco-churn").drop(columns="survival_3m")
        case[side] = (features, scores, labels)
    paths = _write_case(tmp_path / "inputs", case)
    summary, _ = _run_case(
        tmp_path, paths, source="telco", score_kind="churn_probability",
        reference_batch_id="telco-ref-2026-01", current_batch_id="telco-cur-2026-02", as_of="2026-06-05T00:00:00Z",
    )
    assert summary["population"]["horizon"] == "trimestre observé"
    assert "Tenure in Months" in summary["batches"]["current"]["numeric_features"]
    assert len(summary["batches"]["current"]["numeric_features"]) == 24


def _make_telco_clv_case() -> dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]]:
    rng = np.random.default_rng(SEED + 1601)
    n = N_ROWS
    feature_values: dict[str, object] = {}
    for name in TELCO_NUMERIC_FEATURES:
        feature_values[name] = np.round(rng.normal(50.0, 15.0, n), 6)
    category_options = {
        "Contract": ["Month-to-Month", "One Year", "Two Year"],
        "Gender": ["Female", "Male"],
        "Internet Type": ["Cable", "DSL", "Fiber Optic"],
        "Payment Method": ["Bank Withdrawal", "Credit Card", "Mailed Check"],
    }
    for name in TELCO_CATEGORICAL_FEATURES:
        options = category_options[name]
        feature_values[name] = np.array(options)[np.arange(n) % len(options)]
    observed = np.round(rng.uniform(100.0, 1100.0, n), 2)
    predicted_reference = np.round(observed + rng.normal(0.0, 12.0, n), 6)
    # Meme distribution de scores (permutation) : aucune derive, mais erreur massive.
    predicted_current = rng.permutation(predicted_reference)
    cases: dict[str, tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]] = {}
    for side, batch_id, prediction_at, prefix, predicted in (
        ("reference", "telco-clv-ref-2026-01", REF_PRED, "clv-ref", predicted_reference),
        ("current", "telco-clv-cur-2026-02", CUR_PRED, "clv-cur", predicted_current),
    ):
        keys = [f"telco:{prefix}-{index:04d}" for index in range(1, n + 1)]
        features = pd.DataFrame({
            "customer_key": keys,
            "prediction_at": [prediction_at] * n,
            "batch_id": [batch_id] * n,
            "feature_version": ["survival_features_v2"] * n,
            "data_origin": [DATA_ORIGIN] * n,
        })
        for name, values in feature_values.items():
            features[name] = values
        scores = pd.DataFrame({
            "customer_key": keys,
            "prediction_at": [prediction_at] * n,
            "batch_id": [batch_id] * n,
            "feature_version": ["survival_features_v2"] * n,
            "model_version": ["t26-telco-clv-v1"] * n,
            "data_origin": [DATA_ORIGIN] * n,
            "revenue_clv": predicted,
            "horizon": ["12 mois"] * n,
            "unit": ["source"] * n,
            "decision_version": ["t26_telco_clv_decision_v1"] * n,
        })
        labels = pd.DataFrame({
            "customer_key": keys,
            "prediction_at": [prediction_at] * n,
            "label_known_at": [prediction_at + pd.Timedelta(370, unit="D")] * n,
            "observed_outcome": observed,
            "label_version": ["telco_clv_label_v1"] * n,
            "data_origin": [DATA_ORIGIN] * n,
        })
        cases[side] = (features, scores, labels)
    return cases


def _independent_regression_metrics(
    labels: pd.DataFrame,
    scores: pd.DataFrame,
) -> dict[str, float]:
    merged = labels.merge(scores, on=["customer_key", "prediction_at"])
    observed = merged["observed_outcome"].astype(float).to_numpy()
    predicted = merged["revenue_clv"].astype(float).to_numpy()
    errors = observed - predicted
    mae = float(np.mean(np.abs(errors)))
    rmse = math.sqrt(float(np.mean(errors ** 2)))
    r2 = 1.0 - float(np.sum(errors ** 2)) / float(np.sum((observed - np.mean(observed)) ** 2))
    return {"mae": round(mae, 6), "rmse": round(rmse, 6), "r2": round(r2, 6)}


def test_15_source_telco_clv_regression_bout_en_bout(tmp_path):
    case = _make_telco_clv_case()
    paths = _write_case(tmp_path / "inputs", case)
    summary, out = _run_case(
        tmp_path,
        paths,
        source="telco",
        score_kind="revenue_clv",
        reference_batch_id="telco-clv-ref-2026-01",
        current_batch_id="telco-clv-cur-2026-02",
        as_of="2027-03-01T00:00:00Z",
    )

    assert summary["status"] == "alerte"
    assert summary["source"] == "telco"
    assert summary["score_kind"] == "revenue_clv"
    assert summary["feature_version"] == "survival_features_v2"
    assert summary["batches"]["current"]["score_input_format"] == "tuples_scores"
    assert summary["batches"]["current"]["score_column"] == "revenue_clv"
    assert len(summary["batches"]["current"]["numeric_features"]) == 23
    assert len(summary["batches"]["current"]["categorical_features"]) == 4
    assert summary["batches"]["current"]["predicted_label_present"] is False
    assert summary["population"]["horizon"] == "12 mois"
    assert summary["population"]["horizon_days"] == 365

    # Aucune derive : variables identiques, score de meme distribution (permutation).
    columns = summary["drift"]["columns"]
    assert len(columns) == 28
    assert set(TELCO_NUMERIC_FEATURES) | set(TELCO_CATEGORICAL_FEATURES) | {"revenue_clv"} == set(columns)
    assert columns["revenue_clv"]["role"] == "score"
    assert columns["revenue_clv"]["type"] == "numerique"
    assert columns["Contract"]["type"] == "categoriel"
    for name, item in columns.items():
        assert item["status"] == "calcule", name
        assert item["measured_value"] == 0.0, name
        assert item["drifted"] is False, name
    assert summary["drift"]["global"]["evaluated_count"] == 28
    assert summary["drift"]["global"]["share"] == 0.0
    assert summary["drift"]["global"]["drifted"] is False

    # Performance de regression : metriques verifiees independamment (numpy).
    reference = summary["performance"]["reference"]
    current = summary["performance"]["current"]
    for block in (reference, current):
        assert block["status"] == "calcule"
        assert block["evaluation"] == "regression"
        assert block["label_column"] == "observed_outcome"
        assert block["metrics"]["n"] == N_ROWS
        assert block["metrics"]["r2_reason"] is None
    expected_reference = _independent_regression_metrics(case["reference"][2], case["reference"][1])
    expected_current = _independent_regression_metrics(case["current"][2], case["current"][1])
    for metric, value in expected_reference.items():
        assert reference["metrics"][metric] == pytest.approx(value, abs=1e-6), metric
    for metric, value in expected_current.items():
        assert current["metrics"][metric] == pytest.approx(value, abs=1e-6), metric
    assert reference["metrics"]["r2"] > 0.99
    assert current["metrics"]["r2"] < 0.0

    # Degradation : RMSE et MAE relatifs >= 0.25, R2 absolu >= 0.10.
    degradation = summary["performance"]["degradation"]
    assert degradation["evaluation"] == "regression"
    assert degradation["status"] == "detectee"
    assert degradation["reason"] is None
    assert degradation["min_matured_samples"] == 100
    assert degradation["thresholds"] == {"rmse": 0.25, "mae": 0.25, "r2": 0.1}
    assert degradation["triggered_metrics"] == ["rmse", "mae", "r2"]
    assert degradation["unavailable_metrics"] == []
    assert degradation["reference_evaluated_rows"] == N_ROWS
    assert degradation["current_evaluated_rows"] == N_ROWS

    rmse_check = degradation["checks"]["rmse"]
    assert rmse_check["metric"] == "rmse"
    assert rmse_check["direction"] == "lower_is_better"
    assert rmse_check["form"] == "relative"
    assert rmse_check["reference"] == reference["metrics"]["rmse"]
    assert rmse_check["current"] == current["metrics"]["rmse"]
    assert rmse_check["delta_courant_moins_reference"] == round(
        current["metrics"]["rmse"] - reference["metrics"]["rmse"], 6
    )
    expected_rmse = round(
        (current["metrics"]["rmse"] - reference["metrics"]["rmse"]) / abs(reference["metrics"]["rmse"]), 6
    )
    assert rmse_check["measured_value"] == pytest.approx(expected_rmse, abs=1e-6)
    assert rmse_check["measured_value"] >= 0.25
    assert rmse_check["threshold"] == 0.25
    assert rmse_check["comparison"] == ">="
    assert rmse_check["metric_direction"] == "higher_is_more_degraded"
    assert rmse_check["degraded"] is True
    assert rmse_check["reference_evaluated_rows"] == N_ROWS
    assert rmse_check["current_evaluated_rows"] == N_ROWS

    mae_check = degradation["checks"]["mae"]
    assert mae_check["metric"] == "mae"
    assert mae_check["direction"] == "lower_is_better"
    assert mae_check["form"] == "relative"
    assert mae_check["reference"] == reference["metrics"]["mae"]
    assert mae_check["current"] == current["metrics"]["mae"]
    expected_mae = round(
        (current["metrics"]["mae"] - reference["metrics"]["mae"]) / abs(reference["metrics"]["mae"]), 6
    )
    assert mae_check["measured_value"] == pytest.approx(expected_mae, abs=1e-6)
    assert mae_check["measured_value"] >= 0.25
    assert mae_check["threshold"] == 0.25
    assert mae_check["degraded"] is True

    r2_check = degradation["checks"]["r2"]
    assert r2_check["metric"] == "r2"
    assert r2_check["direction"] == "higher_is_better"
    assert r2_check["form"] == "absolute"
    assert r2_check["reference"] == reference["metrics"]["r2"]
    assert r2_check["current"] == current["metrics"]["r2"]
    assert r2_check["delta_courant_moins_reference"] == round(
        current["metrics"]["r2"] - reference["metrics"]["r2"], 6
    )
    expected_r2 = round(reference["metrics"]["r2"] - current["metrics"]["r2"], 6)
    assert r2_check["measured_value"] == pytest.approx(expected_r2, abs=1e-6)
    assert r2_check["measured_value"] >= 0.1
    assert r2_check["threshold"] == 0.1
    assert r2_check["degraded"] is True

    # Trois alertes de degradation, aucune alerte de derive ou de qualite.
    assert len(summary["alerts"]) == 3
    assert summary["alert_counts"]["haute"] == 3
    for alert in summary["alerts"]:
        _check_alert_contract(alert, source="telco")
        assert alert["rule_id"] == "degradation_performance"
        assert alert["severity"] == "haute"
        assert alert["target_role"] == "performance"
        assert alert["target_name"] in {"rmse", "mae", "r2"}
        assert alert["variable"] is None
        assert alert["score"] == "revenue_clv"
        assert alert["method"] == "comparaison_lots_matures"
        assert alert["comparison"] == ">="
        assert alert["is_simulated"] is True
        assert alert["report_ref"]["section"] == "performance"
        assert alert["report_ref"]["summary_path"] == (
            f"/performance/degradation/checks/{alert['target_name']}"
        )
        check = degradation["checks"][alert["target_name"]]
        assert alert["measured_value"] == check["measured_value"]
        assert alert["threshold"] == check["threshold"]
        assert "relative" in alert["message"] or "absolue" in alert["message"]
    assert {alert["target_name"] for alert in summary["alerts"]} == {"rmse", "mae", "r2"}

    alerts_payload = json.loads((out / ALERTS_FILENAME).read_text(encoding="utf-8"))
    assert alerts_payload["alerts"] == summary["alerts"]
    html = (out / HTML_FILENAME).read_text(encoding="utf-8")
    summary_text = (out / SUMMARY_FILENAME).read_text(encoding="utf-8")
    alerts_text = (out / ALERTS_FILENAME).read_text(encoding="utf-8")
    assert html.lstrip().startswith("<!DOCTYPE html>")
    assert "Value Drift" in html
    assert "Dataset Summary" in html
    assert "revenue_clv" in html
    assert "telco:clv-" not in html
    assert "telco:clv-" not in summary_text
    assert "telco:clv-" not in alerts_text
    assert '"customer_key": "telco:' not in summary_text


def test_16_score_column_explicite_et_physique_modele_metrics(tmp_path):
    case = _make_case()
    paths = _write_case(tmp_path / "inputs", case)
    export = _export_model_metrics(case["reference"][1])
    export["score_alt"] = export["value"] * 0.5 + 0.25
    alt_path = tmp_path / "inputs" / "reference_export_alt.parquet"
    export.to_parquet(alt_path, index=False)

    # --score-column explicite existant : la colonne brute demandee est lue.
    batch = load_batch(
        role="reference",
        path=paths["reference_features"],
        batch_id=REF_BATCH,
        source=SOURCE,
        score_kind=SCORE_KIND,
        score_column="score_alt",
        scores_path=alt_path,
    )
    assert batch.score_input_format == "model_metrics"
    assert batch.score_column == "score_alt"
    assert batch.score_present is True
    assert batch.score_rows_matched == N_ROWS
    assert batch.rows_without_score == 0
    assert np.allclose(
        batch.frame["score_value"].to_numpy(dtype=float),
        (export["value"] * 0.5 + 0.25).to_numpy(dtype=float),
    )

    # Export sans ligne pour le lot courant : score absent, colonne logique en repli.
    missing_batch = load_batch(
        role="current",
        path=paths["current_features"],
        batch_id=CUR_BATCH,
        source=SOURCE,
        score_kind=SCORE_KIND,
        score_column=None,
        scores_path=alt_path,
        model_version=MODEL_VERSION,
    )
    assert missing_batch.score_input_format == "model_metrics"
    assert missing_batch.score_present is False
    assert missing_batch.score_missing_reason == "score_absent"
    assert missing_batch.score_column == SCORE_KIND
    assert missing_batch.score_rows_matched == 0
    assert missing_batch.rows_without_score == N_ROWS

    # --score-column explicite absent : refus avant le filtre de lot (tuples).
    with pytest.raises(MonitoringInputError) as excinfo:
        load_batch(
            role="current",
            path=paths["current_features"],
            batch_id=CUR_BATCH,
            source=SOURCE,
            score_kind=SCORE_KIND,
            score_column="colonne_inexistante",
            scores_path=paths["reference_scores"],
        )
    assert excinfo.value.code == "colonne_obligatoire_absente"
    assert excinfo.value.details["column"] == "colonne_inexistante"

    # --score-column explicite absent sans fichier de scores : refus avant le lot.
    with pytest.raises(MonitoringInputError) as excinfo:
        load_batch(
            role="current",
            path=paths["current_features"],
            batch_id="lot-inexistant",
            source=SOURCE,
            score_kind=SCORE_KIND,
            score_column="colonne_inexistante",
        )
    assert excinfo.value.code == "colonne_obligatoire_absente"
    assert excinfo.value.details["column"] == "colonne_inexistante"

    # Score categoriel model_metrics : repli sur label si value est entierement nulle.
    bank_case = _make_bank_case()
    bank_paths = _write_case(tmp_path / "bank_inputs", bank_case)
    null_values = bank_case["reference"][1].copy()
    null_values["value"] = None
    null_values_path = tmp_path / "bank_inputs" / "reference_values_null.parquet"
    null_values.to_parquet(null_values_path, index=False)
    bank_batch = load_batch(
        role="reference",
        path=bank_paths["reference_features"],
        batch_id="bank-ref-2026-01",
        source="bank",
        score_kind="segment",
        score_column=None,
        scores_path=null_values_path,
    )
    assert bank_batch.score_input_format == "model_metrics"
    assert bank_batch.score_column == "label"
    assert bank_batch.score_present is True
    assert bank_batch.score_rows_matched == N_ROWS
    assert bank_batch.rows_without_score == 0

    # Un --score-column explicite "value" est honore tel quel, meme toute-nul.
    explicit_null = load_batch(
        role="reference",
        path=bank_paths["reference_features"],
        batch_id="bank-ref-2026-01",
        source="bank",
        score_kind="segment",
        score_column="value",
        scores_path=null_values_path,
    )
    assert explicit_null.score_column == "value"
    assert explicit_null.score_present is False
    assert explicit_null.score_missing_reason == "colonne_entierement_nulle"
    assert explicit_null.score_rows_matched == N_ROWS
    assert explicit_null.rows_without_score == N_ROWS


def test_17_f1_distributions_nulles_et_seuil_exact(tmp_path):
    # Aucune prediction positive alors que des positifs sont observes : F1 = 0.0.
    no_positive_prediction = _binary_metrics(
        np.array([1, 1, 1, 0]), np.array([0.1, 0.2, 0.3, 0.4]), 0.5
    )
    assert no_positive_prediction["confusion_matrix"] == {"tn": 1, "fp": 0, "fn": 3, "tp": 0}
    assert no_positive_prediction["precision"] is None
    assert no_positive_prediction["recall"] == 0.0
    assert no_positive_prediction["f1"] == 0.0

    # Aucun positif observe : precision/recall indisponibles, F1 = 0.0.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        all_negative = _binary_metrics(
            np.array([0, 0, 0]), np.array([0.1, 0.2, 0.3]), 0.5
        )
    assert all_negative["precision"] is None
    assert all_negative["recall"] is None
    assert all_negative["f1"] == 0.0
    assert all_negative["roc_auc"] is None

    # Distribution d'une colonne lue mais entierement nulle : indisponible.
    case = _make_case()
    current_features = case["current"][0].copy()
    current_features["label"] = None
    current_scores = case["current"][1].drop(columns=["risk_class"])
    case["current"] = (current_features, current_scores, case["current"][2])
    paths = _write_case(tmp_path / "inputs", case)
    reference_batch = load_batch(
        role="reference",
        path=paths["reference_features"],
        batch_id=REF_BATCH,
        source=SOURCE,
        score_kind=SCORE_KIND,
        score_column=None,
        scores_path=paths["reference_scores"],
    )
    current_batch = load_batch(
        role="current",
        path=paths["current_features"],
        batch_id=CUR_BATCH,
        source=SOURCE,
        score_kind=SCORE_KIND,
        score_column=None,
        scores_path=paths["current_scores"],
    )
    assert reference_batch.predicted_label_present is True
    assert current_batch.predicted_label_present is False
    columns = monitored_columns(reference_batch, current_batch)
    assert any(column["name"] == "label" for column in columns)
    distribution = summarize_batch_distributions(current_batch, columns)["label"]
    assert distribution["status"] == "indisponible"
    assert distribution["reason"] == "colonne_entierement_nulle"
    assert distribution["total"] == N_ROWS
    assert distribution["count"] == 0
    assert distribution["missing_count"] == N_ROWS
    assert distribution["availability_rate"] == 0.0
    assert "top_categories" not in distribution
    findings = _quality_findings_for_batch(current_batch, columns, RULES)
    label_findings = [item for item in findings if item["column"] == "label"]
    assert len(label_findings) == 1
    assert label_findings[0]["rule_id"] == "colonne_entierement_nulle"
    assert label_findings[0]["role"] == "classe_predite_ou_segment"

    # Seuil de manquants compare sur le taux exact, pas sur la valeur arrondie.
    small_features = pd.DataFrame({
        "customer_key": ["kkbox:small-1", "kkbox:small-2", "kkbox:small-3"],
        "prediction_at": [REF_PRED] * 3,
        "batch_id": ["lot-small"] * 3,
        "feature_version": [FEATURE_VERSION] * 3,
        "data_origin": [DATA_ORIGIN] * 3,
        "transaction_count_30d": [1.0, np.nan, 2.0],
        "paid_amount_30d": [10.0, 20.0, 30.0],
        "listening_days_30d": [1.0, 2.0, 3.0],
        "listening_seconds_30d": [100.0, 200.0, 300.0],
    })
    small_path = tmp_path / "small_features.parquet"
    small_features.to_parquet(small_path, index=False)
    small_batch = load_batch(
        role="current",
        path=small_path,
        batch_id="lot-small",
        source=SOURCE,
        score_kind=SCORE_KIND,
        score_column=None,
        model_version=MODEL_VERSION,
    )
    custom_rules = copy.deepcopy(RULES)
    # 1/3 = 0.333333333... > 0.333333 alors que l'arrondi 6 decimales vaut 0.333333.
    custom_rules["quality"]["max_missing_rate"] = 0.333333
    columns_small = [{
        "name": "transaction_count_30d", "role": "variable",
        "kind": "numerique", "source": "transaction_count_30d",
    }]
    small_findings = _quality_findings_for_batch(small_batch, columns_small, custom_rules)
    missing_findings = [
        item for item in small_findings if item["rule_id"] == "taux_valeurs_manquantes_depasse"
    ]
    assert len(missing_findings) == 1
    assert missing_findings[0]["details"]["missing_count"] == 1
    assert missing_findings[0]["details"]["row_count"] == 3
    assert missing_findings[0]["threshold"] == 0.333333


def test_18_identifiants_complets_depot_tiers_et_regles_personnalisees(tmp_path):
    identifiers = [f"kkbox:client-{index:05d}" for index in range(120)]
    reference = types.SimpleNamespace(frame=pd.DataFrame({"customer_key": identifiers[:60]}))
    current = types.SimpleNamespace(frame=pd.DataFrame({"customer_key": identifiers[60:]}))
    all_identifiers = _sample_identifiers(reference, current)
    assert all_identifiers == identifiers
    assert len(all_identifiers) == 120

    # Un identifiant au-dela des 30 premiers caracteres est detecte.
    late_identifier = identifiers[110]
    with pytest.raises(MonitoringEngineError) as excinfo:
        _assert_no_identifiers(
            "prefixe " + ("x" * 600) + " " + late_identifier + " suffixe",
            all_identifiers,
            target="test",
        )
    assert excinfo.value.code == "fuite_identifiant_client"
    _assert_no_identifiers("prefixe kkbox:absent-99999 suffixe", all_identifiers, target="test")
    with pytest.raises(MonitoringEngineError):
        _assert_no_identifiers("valeur 1234567890 isolee", ["1234567890"], target="test")

    # Dossier de sortie sous un depot Git tiers englobant.
    third_party_repo = tmp_path / "tiers" / "repo"
    (third_party_repo / ".git").mkdir(parents=True)
    with pytest.raises(MonitoringInputError) as excinfo:
        validate_output_dir(third_party_repo / "sorties" / "sous_dossier")
    assert excinfo.value.code == "sortie_dans_depot"
    assert excinfo.value.details["repo_root"] == str(third_party_repo.resolve())
    safe_dir = tmp_path / "hors_depot" / "sortie"
    assert validate_output_dir(safe_dir) == safe_dir.resolve()

    # Regles personnalisees : empreinte, snapshot et alertes coherents.
    case = _make_case()
    paths = _write_case(tmp_path / "custom_inputs", case)
    custom_rules = copy.deepcopy(RULES)
    custom_rules["quality"]["min_rows"] = 500
    expected_fingerprint = rule_fingerprint(custom_rules)
    assert expected_fingerprint != RULES_FINGERPRINT
    summary, out = _run_case(tmp_path / "custom", paths, rules=custom_rules)
    assert summary["status"] == "alerte"
    assert summary["rule_fingerprint"] == expected_fingerprint
    assert summary["rules_snapshot"]["fingerprint"] == expected_fingerprint
    assert summary["rules_snapshot"]["quality"]["min_rows"] == 500
    alerts_payload = json.loads((out / ALERTS_FILENAME).read_text(encoding="utf-8"))
    assert alerts_payload["rule_fingerprint"] == expected_fingerprint
    effectif_alerts = [
        alert for alert in summary["alerts"] if alert["rule_id"] == "effectif_insuffisant"
    ]
    assert len(effectif_alerts) == 2
    for alert in effectif_alerts:
        _check_alert_contract(alert)
        assert alert["rule_fingerprint"] == expected_fingerprint
        assert alert["alert_id"] == alert_id(
            alert["rule_id"], alert["source"], alert["resource_type"], alert["resource_id"]
        )


# ---------------------------------------------------------------------------
# Regression T26 : maturite KKBox J+31 et publication protegee.
# ---------------------------------------------------------------------------


def _null_utc_series(index: pd.Index) -> pd.Series:
    return pd.Series([pd.NaT] * len(index), index=index, dtype="datetime64[ns, UTC]")


def _apply_labels_variant(
    case: dict,
    variant: str,
    *,
    known_offset_days: int | None = None,
) -> dict:
    for side, prediction in (("reference", REF_PRED), ("current", CUR_PRED)):
        features, scores, labels = case[side]
        labels = labels.copy()
        if known_offset_days is not None:
            known = prediction + pd.Timedelta(known_offset_days, unit="D")
            labels["label_known_at"] = pd.Series(
                [known] * len(labels), index=labels.index, dtype="datetime64[ns, UTC]"
            )
        if variant == "sans_colonne_expires_at":
            labels = labels.drop(columns=["expires_at"])
        elif variant == "expires_at_nulle":
            labels["expires_at"] = _null_utc_series(labels.index)
        elif variant != "avec_expires_at":
            raise ValueError(f"Variante inconnue : {variant}")
        case[side] = (features, scores, labels)
    return case


def _expect_case_error(
    tmp_path: Path,
    name: str,
    case: dict,
    expected_code: str,
    *,
    as_of: str | None = DEFAULT_AS_OF,
) -> MonitoringInputError:
    paths = _write_case(tmp_path / name / "inputs", case)
    with pytest.raises(MonitoringInputError) as excinfo:
        _run_case(tmp_path / name, paths, as_of=as_of)
    assert excinfo.value.code == expected_code
    out = tmp_path / name / "out"
    for filename in (HTML_FILENAME, SUMMARY_FILENAME, ALERTS_FILENAME):
        assert not (out / filename).exists()
    return excinfo.value


def test_19_kkbox_horizon_j30_refuse_avec_et_sans_expires_at(tmp_path):
    # (1) Label connu a J+30 (prediction_at + 30 jours, soit 1 jour avant J+31)
    # -> refus horizon_incompatible, avec expires_at fournie, sans colonne
    # expires_at ou avec expires_at nulle (deduite a prediction_at + 1 jour).
    for variant in ("avec_expires_at", "sans_colonne_expires_at", "expires_at_nulle"):
        case = _make_case()
        _apply_labels_variant(case, variant, known_offset_days=30)
        paths = _write_case(tmp_path / variant / "inputs", case)
        with pytest.raises(MonitoringInputError) as excinfo:
            _run_case(tmp_path / variant, paths)
        assert excinfo.value.code == "horizon_incompatible", variant
        assert excinfo.value.details["relation"] == "expires_at + horizon <= label_known_at"
        assert excinfo.value.details["horizon_days"] == 30
        assert excinfo.value.details["violations"] == 2 * N_ROWS
        for filename in (HTML_FILENAME, SUMMARY_FILENAME, ALERTS_FILENAME):
            assert not (tmp_path / variant / "out" / filename).exists()


def test_20_kkbox_horizon_j31_admissible_avec_et_sans_expires_at(tmp_path):
    # (2) Label connu exactement a J+31 (expires_at + 30 jours) : admissible
    # des que as_of atteint J+31, avec deduction documentee si expires_at
    # absente ou nulle.
    components = _components()
    aligned_labels = components["observed"][components["permutation"]]
    aligned_probabilities = components["probability"][components["permutation"]]
    as_of = "2026-03-23T00:00:00Z"  # J+31 du lot courant
    expected_metrics = _expected_binary_metrics(aligned_labels, aligned_probabilities, THRESHOLD)
    for variant in ("avec_expires_at", "sans_colonne_expires_at", "expires_at_nulle", "partielle"):
        case = _make_case()
        if variant == "partielle":
            for side in ("reference", "current"):
                features, scores, labels = case[side]
                labels = labels.copy()
                labels.loc[labels.index[:80], "expires_at"] = pd.NaT
                case[side] = (features, scores, labels)
            _apply_labels_variant(case, "avec_expires_at", known_offset_days=31)
        else:
            _apply_labels_variant(case, variant, known_offset_days=31)
        paths = _write_case(tmp_path / variant / "inputs", case)
        summary, out = _run_case(tmp_path / variant, paths, as_of=as_of)
        assert summary["performance"]["as_of"] == as_of
        for side in ("reference", "current"):
            block = summary["performance"][side]
            assert block["status"] == "calcule", (variant, side)
            assert block["reason"] is None
            assert block["metrics"]["n"] == N_ROWS
            assert block["coverage"]["labeled_rows_matched"] == N_ROWS
            assert block["coverage"]["matured_rows"] == N_ROWS
            assert block["coverage"]["horizon_non_atteint"] == 0
            assert block["coverage"]["evaluated_rows"] == N_ROWS
            for key, expected in expected_metrics.items():
                assert block["metrics"][key] == expected, (variant, side, key)
        expires_prov = summary["performance"]["provenance"]["expires_at"]
        expected_deduced = {
            "avec_expires_at": 0,
            "sans_colonne_expires_at": 2 * N_ROWS,
            "expires_at_nulle": 2 * N_ROWS,
            "partielle": 2 * 80,
        }[variant]
        assert expires_prov["deduites"] == expected_deduced, variant
        assert expires_prov["fournies"] == 2 * N_ROWS - expected_deduced, variant
        assert expires_prov["horizon_jours"] == 30
        assert "prediction_at + 1 jour" in expires_prov["regle"]
        assert summary["status"] == "sans_alerte"
        for filename in (HTML_FILENAME, SUMMARY_FILENAME, ALERTS_FILENAME):
            assert (out / filename).is_file()


def test_21_kkbox_as_of_avant_puis_a_la_date_de_disponibilite(tmp_path):
    # (3) --as-of juste avant puis exactement a la date de disponibilite
    # (J+31) : exclusion puis inclusion, y compris avec expires_at deduite.
    case = _make_case()
    _apply_labels_variant(case, "sans_colonne_expires_at", known_offset_days=31)
    paths = _write_case(tmp_path / "inputs", case)

    before, _ = _run_case(tmp_path / "avant", paths, as_of="2026-03-22T23:59:59Z")
    ref_before = before["performance"]["reference"]
    cur_before = before["performance"]["current"]
    assert ref_before["status"] == "calcule"
    assert cur_before["status"] == "non_evaluable"
    assert cur_before["status_label"] == "performance non évaluable"
    assert cur_before["reason"] == "horizon_non_atteint"
    assert cur_before["metrics"] is None
    assert cur_before["coverage"]["horizon_non_atteint"] == N_ROWS
    assert cur_before["coverage"]["matured_rows"] == 0
    assert cur_before["coverage"]["evaluated_rows"] == 0
    assert "degradation_performance" not in _alerts_by_rule(before)
    assert before["performance"]["provenance"]["expires_at"]["deduites"] == 2 * N_ROWS

    at, _ = _run_case(tmp_path / "exact", paths, as_of="2026-03-23T00:00:00Z")
    cur_at = at["performance"]["current"]
    assert cur_at["status"] == "calcule"
    assert cur_at["reason"] is None
    assert cur_at["metrics"]["n"] == N_ROWS
    assert cur_at["coverage"]["horizon_non_atteint"] == 0
    assert cur_at["coverage"]["matured_rows"] == N_ROWS
    assert cur_at["coverage"]["evaluated_rows"] == N_ROWS


def test_22_kkbox_label_connu_j35_respecte(tmp_path):
    # (4) Date de disponibilite reelle > J+31 (J+35) : exclusion a J+31 et
    # jusqu'a la veille de J+35, inclusion seulement a partir de J+35.
    for variant in ("avec_expires_at", "sans_colonne_expires_at"):
        case = _make_case()
        _apply_labels_variant(case, variant, known_offset_days=35)
        paths = _write_case(tmp_path / variant / "inputs", case)
        for as_of in ("2026-03-23T00:00:00Z", "2026-03-26T23:59:59Z"):
            summary, _ = _run_case(tmp_path / variant / f"avant-{as_of[:10]}", paths, as_of=as_of)
            current = summary["performance"]["current"]
            assert current["status"] == "non_evaluable", (variant, as_of)
            assert current["reason"] == "horizon_non_atteint"
            assert current["metrics"] is None
            assert current["coverage"]["horizon_non_atteint"] == N_ROWS
            assert current["coverage"]["matured_rows"] == 0
        summary_late, _ = _run_case(
            tmp_path / variant / "j35", paths, as_of="2026-03-27T00:00:00Z"
        )
        current_late = summary_late["performance"]["current"]
        assert current_late["status"] == "calcule"
        assert current_late["metrics"]["n"] == N_ROWS
        assert current_late["coverage"]["matured_rows"] == N_ROWS
        assert current_late["coverage"]["horizon_non_atteint"] == 0
        assert summary_late["performance"]["reference"]["status"] == "calcule"


def test_23_kkbox_expires_at_partiellement_nulle_et_incoherente(tmp_path):
    # (5) expires_at partiellement nulle : deduction ligne a ligne correcte ;
    # toute contradiction (prediction_at, scores/variables) est refusee.
    # A) Moitie des labels sans expires_at : deduction comptee, evaluation OK.
    case = _make_case()
    for side in ("reference", "current"):
        features, scores, labels = case[side]
        labels = labels.copy()
        labels.loc[labels.index[:80], "expires_at"] = pd.NaT
        labels.loc[labels.index[80:], "expires_at"] = (
            (REF_PRED if side == "reference" else CUR_PRED) + pd.Timedelta(1, unit="D")
        )
        case[side] = (features, scores, labels)
    paths = _write_case(tmp_path / "partielle" / "inputs", case)
    summary, _ = _run_case(tmp_path / "partielle", paths)
    prov = summary["performance"]["provenance"]["expires_at"]
    assert prov["deduites"] == 2 * 80
    assert prov["fournies"] == 2 * 80
    for side in ("reference", "current"):
        assert summary["performance"][side]["status"] == "calcule"
        assert summary["performance"][side]["metrics"]["n"] == N_ROWS

    # B) Label avec expires_at fournie incoherente avec prediction_at (+2 j) :
    # ancien code accepte si label_known_at est assez tardif -> refus explicite.
    case = _make_case()
    for side, prediction in (("reference", REF_PRED), ("current", CUR_PRED)):
        features, scores, labels = case[side]
        labels = labels.copy()
        labels["expires_at"] = prediction + pd.Timedelta(2, unit="D")
        labels["label_known_at"] = prediction + pd.Timedelta(32, unit="D")
        case[side] = (features, scores, labels)
    error = _expect_case_error(tmp_path, "label_incoherent", case, "expires_at_incoherente")
    assert error.details["relation"] == "expires_at == prediction_at + 1 jour"
    assert error.details["role"] == "labels"
    assert error.details["violations"] == 2 * N_ROWS

    # B') Un seul label avec expires_at incoherente (+10 j) : refus.
    case = _make_case()
    features, scores, labels = case["current"]
    labels = labels.copy()
    labels.loc[labels.index[0], "expires_at"] = CUR_PRED + pd.Timedelta(10, unit="D")
    labels.loc[labels.index[0], "label_known_at"] = CUR_PRED + pd.Timedelta(40, unit="D")
    case["current"] = (features, scores, labels)
    error = _expect_case_error(tmp_path, "label_incoherent_un", case, "expires_at_incoherente")
    assert error.details["violations"] == 1

    # C) Label coherent (+1 j) mais score portant une autre expiration (+10 j)
    # pour la meme observation : contradiction detectee.
    case = _make_case()
    features, scores, labels = case["current"]
    scores = scores.copy()
    scores.loc[scores.index[0], "expires_at"] = CUR_PRED + pd.Timedelta(10, unit="D")
    case["current"] = (features, scores, labels)
    error = _expect_case_error(tmp_path, "score_incoherent", case, "expires_at_incoherente")
    assert error.details["relation"] == "expires_at labels == expires_at scores/variables"
    assert error.details["role"] == "current"
    assert error.details["violations"] == 1

    # D) Labels sans expires_at (deduite +1 j) mais score +10 j : contradiction.
    case = _make_case()
    features, scores, labels = case["current"]
    labels = labels.drop(columns=["expires_at"])
    scores = scores.copy()
    scores.loc[scores.index[0], "expires_at"] = CUR_PRED + pd.Timedelta(10, unit="D")
    case["current"] = (features, scores, labels)
    error = _expect_case_error(tmp_path, "deduite_vs_score", case, "expires_at_incoherente")
    assert error.details["relation"] == "expires_at labels == expires_at scores/variables"

    # E) Variables et scores portant des expirations contradictoires pour la
    # meme observation : refus des le chargement du lot.
    case = _make_case()
    features, scores, labels = case["current"]
    features = features.copy()
    scores = scores.copy()
    features["expires_at"] = [CUR_PRED + pd.Timedelta(1, unit="D")] * N_ROWS
    features.loc[features.index[0], "expires_at"] = CUR_PRED + pd.Timedelta(2, unit="D")
    scores["expires_at"] = [CUR_PRED + pd.Timedelta(1, unit="D")] * N_ROWS
    case["current"] = (features, scores, labels)
    error = _expect_case_error(tmp_path, "variables_vs_scores", case, "expires_at_incoherente")
    assert error.details["relation"] == "expires_at variables == expires_at scores"
    assert error.details["violations"] == 1


def test_24_kkbox_classe_predite_sans_verite_terrain_non_evaluable(tmp_path):
    # (6) La classe predite (colonne label / risk_class) n'est jamais une
    # verite terrain : sans fichier --labels separe, performance non evaluable.
    case = _make_case(result="drift_all")
    paths = _write_case(tmp_path / "inputs", case, include_labels=False)
    ref_features, ref_scores, _ = case["reference"]
    cur_features, cur_scores, _ = case["current"]
    for side, scores in (("reference", ref_scores), ("current", cur_scores)):
        features = case[side][0].copy()
        features["label"] = scores["risk_class"].astype(str).values
        case[side] = (features, scores, case[side][2])
    ref_export = _export_model_metrics(ref_scores)
    cur_export = _export_model_metrics(cur_scores)
    ref_export_path = tmp_path / "inputs" / "reference_model_metrics.parquet"
    cur_export_path = tmp_path / "inputs" / "current_model_metrics.parquet"
    ref_export.to_parquet(ref_export_path, index=False)
    cur_export.to_parquet(cur_export_path, index=False)

    out = tmp_path / "out"
    summary = run_monitoring(
        reference=paths["reference_features"],
        current=paths["current_features"],
        reference_scores=ref_export_path,
        current_scores=cur_export_path,
        reference_batch_id=REF_BATCH,
        current_batch_id=CUR_BATCH,
        source=SOURCE,
        score_kind=SCORE_KIND,
        labels=None,
        as_of=None,
        output_dir=out,
    )
    assert summary["batches"]["current"]["predicted_label_present"] is True
    assert summary["batches"]["reference"]["predicted_label_present"] is True
    assert "label" in summary["drift"]["columns"]
    assert summary["drift"]["columns"]["label"]["role"] == "classe_predite_ou_segment"
    for side in ("reference", "current"):
        block = summary["performance"][side]
        assert block["status"] == "non_evaluable"
        assert block["status_label"] == "performance non évaluable"
        assert block["reason"] == "verite_terrain_absente"
        assert block["metrics"] is None
        assert block["label_column"] is None
        assert block["coverage"]["matured_rows"] == 0
    assert summary["performance"]["comparison"]["status"] == "non_evaluable"
    assert summary["performance"]["comparison"]["reason"] == "verite_terrain_absente"
    degradation = summary["performance"]["degradation"]
    assert degradation["status"] == "non_evaluable"
    assert degradation["reason"] == "verite_terrain_absente"
    assert degradation["triggered_metrics"] == []
    assert "degradation_performance" not in _alerts_by_rule(summary)
    assert summary["alerts"]
    for alert in summary["alerts"]:
        assert alert["rule_id"] != "degradation_performance"


def test_25_kkbox_cli_bout_en_bout_maturite_effectifs_et_valeurs(tmp_path, capsys):
    # (7) Verification bout en bout par la CLI sur un lot de 160 observations :
    # effectifs retenus/exclus, motifs et valeurs publiees dans le JSON.
    components = _components()
    aligned_labels = components["observed"][components["permutation"]]
    aligned_probabilities = components["probability"][components["permutation"]]
    case = _make_case(result="stable")
    ref_features, ref_scores, ref_labels = case["reference"]
    cur_features, cur_scores, cur_labels = case["current"]
    ref_labels = ref_labels.copy()
    cur_labels = cur_labels.copy()
    cur_known = [CUR_PRED + pd.Timedelta(31, unit="D")] * 100 + [
        CUR_PRED + pd.Timedelta(35, unit="D")
    ] * 40 + [pd.NaT] * 20
    cur_labels["label_known_at"] = pd.Series(
        cur_known, index=cur_labels.index, dtype="datetime64[ns, UTC]"
    )
    for labels in (ref_labels, cur_labels):
        labels.loc[labels.index[:80], "expires_at"] = pd.NaT
        for index in labels.index[80:]:
            pred = labels.loc[index, "prediction_at"]
            labels.loc[index, "expires_at"] = pred + pd.Timedelta(1, unit="D")
    case["reference"] = (ref_features, ref_scores, ref_labels)
    case["current"] = (cur_features, cur_scores, cur_labels)
    paths = _write_case(tmp_path / "inputs", case)
    out = tmp_path / "out"
    as_of = "2026-03-23T00:00:00Z"
    code, payload, stderr = _call_cli(capsys, _cli_argv(paths, out, as_of=as_of))
    assert code == 0, stderr
    assert stderr.strip() == ""
    assert payload["status"] == "sans_alerte"
    assert payload["exit_code"] == 0
    assert payload["alerts"] == 0
    summary, alerts_payload, html = _read_outputs(out)
    assert summary["performance"]["as_of"] == as_of
    assert summary["performance"]["label_known_at_policy"]

    ref_block = summary["performance"]["reference"]
    assert ref_block["status"] == "calcule"
    assert ref_block["coverage"]["matured_rows"] == N_ROWS
    assert ref_block["coverage"]["evaluated_rows"] == N_ROWS
    assert ref_block["coverage"]["horizon_non_atteint"] == 0
    assert ref_block["coverage"]["date_connaissance_label_absente"] == 0

    cur_block = summary["performance"]["current"]
    assert cur_block["status"] == "calcule"
    assert cur_block["reason"] is None
    coverage = cur_block["coverage"]
    assert coverage["score_rows"] == N_ROWS
    assert coverage["labels_file_rows"] == 2 * N_ROWS
    assert coverage["labeled_rows_matched"] == N_ROWS
    assert coverage["date_connaissance_label_absente"] == 20
    assert coverage["horizon_non_atteint"] == 40
    assert coverage["label_inconnu"] == 0
    assert coverage["matured_rows"] == 100
    assert coverage["score_absent_on_matured"] == 0
    assert coverage["evaluated_rows"] == 100
    assert coverage["coverage_rate_evaluated_vs_batch"] == 0.625
    assert coverage["coverage_rate_matured_vs_matched"] == 0.625
    assert coverage["coverage_rate_evaluated_vs_matured"] == 1.0
    expected_metrics = _expected_binary_metrics(
        aligned_labels[:100], aligned_probabilities[:100], THRESHOLD
    )
    assert cur_block["metrics"]["n"] == 100
    for key, expected in expected_metrics.items():
        assert cur_block["metrics"][key] == expected, key
    expires_prov = summary["performance"]["provenance"]["expires_at"]
    assert expires_prov["fournies"] == 2 * N_ROWS - 2 * 80
    assert expires_prov["deduites"] == 2 * 80
    assert expires_prov["horizon_jours"] == 30
    assert "prediction_at + 1 jour" in expires_prov["regle"]

    assert alerts_payload["alerts"] == summary["alerts"] == []
    assert alerts_payload["status"] == "sans_alerte"
    assert alerts_payload["counts"] == summary["alert_counts"]
    assert html.lstrip().startswith("<!DOCTYPE html>")
    assert "Value Drift" in html
    assert "kkbox:t26-ref-" not in html
    assert "kkbox:t26-cur-" not in html
    summary_text = (out / SUMMARY_FILENAME).read_text(encoding="utf-8")
    alerts_text = (out / ALERTS_FILENAME).read_text(encoding="utf-8")
    assert "kkbox:t26-ref-" not in summary_text
    assert "kkbox:t26-cur-" not in summary_text
    assert "kkbox:t26-cur-" not in alerts_text


_REPORT_FILENAMES = (HTML_FILENAME, SUMMARY_FILENAME, ALERTS_FILENAME)


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _directory_hashes(directory: Path, names: tuple[str, ...]) -> dict[str, str]:
    return {name: _sha256_file(directory / name) for name in names}


def _run_into_destination(
    paths: dict[str, Path],
    destination: Path,
    **overrides,
) -> dict:
    kwargs: dict = {
        "reference": paths["reference_features"],
        "current": paths["current_features"],
        "reference_scores": paths["reference_scores"],
        "current_scores": paths["current_scores"],
        "reference_batch_id": REF_BATCH,
        "current_batch_id": CUR_BATCH,
        "source": SOURCE,
        "score_kind": SCORE_KIND,
        "labels": paths["labels"],
        "as_of": DEFAULT_AS_OF,
        "output_dir": destination,
    }
    kwargs.update(overrides)
    return run_monitoring(**kwargs)


def _assert_publication_intact(
    destination: Path,
    initial_hashes: dict[str, str],
    witness: Path,
    witness_hash: str,
    parent: Path,
) -> None:
    assert _directory_hashes(destination, _REPORT_FILENAMES) == initial_hashes
    assert _sha256_file(witness) == witness_hash
    assert witness.read_text(encoding="utf-8") == "temoin independant T26"
    leftovers = list(parent.glob(".t26-monitoring-*"))
    assert leftovers == []
    assert not any(destination.glob(".t26-monitoring-*"))


def test_26_publication_echecs_preservent_le_dernier_ensemble_valide(tmp_path, monkeypatch):
    case_initial = _make_case(result="stable")
    paths_initial = _write_case(tmp_path / "initial_inputs", case_initial)
    destination = tmp_path / "destination"
    destination.mkdir()
    witness = destination / "temoin.txt"
    witness.write_text("temoin independant T26", encoding="utf-8")
    witness_hash = _sha256_file(witness)
    summary_initial = _run_into_destination(paths_initial, destination)
    assert summary_initial["status"] == "sans_alerte"
    initial_hashes = _directory_hashes(destination, _REPORT_FILENAMES)
    assert len(set(initial_hashes.values())) == 3

    case_new = _make_case(result="drift_all")
    paths_new = _write_case(tmp_path / "new_inputs", case_new)

    # (1) Erreur de generation HTML : un HTML partiel est ecrit dans le
    # dossier de staging puis l'erreur survient -> destination intacte.
    real_evaluate_drift = report_module.evaluate_drift

    def failing_evaluate_drift(*args, **kwargs):
        evaluation = real_evaluate_drift(*args, **kwargs)

        class FailingSnapshot:
            def save_html(self, path):
                Path(path).write_text("<html>rapport partiel rejete</html>", encoding="utf-8")
                raise OSError("panne simulee de generation HTML")

        evaluation.snapshot = FailingSnapshot()
        return evaluation

    with monkeypatch.context() as patch:
        patch.setattr(report_module, "evaluate_drift", failing_evaluate_drift)
        with pytest.raises(MonitoringEngineError) as excinfo:
            _run_into_destination(paths_new, destination)
    assert excinfo.value.code == "rapport_html_impossible"
    _assert_publication_intact(destination, initial_hashes, witness, witness_hash, tmp_path)

    # (2) Refus du controle de confidentialite : aucun rapport rejete accessible.
    def refuse_identifiers(*args, **kwargs):
        raise MonitoringEngineError(
            "fuite_identifiant_client",
            "Refus de confidentialite simule.",
            details={"output": kwargs.get("target", "test"), "identifiers_checked": 1},
        )

    with monkeypatch.context() as patch:
        patch.setattr(report_module, "_assert_no_identifiers", refuse_identifiers)
        with pytest.raises(MonitoringEngineError) as excinfo:
            _run_into_destination(paths_new, destination)
    assert excinfo.value.code == "fuite_identifiant_client"
    _assert_publication_intact(destination, initial_hashes, witness, witness_hash, tmp_path)
    rejected_summary = json.loads((destination / SUMMARY_FILENAME).read_text(encoding="utf-8"))
    assert rejected_summary["status"] == "sans_alerte"
    assert rejected_summary["alerts"] == []

    # (2b) Meme refus vers une destination vierge : aucun fichier rapport cree.
    fresh_privacy = tmp_path / "destination_vierge_confidentialite"
    fresh_privacy.mkdir()
    fresh_witness = fresh_privacy / "temoin.txt"
    fresh_witness.write_text("temoin independant T26", encoding="utf-8")
    fresh_witness_hash = _sha256_file(fresh_witness)
    with monkeypatch.context() as patch:
        patch.setattr(report_module, "_assert_no_identifiers", refuse_identifiers)
        with pytest.raises(MonitoringEngineError) as excinfo:
            _run_into_destination(paths_new, fresh_privacy)
    assert excinfo.value.code == "fuite_identifiant_client"
    for name in _REPORT_FILENAMES:
        assert not (fresh_privacy / name).exists()
    assert _sha256_file(fresh_witness) == fresh_witness_hash
    assert list(tmp_path.glob(".t26-monitoring-*")) == []

    # (3a) Erreur de serialisation JSON.
    def failing_serialize(payload):
        raise ValueError("valeur non serialisable simulee")

    with monkeypatch.context() as patch:
        patch.setattr(report_module, "_serialize", failing_serialize)
        with pytest.raises(MonitoringEngineError) as excinfo:
            _run_into_destination(paths_new, destination)
    assert excinfo.value.code == "serialisation_impossible"
    _assert_publication_intact(destination, initial_hashes, witness, witness_hash, tmp_path)

    # (3b) Erreur d'ecriture du JSON dans le staging.
    def failing_write(path, text):
        raise MonitoringEngineError(
            "ecriture_impossible",
            "Ecriture JSON simulee impossible.",
            details={"file": Path(path).name},
        )

    with monkeypatch.context() as patch:
        patch.setattr(report_module, "_write_text", failing_write)
        with pytest.raises(MonitoringEngineError) as excinfo:
            _run_into_destination(paths_new, destination)
    assert excinfo.value.code == "ecriture_impossible"
    _assert_publication_intact(destination, initial_hashes, witness, witness_hash, tmp_path)

    # (4) Erreur pendant la publication apres remplacement du premier fichier :
    # restauration du dernier ensemble valide complet.
    calls = {"count": 0}
    real_replace = report_module._replace_file

    def failing_after_first(source, target):
        calls["count"] += 1
        if calls["count"] == 2:
            raise OSError("panne simulee pendant la publication")
        return real_replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(report_module, "_replace_file", failing_after_first)
        with pytest.raises(MonitoringEngineError) as excinfo:
            _run_into_destination(paths_new, destination)
    assert excinfo.value.code == "publication_impossible"
    assert calls["count"] == 2
    assert excinfo.value.details["published_before_echec"] == [HTML_FILENAME]
    assert excinfo.value.details["restauration_ok"] is True
    _assert_publication_intact(destination, initial_hashes, witness, witness_hash, tmp_path)

    # (4b) Meme panne vers une destination initialement sans rapport :
    # le premier fichier remplace est retire, aucun ensemble partiel ne reste.
    fresh_publish = tmp_path / "destination_vierge_publication"
    fresh_publish.mkdir()
    fresh_publish_witness = fresh_publish / "temoin.txt"
    fresh_publish_witness.write_text("temoin independant T26", encoding="utf-8")
    fresh_publish_witness_hash = _sha256_file(fresh_publish_witness)
    fresh_calls = {"count": 0}

    def failing_after_first_fresh(source, target):
        fresh_calls["count"] += 1
        if fresh_calls["count"] == 2:
            raise OSError("panne simulee pendant la publication")
        return real_replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(report_module, "_replace_file", failing_after_first_fresh)
        with pytest.raises(MonitoringEngineError) as excinfo:
            _run_into_destination(paths_new, fresh_publish)
    assert excinfo.value.code == "publication_impossible"
    assert fresh_calls["count"] == 2
    for name in _REPORT_FILENAMES:
        assert not (fresh_publish / name).exists()
    assert _sha256_file(fresh_publish_witness) == fresh_publish_witness_hash
    assert list(tmp_path.glob(".t26-monitoring-*")) == []

    # Nouvelle execution reussie : ensemble coherent publie, temoin preserve.
    summary_new = _run_into_destination(paths_new, destination)
    assert summary_new["status"] == "alerte"
    new_hashes = _directory_hashes(destination, _REPORT_FILENAMES)
    for name in _REPORT_FILENAMES:
        assert new_hashes[name] != initial_hashes[name], name
    assert _sha256_file(witness) == witness_hash
    summary_published = json.loads((destination / SUMMARY_FILENAME).read_text(encoding="utf-8"))
    alerts_published = json.loads((destination / ALERTS_FILENAME).read_text(encoding="utf-8"))
    assert summary_published == summary_new
    assert summary_published["status"] == "alerte"
    assert alerts_published["alerts"] == summary_published["alerts"]
    assert alerts_published["counts"] == summary_published["alert_counts"]
    assert alerts_published["status"] == summary_published["status"]
    html_published = (destination / HTML_FILENAME).read_text(encoding="utf-8")
    assert html_published.lstrip().startswith("<!DOCTYPE html>")
    assert "Value Drift" in html_published
    assert "kkbox:t26-cur-" not in html_published
    assert list(tmp_path.glob(".t26-monitoring-*")) == []


def test_27_publication_concurrente_meme_destination(tmp_path):
    case_a = _make_case(result="stable")
    case_b = _make_case(result="drift_all")
    paths_a = _write_case(tmp_path / "inputs_a", case_a)
    paths_b = _write_case(tmp_path / "inputs_b", case_b)

    solo_a = tmp_path / "solo_a"
    solo_b = tmp_path / "solo_b"
    summary_a = _run_into_destination(paths_a, solo_a)
    summary_b = _run_into_destination(paths_b, solo_b)
    assert summary_a["status"] == "sans_alerte"
    assert summary_b["status"] == "alerte"
    solo_hashes_a = _directory_hashes(solo_a, (SUMMARY_FILENAME, ALERTS_FILENAME))
    solo_hashes_b = _directory_hashes(solo_b, (SUMMARY_FILENAME, ALERTS_FILENAME))
    assert solo_hashes_a != solo_hashes_b

    destination = tmp_path / "destination_concurrente"
    destination.mkdir()
    witness = destination / "temoin.txt"
    witness.write_text("temoin independant T26", encoding="utf-8")
    witness_hash = _sha256_file(witness)

    script = tmp_path / "run_concurrent.py"
    script.write_text(
        "import json, sys, time\n"
        "from pathlib import Path\n"
        f"sys.path.insert(0, {str(REPO_ROOT)!r})\n"
        "from infra.monitoring import report as report_module\n"
        "out_dir = Path(sys.argv[1])\n"
        "args = json.loads(sys.argv[2])\n"
        "real_replace = getattr(report_module, '_replace_file', None)\n"
        "if real_replace is not None:\n"
        "    def slow_replace(source, target):\n"
        "        time.sleep(0.35)\n"
        "        return real_replace(source, target)\n"
        "    report_module._replace_file = slow_replace\n"
        "args['output_dir'] = out_dir\n"
        "summary = report_module.run_monitoring(**args)\n"
        "print(json.dumps({'status': summary['status']}))\n",
        encoding="utf-8",
    )

    def build_args(paths: dict[str, Path]) -> dict:
        return {
            "reference": str(paths["reference_features"]),
            "current": str(paths["current_features"]),
            "reference_scores": str(paths["reference_scores"]),
            "current_scores": str(paths["current_scores"]),
            "reference_batch_id": REF_BATCH,
            "current_batch_id": CUR_BATCH,
            "source": SOURCE,
            "score_kind": SCORE_KIND,
            "labels": str(paths["labels"]),
            "as_of": DEFAULT_AS_OF,
        }

    processes = [
        subprocess.Popen(
            [sys.executable, str(script), str(destination), json.dumps(build_args(paths))],
            cwd=str(REPO_ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        for paths in (paths_a, paths_b)
    ]
    outputs = []
    for process in processes:
        stdout, stderr = process.communicate(timeout=180)
        assert process.returncode == 0, stderr
        lines = [line for line in stdout.splitlines() if line.strip()]
        assert lines
        outputs.append(json.loads(lines[-1]))
    assert {item["status"] for item in outputs} <= {"sans_alerte", "alerte"}

    final_hashes = _directory_hashes(destination, (SUMMARY_FILENAME, ALERTS_FILENAME))
    assert final_hashes in (solo_hashes_a, solo_hashes_b)
    summary_final = json.loads((destination / SUMMARY_FILENAME).read_text(encoding="utf-8"))
    alerts_final = json.loads((destination / ALERTS_FILENAME).read_text(encoding="utf-8"))
    assert alerts_final["alerts"] == summary_final["alerts"]
    assert alerts_final["counts"] == summary_final["alert_counts"]
    assert alerts_final["status"] == summary_final["status"]
    winner = "sans_alerte" if final_hashes == solo_hashes_a else "alerte"
    assert summary_final["status"] == winner
    html_final = (destination / HTML_FILENAME).read_text(encoding="utf-8")
    assert html_final.lstrip().startswith("<!DOCTYPE html>")
    assert "Value Drift" in html_final
    assert _sha256_file(witness) == witness_hash
    assert list(tmp_path.glob(".t26-monitoring-*")) == []


# ---------------------------------------------------------------------------
# Manquants compares a la reference et sorties natives T14/T15.
# ---------------------------------------------------------------------------

MISSING_RULE = "taux_valeurs_manquantes_depasse"


def _missing_alerts(items: list[dict]) -> list[dict]:
    return [item for item in items if item["rule_id"] == MISSING_RULE]


def _set_missing(frame: pd.DataFrame, column: str, count: int) -> None:
    """Rend nulles ``count`` lignes reparties ; les masques croissants sont emboites."""
    order = np.random.default_rng(SEED).permutation(len(frame))
    frame.loc[order[:count], column] = np.nan


def _run_amex_missing(tmp_path: Path, capsys, current_counts: dict[str, int]) -> tuple[int, dict]:
    # 200 lignes : 96 %, 30 % et 20 % de manquants structurels exacts.
    reference_counts = {"P_2": 192, "D_39": 60, "B_1": 40}
    case = _make_amex_case(200)
    for side, counts in (("reference", reference_counts),
                         ("current", {**reference_counts, **current_counts})):
        for column, count in counts.items():
            _set_missing(case[side][0], column, count)
    paths = _write_case(tmp_path / "inputs", case)
    out = tmp_path / "out"
    code, _payload, _stderr = _call_cli(capsys, _cli_argv(
        paths, out, labels=False, as_of=None, source="amex", score_kind="default_probability",
        reference_batch_id="amex-ref-2026-01", current_batch_id="amex-cur-2026-02",
    ))
    return code, _read_outputs(out)[0]


def test_28_amex_manquants_structurels_identiques_sans_alerte(tmp_path, capsys):
    code, summary = _run_amex_missing(tmp_path, capsys, {})
    assert _missing_alerts(summary["alerts"]) == []
    assert summary["alerts"] == []
    assert code == 0
    # Les taux des deux lots restent visibles dans le resume.
    for side in ("reference", "current"):
        columns = summary["quality"][side]["columns"]
        assert [columns[name]["missing_rate"] for name in ("P_2", "D_39", "B_1")] == [0.96, 0.3, 0.2]
    assert summary["rules_snapshot"]["quality"]["max_missing_rate_increase"] == 0.05
    assert summary["rules_snapshot"]["quality"]["missing_rate_increase_comparison"] == ">"
    assert summary["quality"]["thresholds"]["max_missing_rate_increase"] == 0.05


def test_29_amex_hausse_des_manquants_une_seule_alerte(tmp_path, capsys):
    code, summary = _run_amex_missing(tmp_path, capsys, {"D_39": 90})
    assert code == 1
    assert len(summary["alerts"]) == 1
    alert = summary["alerts"][0]
    _check_alert_contract(alert, source="amex")
    assert alert["rule_id"] == MISSING_RULE
    assert alert["target_name"] == "D_39"
    assert alert["period"]["batch_role"] == "current"
    assert alert["measured_value"] == 0.45
    assert alert["threshold"] == 0.05
    assert alert["comparison"] == ">"
    assert alert["details"]["reference_missing_rate"] == 0.3
    assert alert["details"]["missing_rate_increase"] == 0.15
    assert alert["details"]["max_missing_rate_increase"] == 0.05
    assert "30.00%" in alert["message"]


def _kkbox_missing_findings(
    base: Path, reference_count: int, current_count: int, *, case: dict | None = None,
) -> list[dict]:
    case = _make_case() if case is None else case
    _set_missing(case["reference"][0], "paid_amount_30d", reference_count)
    _set_missing(case["current"][0], "paid_amount_30d", current_count)
    paths = _write_case(base, case, include_labels=False)
    batches = [
        load_batch(role=role, path=paths[f"{role}_features"], batch_id=batch_id, source=SOURCE,
                   score_kind=SCORE_KIND, score_column=None, scores_path=paths[f"{role}_scores"])
        for role, batch_id in (("reference", REF_BATCH), ("current", CUR_BATCH))
    ]
    quality, _distributions, findings = evaluate_quality_and_distributions(
        *batches, resolve_score(SCORE_KIND, SOURCE), RULES,
    )
    assert quality["reference"]["columns"]["paid_amount_30d"]["missing_count"] == reference_count
    return _missing_alerts(findings)


def test_30_hausse_de_cinq_points_exacte_puis_juste_au_dessus(tmp_path):
    # 160 lignes : 10 % -> 15 %, puis 15 % -> 20 % (0.2 - 0.15 > 0.05 en flottants).
    assert _kkbox_missing_findings(tmp_path / "exact_10_15", 16, 24) == []
    assert _kkbox_missing_findings(tmp_path / "exact_15_20", 24, 32) == []
    # Une ligne de plus suffit a depasser l'ecart autorise.
    above = _kkbox_missing_findings(tmp_path / "au_dessus", 16, 25)
    assert [(item["batch"], item["column"]) for item in above] == [("current", "paid_amount_30d")]
    assert above[0]["details"]["missing_rate_increase"] == 0.05625
    # Le taux courant doit aussi depasser 5 % : 0 % -> 5 % pile ne declenche rien.
    assert _kkbox_missing_findings(tmp_path / "taux_5", 0, 8) == []


def test_31_manquants_seulement_dans_la_reference(tmp_path):
    assert _kkbox_missing_findings(tmp_path / "inputs", 48, 0) == []

    # Serie de reference indisponible (classe predite absente) : taux de reference 0.
    case = _make_case()
    case["reference"] = (case["reference"][0], case["reference"][1].drop(columns=["risk_class"]), None)
    _set_missing(case["current"][1], "risk_class", 16)
    findings = _kkbox_missing_findings(tmp_path / "classe_absente", 0, 0, case=case)
    assert [item["column"] for item in findings] == ["label"]
    assert findings[0]["details"]["reference_missing_rate"] == 0.0
    assert findings[0]["details"]["missing_rate_increase"] == 0.1


@pytest.mark.parametrize("value", [None, True, -0.01, float("nan"), float("inf"), "0.05"])
def test_32_parametre_hausse_manquants_obligatoire_et_valide(tmp_path, value):
    rules = copy.deepcopy(RULES)
    if value is None:
        rules["quality"].pop("max_missing_rate_increase", None)
    else:
        rules["quality"]["max_missing_rate_increase"] = value
    path = tmp_path / "rules.json"
    path.write_text(json.dumps(rules), encoding="utf-8")
    with pytest.raises(ValueError, match="max_missing_rate_increase"):
        load_rules(path)


def _make_t14_native_case() -> dict[str, tuple[pd.DataFrame, pd.DataFrame]]:
    """Colonnes de ``score_frame`` (models/default/score.py), dates sans fuseau."""
    cases: dict[str, tuple[pd.DataFrame, pd.DataFrame]] = {}
    for side, (features, scores, _labels) in _make_amex_case().items():
        n = len(features)
        naive = pd.Series(features["prediction_at"]).dt.tz_convert(None).astype("datetime64[ns]")
        features = features[["customer_key", *AMEX_NUMERIC_FEATURES, *AMEX_CATEGORICAL_FEATURES]].copy()
        features.insert(1, "prediction_at", naive)
        native = pd.DataFrame({
            "customer_key": features["customer_key"],
            "prediction_at": naive,
            "model_version": "t14-amex-run",
            "data_origin": "synthetic",
            "feature_version": "amex_default_features_v1",
            "threshold": 0.5,
            "decision_version": "amex_default_decision_v1",
            "decision_fingerprint": "0" * 64,
            "eligibility_reason": pd.Series(pd.NA, index=features.index, dtype="object"),
            "probability": scores["probability"].astype("float64"),
            "risk_class": scores["risk_class"].astype("int8").astype("Int8"),
            "shap_numeric__P_2": np.linspace(-0.2, 0.2, n),
            "shap_base_log_odds": -1.0,
        })
        # Client sans aucune variable : ligne non eligible, sans score.
        features.loc[0, [*AMEX_NUMERIC_FEATURES, *AMEX_CATEGORICAL_FEATURES]] = None
        native.loc[0, ["probability", "risk_class", "shap_numeric__P_2", "shap_base_log_odds"]] = pd.NA
        native.loc[0, "eligibility_reason"] = "no_features"
        cases[side] = (features, native)
    return cases


def test_33_sortie_native_t14_sans_fuseau(tmp_path, capsys):
    case = _make_t14_native_case()
    argv = ["--source", "amex", "--score-kind", "default_probability", "--output-dir", str(tmp_path / "out")]
    for side, (features, scores) in case.items():
        for frame, name, option in ((features, "features", f"--{side}"),
                                    (scores, "scores", f"--{side}-scores")):
            path = tmp_path / f"{side}_{name}.parquet"
            frame.to_parquet(path, index=False)
            assert str(pd.read_parquet(path)["prediction_at"].dtype) == "datetime64[ns]"
            argv.extend([option, str(path)])
        argv.extend([f"--{side}-batch-id", f"t14-{side}"])
    code, payload, _stderr = _call_cli(capsys, argv)
    assert code == 0, payload
    assert payload["model_version"] == "t14-amex-run"
    summary, _alerts, _html = _read_outputs(tmp_path / "out")
    for side, stamp in (("reference", "2026-01-20T00:00:00Z"), ("current", "2026-02-20T00:00:00Z")):
        assert summary["period"][side]["start"] == stamp
        assert summary["period"][side]["end"] == stamp
        assert summary["batches"][side]["score_input_format"] == "tuples_scores"
        assert summary["batches"][side]["score_rows_matched"] == N_ROWS
        assert summary["batches"][side]["rows_without_score"] == 1


def _make_t15_native_frame(as_of: date, batch_id: str) -> pd.DataFrame:
    """Colonnes de ``segment_bank`` (models/segmentation/bank.py)."""
    n = N_ROWS
    operations = np.arange(n) % 40
    recency = np.where(operations == 0, 45, np.arange(n) % 30)
    frame = pd.DataFrame({
        "source": "bank",
        "customer_key": [f"bank:ttrs:syn-{index:04d}" for index in range(n)],
        "data_origin": "synthetic",
        "batch_id": batch_id,
        "origin": "ttrs",
        "as_of": [as_of] * n,
        "rule_version": "bank_activity_v1",
        "frequent_count": 5,
        "rule_fingerprint": "0" * 64,
        "first_seen_date": [as_of - timedelta(days=400)] * n,
        "last_transaction_date": [as_of - timedelta(days=int(days)) for days in recency],
        "recency_days": pd.Series(recency, dtype="Int64"),
        "operations_30d": pd.Series(operations, dtype="Int64"),
        "active_days_30d": pd.Series(np.minimum(operations, 30), dtype="Int64"),
        "categories_30d": pd.Series(np.minimum(operations, 12), dtype="Int64"),
        "history_days": pd.Series(300 + np.arange(n), dtype="Int64"),
        "eligible": True,
        "segment": np.select([operations == 0, operations >= 5], ["no_recent_activity", "frequent"], "occasional"),
        "segment_reason": np.select(
            [operations == 0, operations >= 5],
            ["no_operation_in_window", "operations_at_least_threshold"], "operations_below_threshold",
        ),
        "segment_reason_rule": ">=",
    })
    # Client observe apres as_of : non eligible, sans mesure ni segment.
    frame.loc[1, ["last_transaction_date", "recency_days", "operations_30d", "active_days_30d",
                  "categories_30d", "history_days", "segment"]] = None
    frame.loc[1, "eligible"] = False
    frame.loc[1, "first_seen_date"] = as_of
    frame.loc[1, "segment_reason"] = "observed_after_as_of"
    return frame


def test_34_sortie_native_t15_fichier_unique(tmp_path, capsys):
    argv = ["--source", "bank", "--score-kind", "segment", "--output-dir", str(tmp_path / "out")]
    for side, as_of in (("reference", date(2026, 1, 20)), ("current", date(2026, 2, 20))):
        path = tmp_path / f"{side}.parquet"
        _make_t15_native_frame(as_of, f"t15-{side}").to_parquet(path, index=False)
        stored = pd.read_parquet(path)
        assert type(stored["as_of"].iloc[0]) is date
        assert not {"prediction_at", "model_version", "version"} & set(stored.columns)
        argv.extend([f"--{side}", str(path)])
    code, payload, _stderr = _call_cli(capsys, argv)
    assert code == 0, payload
    assert payload["model_version"] == "bank_activity_v1"
    summary, _alerts, _html = _read_outputs(tmp_path / "out")
    assert summary["model_version"] == "bank_activity_v1"
    assert summary["period"]["reference"]["start"] == "2026-01-20T00:00:00Z"
    assert summary["period"]["current"]["start"] == "2026-02-20T00:00:00Z"
    assert summary["batches"]["current"]["batch_id"] == "t15-current"
    assert summary["batches"]["current"]["score_column"] == "segment"
    assert summary["batches"]["current"]["rows_without_score"] == 1


def _load_current(paths: dict[str, Path], **options):
    return load_batch(role="current", path=paths["current_features"], batch_id=CUR_BATCH, source=SOURCE,
                      score_kind=SCORE_KIND, score_column=None, scores_path=paths["current_scores"], **options)


def test_35_priorite_prediction_at_et_model_version(tmp_path):
    other_date = CUR_PRED + pd.Timedelta(12, unit="h")

    def load(name: str, version_column: str | None, *, keep_dates: bool = True):
        case = _make_case()
        frames = []
        for frame in case["current"][:2]:
            frame = frame.drop(columns=["model_version"], errors="ignore")
            frame["as_of"] = other_date
            frame["rule_version"] = "regle-v9"
            if version_column is not None:
                frame[version_column] = MODEL_VERSION
            if not keep_dates:
                frame = frame.drop(columns=["prediction_at"])
            frames.append(frame)
        case["current"] = (*frames, case["current"][2])
        return _load_current(_write_case(tmp_path / name, case, include_labels=False))

    # Les deux colonnes existent : prediction_at et model_version/version gagnent.
    for version_column in ("model_version", "version"):
        batch = load(version_column, version_column)
        assert batch.period_start == batch.period_end == "2026-02-20T00:00:00Z"
        assert batch.model_version == MODEL_VERSION
        assert batch.score_rows_matched == N_ROWS
    # Sans elles, as_of et rule_version prennent le relais dans les deux fichiers.
    batch = load("repli", None, keep_dates=False)
    assert batch.period_start == batch.period_end == "2026-02-20T12:00:00Z"
    assert batch.model_version == "regle-v9"
    assert batch.score_rows_matched == N_ROWS


def test_36_as_of_sans_fuseau_toujours_refuse(tmp_path, capsys):
    paths = _write_case(tmp_path / "inputs", _make_case())
    code, payload, _stderr = _call_cli(
        capsys, _cli_argv(paths, tmp_path / "out", as_of="2026-05-01T00:00:00"),
    )
    assert code == 2
    assert payload["error"]["code"] == "date_sans_fuseau"
    assert not (tmp_path / "out" / SUMMARY_FILENAME).exists()


def test_37_dates_sans_fuseau_lues_en_utc_et_dates_invalides_refusees(tmp_path):
    expected = pd.Timestamp("2026-01-20T00:00:00Z")
    for value in (pd.Timestamp("2026-01-20"), date(2026, 1, 20), "2026-01-20", "2026-01-20 00:00:00",
                  "2026-01-20T00:00:00Z", "2026-01-20T01:00:00+01:00"):
        parsed = parse_utc_series(pd.Series([value]), role="current", column="prediction_at")
        assert parsed.iloc[0] == expected, value
        assert str(parsed.dt.tz) == "UTC"
    # Un nombre ou un texte non ISO ne devient pas une date par defaut.
    for value in ("pas-une-date", "now", "01/02/2026", 20260120, 1.5, True):
        with pytest.raises(MonitoringInputError) as excinfo:
            parse_utc_series(pd.Series([value]), role="current", column="prediction_at")
        assert excinfo.value.code == "date_invalide", value

    # L'export app_read.model_metrics garde son exigence de fuseau.
    case = _make_case()
    export = _export_model_metrics(case["current"][1])
    export["as_of"] = export["as_of"].dt.tz_convert(None)
    case["current"] = (case["current"][0], export, case["current"][2])
    with pytest.raises(MonitoringInputError) as excinfo:
        _load_current(_write_case(tmp_path / "export", case, include_labels=False))
    assert excinfo.value.code == "date_sans_fuseau"
