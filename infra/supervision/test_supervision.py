"""Tests T27 sans Docker : exporteur, rapports T26 et mesure des traitements."""

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from prometheus_client import CollectorRegistry, generate_latest

from infra.supervision import exporter, timed


def text(env):
    registry = CollectorRegistry()
    registry.register(exporter.Collector(env))
    return generate_latest(registry).decode()


def test_service_down_is_zero(tmp_path, monkeypatch):
    monkeypatch.setitem(exporter.TARGETS, "api", ("tcp", "127.0.0.1:1"))
    assert 'ci_service_up{component="api"} 0.0' in text({"SUPERVISION_TARGETS": "api", "T26_OUTPUT_DIR": str(tmp_path)})


def test_unknown_target_rejected():
    with pytest.raises(ValueError):
        exporter.Collector({"SUPERVISION_TARGETS": "inconnu"})


def test_database_failure_keeps_other_sections(tmp_path, monkeypatch):
    monkeypatch.setitem(exporter.TARGETS, "postgres", ("tcp", "127.0.0.1:1"))
    out = text({"SUPERVISION_TARGETS": "postgres", "MONITOR_DSN": "host=127.0.0.1 port=1 user=x dbname=x",
                "T26_OUTPUT_DIR": str(tmp_path)})
    assert 'ci_exporter_section_ok{section="database"} 0.0' in out
    assert 'ci_service_up{component="postgres"} 0.0' in out


@pytest.fixture
def mute():
    """Adresse d'un serveur qui accepte la connexion et ne répond jamais."""
    with socket.create_server(("127.0.0.1", 0), backlog=50) as server:
        yield "127.0.0.1:%d" % server.getsockname()[1]


@pytest.mark.parametrize("database_answers", [False, True])
def test_mute_services_stay_under_scrape_timeout(tmp_path, monkeypatch, mute, database_answers):
    http = ["minio", "ollama", "keycloak", "api", "web", "airflow"]
    for name in http:
        monkeypatch.setitem(exporter.TARGETS, name, (exporter.TARGETS[name][0], f"http://{mute}/"))
    for name in ("postgres", "kafka"):
        monkeypatch.setitem(exporter.TARGETS, name, ("tcp", mute))
    if database_answers:  # la section Kafka atteint alors le broker muet
        monkeypatch.setattr(exporter, "rows", lambda _dsn, _query: [])
    host, port = mute.split(":")
    start = time.monotonic()
    out = text({"SUPERVISION_TARGETS": ",".join(http + ["postgres", "kafka"]), "T26_OUTPUT_DIR": str(tmp_path),
                "MONITOR_DSN": f"host={host} port={port} user=x dbname=x", "KAFKA_BOOTSTRAP_SERVERS": mute})
    assert time.monotonic() - start < 14
    for name in http:
        assert f'ci_service_up{{component="{name}"}} 0.0' in out
    assert 'ci_exporter_section_ok{section="kafka"} 0.0' in out
    assert f'ci_exporter_section_ok{{section="database"}} {float(database_answers)}' in out


def test_section_over_budget_is_dropped(tmp_path, monkeypatch):
    monkeypatch.setattr(exporter, "SECTIONS_BUDGET", 0.2)
    monkeypatch.setattr(exporter, "database_metrics", lambda _dsn: time.sleep(1))
    monkeypatch.setitem(exporter.TARGETS, "postgres", ("tcp", "127.0.0.1:1"))
    out = text({"SUPERVISION_TARGETS": "postgres", "MONITOR_DSN": "x", "T26_OUTPUT_DIR": str(tmp_path)})
    assert 'ci_exporter_section_ok{section="database"} 0.0' in out
    assert 'ci_exporter_section_ok{section="services"} 1.0' in out


def report(directory, summary, alerts=()):
    directory.mkdir()
    (directory / "monitoring_summary.json").write_text(json.dumps(summary))
    (directory / "monitoring_alerts.json").write_text(json.dumps({"alerts": list(alerts)}))


def test_t26_reports(tmp_path):
    report(tmp_path / "kkbox", {
        "status": "alerte", "source": "kkbox",
        "drift": {"columns": {"a": {"status": "calcule", "measured_value": 0.3, "threshold": 0.2},
                              "b": {"status": "non_evaluable", "reason": "effectif_insuffisant", "measured_value": None}}},
        "quality": {"current": {"columns": {"a": {"status": "calcule", "missing_rate": 0.12},
                                            "c": {"status": "indisponible", "reason": "colonne_indisponible", "missing_rate": None}}}},
        "distributions": {"score_availability": {"current": {"status": "calcule", "reason": None, "rate": 0.9}}},
        "performance": {
            "reference": {"status": "calcule", "metrics": {"f1": 0.7, "confusion_matrix": {"tp": 1}}},
            "current": {"status": "calcule", "metrics": {"f1": 0.0}},
            "comparison": {"status": "calcule", "metrics_delta_courant_moins_reference": {"f1": -0.7}},
            "degradation": {"status": "detectee", "thresholds": {"f1": 0.15, "roc_auc": 0.05}, "triggered_metrics": ["f1"],
                            "checks": {"f1": {"measured_value": 0.7, "threshold": 0.15}}}},
        "registry": {"status": "verifie", "reason": None, "tracking_file": "/secret/tracking.db",
                     "model": {"run_id": "identifiant-secret"}},
    }, [{"severity": "haute", "rule_id": "derive_variable", "source": "kkbox", "target_role": "variable"}])
    out = text({"SUPERVISION_TARGETS": "", "T26_OUTPUT_DIR": str(tmp_path)})
    for line in ('t26_drift_value{run="kkbox",target="a"} 0.3',
                 't26_missing_rate{column="a",run="kkbox"} 0.12',
                 't26_score_availability{run="kkbox"} 0.9',
                 't26_performance{batch="current",metric="f1",run="kkbox"} 0.0',  # vrai zéro mesuré
                 't26_performance_delta{metric="f1",run="kkbox"} -0.7',
                 't26_degradation_value{metric="f1",run="kkbox"} 0.7',
                 't26_degradation_threshold{metric="f1",run="kkbox"} 0.15',
                 't26_evaluation_info{reason="",run="kkbox",section="degradation",status="detectee",target="f1"} 1.0',
                 't26_evaluation_info{reason="metrique_indisponible",run="kkbox",section="degradation",'
                 'status="non_evaluable",target="roc_auc"} 1.0',
                 't26_evaluation_info{reason="effectif_insuffisant",run="kkbox",section="derive",'
                 'status="non_evaluable",target="b"} 1.0',
                 't26_evaluation_info{reason="",run="kkbox",section="registre",status="verifie",target=""} 1.0'):
        assert line in out
    assert 'rule_id="derive_variable"' in out
    for absent in ('t26_drift_value{run="kkbox",target="b"}', 't26_missing_rate{column="c"',
                   't26_degradation_value{metric="roc_auc"', "confusion_matrix", "secret"):
        assert absent not in out


