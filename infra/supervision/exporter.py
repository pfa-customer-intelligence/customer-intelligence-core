"""Exporteur de supervision T27 : disponibilité, pipelines, agents, retard Kafka et rapports T26.

Lecture seule partout. Aucune étiquette ne contient d'identifiant client.
"""

import json
import logging
import os
import socket
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

from prometheus_client import start_http_server
from prometheus_client.core import REGISTRY, GaugeMetricFamily

LOG = logging.getLogger("supervision")

#: composant -> (type, adresse)
TARGETS = {
    "postgres": ("tcp", "postgres:5432"),
    "kafka": ("tcp", "kafka:29092"),
    "minio": ("http", "http://minio:9000/minio/health/live"),
    "ollama": ("http", os.getenv("OLLAMA_BASE_URL", "http://ollama:11434") + "/api/tags"),
    "keycloak": ("http", "http://keycloak:8080/realms/customer-intelligence"),
    "api": ("http", "http://api:8000/api/v1/health"),
    "web": ("http", "http://web:80/"),
    "airflow": ("airflow", "http://airflow:8080/health"),
    "consumer": ("heartbeat", ""),  # pas de port : présence du conteneur sur le réseau
}


def probe(kind: str, address: str, name: str = "") -> bool:
    try:
        if kind == "tcp":
            host, port = address.rsplit(":", 1)
            socket.create_connection((host, int(port)), timeout=3).close()
            return True
        if kind == "heartbeat":
            socket.gethostbyname(name)  # le DNS Compose ne résout que les conteneurs démarrés
            return True
        with urllib.request.urlopen(address, timeout=3) as response:
            if kind == "airflow":
                return json.load(response)["scheduler"]["status"] == "healthy"
            return response.status < 400
    except (OSError, ValueError, KeyError):
        return False


def service_metrics(targets):
    up = GaugeMetricFamily("ci_service_up", "1 si le composant répond.", labels=["component"])
    for name in targets:
        kind, address = TARGETS[name]
        up.add_metric([name], float(probe(kind, address, name)))
    yield up


def rows(dsn: str, query: str) -> list:
    """Une requête par connexion ; une table pas encore créée donne une liste vide."""
    import psycopg

    with psycopg.connect(dsn, autocommit=True, connect_timeout=3) as connection:
        try:
            return connection.execute(query).fetchall()
        except psycopg.errors.UndefinedTable:
            return []


def database_metrics(dsn: str):
    batches = GaugeMetricFamily("ci_ingestion_batches", "Lots d'import par statut.", labels=["source", "status"])
    for source, status, count in rows(dsn, "SELECT source, status, count(*) FROM ingestion.batches GROUP BY 1,2"):
        batches.add_metric([source, status], count)
    yield batches

    published = GaugeMetricFamily("ci_published_timestamp_seconds", "Dernière publication Gold.", labels=["source"])
    for source, epoch in rows(dsn, "SELECT source, extract(epoch FROM max(published_at)) "
                                   "FROM publish.published_batch GROUP BY 1"):
        published.add_metric([source], float(epoch))
    yield published

    runs = GaugeMetricFamily("ci_agent_runs", "Exécutions d'agents des 24 dernières heures.", labels=["kind", "status"])
    seconds = GaugeMetricFamily("ci_agent_run_seconds_avg", "Durée moyenne sur 24 h.", labels=["kind"])
    recent = "FROM agents.runs WHERE created_at > now() - interval '24 hours'"
    for kind, status, count in rows(dsn, f"SELECT kind, status, count(*) {recent} GROUP BY 1,2"):
        runs.add_metric([kind, status], count)
    for kind, average in rows(dsn, f"SELECT kind, extract(epoch FROM avg(finished_at - started_at)) {recent} "
                                   "AND finished_at IS NOT NULL AND started_at IS NOT NULL GROUP BY 1"):
        seconds.add_metric([kind], float(average))
    yield runs
    yield seconds

    rejects = GaugeMetricFamily("ci_kafka_rejected_events", "Rejets non résolus.", labels=["topic"])
    for topic, count in rows(dsn, "SELECT topic, count(*) FROM events.rejected_events "
                                  "WHERE resolved_at IS NULL GROUP BY 1"):
        rejects.add_metric([topic], count)
    yield rejects


