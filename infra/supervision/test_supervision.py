"""Tests T27 sans Docker : exporteur, rapports T26 et mesure des traitements."""

import json
import sys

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


def test_t26_reports(tmp_path):
    run = tmp_path / "kkbox"
    run.mkdir()
    (run / "monitoring_summary.json").write_text(json.dumps({"source": "kkbox", "drift": {"columns": {
        "a": {"status": "calcule", "measured_value": 0.3, "threshold": 0.2},
        "b": {"status": "non_evaluable", "measured_value": None}}}}))
    (run / "monitoring_alerts.json").write_text(json.dumps({"alerts": [
        {"severity": "haute", "rule_id": "derive_variable", "source": "kkbox", "target_role": "variable"}]}))
    out = text({"SUPERVISION_TARGETS": "", "T26_OUTPUT_DIR": str(tmp_path)})
    assert 't26_drift_value{run="kkbox",target="a"} 0.3' in out
    assert 'target="b"' not in out
    assert 'rule_id="derive_variable"' in out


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