def test_t26_not_evaluable_has_no_value(tmp_path):
    block = {"status": "non_evaluable", "reason": "verite_terrain_absente", "metrics": None}
    report(tmp_path / "r", {"status": "sans_alerte", "performance": {
        "current": block, "comparison": {**block, "metrics_delta_courant_moins_reference": None},
        "degradation": {**block, "thresholds": {"f1": 0.15}, "checks": {}}}})
    out = text({"SUPERVISION_TARGETS": "", "T26_OUTPUT_DIR": str(tmp_path)})
    assert not any(line.startswith(("t26_performance{", "t26_performance_delta{", "t26_degradation_value{"))
                   for line in out.splitlines())
    for section, target in (("performance", "current"), ("degradation", "f1")):
        assert (f't26_evaluation_info{{reason="verite_terrain_absente",run="r",section="{section}",'
                f'status="non_evaluable",target="{target}"}} 1.0') in out


@pytest.mark.parametrize("summary_status, expected", [("sans_alerte", "1.0"), ("alerte", "2.0"), ("invalide", None)])
def test_t26_status_comes_from_summary(tmp_path, summary_status, expected):
    # La liste d'alertes contredit volontairement le statut : c'est le statut du rapport qui compte.
    report(tmp_path / "r", {"status": summary_status}, [{"severity": "haute"}] if summary_status == "sans_alerte" else [])
    out = text({"SUPERVISION_TARGETS": "", "T26_OUTPUT_DIR": str(tmp_path)})
    values = [line.split()[-1] for line in out.splitlines() if line.startswith("t26_monitoring_run_status{")]
    assert values == ([expected] if expected else [])


@pytest.mark.parametrize("expected", [0, 3])
def test_timed_keeps_exit_code_without_gateway(expected):
    assert timed.main(["--name", "x", "--gateway", "http://127.0.0.1:1", "--",
                       sys.executable, "-c", f"raise SystemExit({expected})"]) == expected


def test_kafka_lag_uses_stored_progress(monkeypatch):
    import confluent_kafka
    from types import SimpleNamespace

    class Fake:
        def __init__(self, _conf): pass
        def list_topics(self, timeout):
            names = [topic_for("bank")]
            return SimpleNamespace(topics={n: SimpleNamespace(partitions={0: None, 1: None}) for n in names})
        def get_watermark_offsets(self, _partition, timeout): return (0, 100)
        def close(self): pass

    sys.path.append(str(exporter.Path(exporter.__file__).resolve().parents[2] / "pipelines" / "kafka"))
    from consumer import DEFAULT_GROUP
    from events import topic_for

    monkeypatch.setattr(confluent_kafka, "Consumer", Fake)
    monkeypatch.setattr(exporter, "rows", lambda _dsn, _q: [(DEFAULT_GROUP, topic_for("bank"), 0, 70)])
    lag = next(exporter.kafka_metrics("dsn", "broker"))
    assert {s.labels["partition"]: s.value for s in lag.samples} == {"0": 30, "1": 100}


@pytest.mark.skipif(not Path("/proc/self/task").is_dir(), reason="script de conteneur Linux")
def test_airflow_container_exits_when_scheduler_dies(tmp_path):
    """T28 : sans cette sortie, une coupure de PostgreSQL laisse Airflow démarré mais sans ordonnanceur."""
    fake = tmp_path / "airflow"
    # Comme le vrai `standalone`, lance l'ordonnanceur depuis un thread et reste actif après son arrêt.
    fake.write_text(f"""#!{sys.executable}
import subprocess, sys, threading, time
if sys.argv[1] == "scheduler":
    time.sleep(2)
else:
    threading.Thread(target=lambda: (subprocess.Popen([sys.argv[0], "scheduler"]), time.sleep(30))).start()
""")
    fake.chmod(0o755)
    stale = tmp_path / "airflow-webserver.pid"
    stale.write_text("1")
    script = Path(__file__).resolve().parents[1] / "scripts" / "airflow-standalone.sh"
    process = subprocess.Popen(["bash", str(script)], stderr=subprocess.PIPE, text=True, start_new_session=True,
                               env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "AIRFLOW_WATCH_SECONDS": "0.5", "AIRFLOW_HOME": str(tmp_path)})
    try:
        assert process.wait(timeout=15) == 1
    finally:
        os.killpg(process.pid, signal.SIGKILL)
    assert not stale.exists()
    assert "Ordonnanceur Airflow arrêté" in process.stderr.read()