def kafka_metrics(dsn: str, bootstrap: str):
    """Retard = fin de partition Kafka - progression T07 (conservée dans PostgreSQL, pas dans Kafka)."""
    from confluent_kafka import Consumer, TopicPartition

    sys.path.append(str(Path(__file__).resolve().parents[2] / "pipelines" / "kafka"))
    from consumer import DEFAULT_GROUP
    from events import SOURCES, topic_for

    done = {(t, p): n for g, t, p, n in rows(
        dsn, "SELECT consumer_group, topic, kafka_partition, next_offset FROM events.consumer_offsets")
        if g == DEFAULT_GROUP}
    lag = GaugeMetricFamily("ci_kafka_consumer_lag", "Messages non traités.", labels=["topic", "partition"])
    client = Consumer({"bootstrap.servers": bootstrap, "group.id": "ci-supervision", "enable.auto.commit": False})
    try:
        existing = client.list_topics(timeout=5).topics
        for topic in (topic_for(source) for source in SOURCES):
            if topic not in existing:
                continue
            for partition in existing[topic].partitions:
                low, high = client.get_watermark_offsets(TopicPartition(topic, partition), timeout=5)
                lag.add_metric([topic, str(partition)], max(0, high - max(low, done.get((topic, partition), 0))))
    finally:
        client.close()
    yield lag


def t26_metrics(directory: Path):
    """Contrat docs/contracts/monitoring-v1.md §7. Une valeur non calculée n'est jamais exposée comme 0."""
    status = GaugeMetricFamily("t26_monitoring_run_status", "1 sans alerte, 2 avec alerte.",
                               labels=["run", "source", "score_kind", "model_version", "data_origin"])
    alerts = GaugeMetricFamily("t26_alerts", "Alertes du dernier rapport.",
                               labels=["run", "severity", "rule_id", "source", "target_role"])
    drift = GaugeMetricFamily("t26_drift_value", "Mesure de dérive.", labels=["run", "target"])
    threshold = GaugeMetricFamily("t26_drift_threshold", "Seuil de dérive.", labels=["run", "target"])
    share = GaugeMetricFamily("t26_drift_global_share", "Part de colonnes dérivées.", labels=["run"])
    for path in sorted(directory.rglob("monitoring_summary.json")) if directory.is_dir() else []:
        run = path.parent.relative_to(directory).as_posix()
        try:
            summary = json.loads(path.read_text(encoding="utf-8"))
            listed = json.loads(path.with_name("monitoring_alerts.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            LOG.warning("Rapport T26 illisible : %s", run)
            continue
        current = (summary.get("batches") or {}).get("current") or {}
        labels = [str(summary.get(key) or current.get(key) or "inconnu")
                  for key in ("source", "score_kind", "model_version", "data_origin")]
        alert_list = listed.get("alerts") or []
        status.add_metric([run, *labels], 2 if alert_list else 1)
        counts = {}
        for alert in alert_list:
            key = tuple(str(alert.get(k)) for k in ("severity", "rule_id", "source", "target_role"))
            counts[key] = counts.get(key, 0) + 1
        for key, count in counts.items():
            alerts.add_metric([run, *key], count)
        section = summary.get("drift") or {}
        for target, column in (section.get("columns") or {}).items():
            if column.get("status") == "calcule" and column.get("measured_value") is not None:
                drift.add_metric([run, target], float(column["measured_value"]))
                if column.get("threshold") is not None:
                    threshold.add_metric([run, target], float(column["threshold"]))
        value = (section.get("global") or {}).get("share")
        if value is not None:
            share.add_metric([run], float(value))
    yield from (status, alerts, drift, threshold, share)


class Collector:
    def __init__(self, env=os.environ):
        self.env = env
        self.targets = [t.strip() for t in env.get("SUPERVISION_TARGETS", ",".join(TARGETS)).split(",") if t.strip()]
        unknown = set(self.targets) - set(TARGETS)
        if unknown:
            raise ValueError(f"SUPERVISION_TARGETS inconnus : {sorted(unknown)}")

    def collect(self):
        dsn = self.env.get("MONITOR_DSN")
        sections = [("services", lambda: service_metrics(self.targets)),
                    ("t26", lambda: t26_metrics(Path(self.env.get("T26_OUTPUT_DIR", "/data/t26"))))]
        if dsn and "postgres" in self.targets:
            sections.append(("database", lambda: database_metrics(dsn)))
            if "kafka" in self.targets:
                sections.append(("kafka", lambda: kafka_metrics(dsn, self.env.get("KAFKA_BOOTSTRAP_SERVERS", "kafka:29092"))))
        ok = GaugeMetricFamily("ci_exporter_section_ok", "0 si la collecte de la section a échoué.", labels=["section"])
        for name, produce in sections:
            try:
                families = list(produce())
            except Exception as exc:  # une section en panne ne masque pas les autres
                LOG.warning("Collecte %s impossible : %s", name, type(exc).__name__)
                ok.add_metric([name], 0)
                continue
            ok.add_metric([name], 1)
            yield from families
        yield ok

    def describe(self):
        return []


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    REGISTRY.register(Collector())
    start_http_server(int(os.getenv("EXPORTER_PORT", "9200")))
    while True:
        time.sleep(3600)
