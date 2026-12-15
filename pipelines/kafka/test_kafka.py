"""Tests de T07.

- Sans base : contrat de l'enveloppe, identité stable, ordre chronologique, vitesse, reprise du producteur.
- Avec PFA_TEST_DSN (PostgreSQL jetable : le test supprime le schéma `events`) : consommateur, arrêt puis
  reprise, répétitions, rejets, événements tardifs. Le broker est alors un MemoryBroker.
- Avec T07_KAFKA_INTEGRATION=1 en plus (broker Kafka démarré avec pipelines/kafka/compose.yaml) : le même
  scénario de bout en bout sur un vrai Kafka, dans des sujets jetables.

    PFA_TEST_DSN="host=localhost port=5432 dbname=postgres user=... password=..." \
        python -m unittest discover -s pipelines/kafka -v
"""

import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

import consumer
import db
import events
import producer
import source
from broker import KafkaBroker, MemoryBroker

DSN = os.getenv("PFA_TEST_DSN")
KAFKA = os.getenv("T07_KAFKA_INTEGRATION") == "1"


HERE = Path(__file__).resolve().parent


class Crash(Exception):
    """Panne simulée."""


# ---------------------------------------------------------------- fichiers Silver de test

def write_bank(directory, n=40, customers=6, shuffle=False):
    rows = [{
        "source": "bank", "data_origin": "observed", "is_simulated": False,
        "transaction_id": f"ttrs:abc:{i}", "source_row_number": i, "customer_id": f"bank:ttrs:{i % customers}",
        "transaction_date": date(2019, 1, 1) + timedelta(days=i % 10), "amount_raw": i * 100,
        "currency": None, "account_type_code": 1 + i % 2, "merchant_category_code": 1 + i % 37,
    } for i in range(1, n + 1)]
    if shuffle:
        random.Random(7).shuffle(rows)
    schema = pa.schema([
        ("source", pa.string()), ("data_origin", pa.string()), ("is_simulated", pa.bool_()),
        ("transaction_id", pa.string()), ("source_row_number", pa.int64()), ("customer_id", pa.string()),
        ("transaction_date", pa.date32()), ("amount_raw", pa.int64()), ("currency", pa.string()),
        ("account_type_code", pa.int16()), ("merchant_category_code", pa.int16())])
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), Path(directory) / "bank_transactions.parquet")


def write_kkbox_transactions(directory, with_identical_rows=True):
    base = {"source_system": "kkbox", "is_simulated": False, "payment_method_id": 41, "payment_plan_days": 30,
            "plan_list_price": 149.0, "actual_amount_paid": 149.0, "is_auto_renew": 1, "is_cancel": 0}
    rows = []
    for i in range(6):
        rows.append({**base, "msno": f"m{i % 3}", "transaction_date": datetime(2017, 3, 1 + i % 3),
                     "membership_expire_date": datetime(2017, 4, 1 + i % 3)})
    if with_identical_rows:  # deux lignes strictement identiques : deux événements distincts
        rows += [rows[0], rows[0]]
    pq.write_table(pa.Table.from_pylist(rows), Path(directory) / "transactions_clean.parquet")


def write_amex(directory):
    rows = [{"source": "amex", "is_synthetic": False, "customer_ID": f"c{i % 3}",
             "S_2": date(2018, 1 + i // 3, 15), "P_2": float("nan") if i == 0 else 0.5 + i,
             "D_39": None if i == 1 else i} for i in range(9)]
    pq.write_table(pa.Table.from_pylist(rows), Path(directory) / "statements.parquet")


def all_events(broker, topic):
    return [json.loads(m.value) for m in broker.all_messages(topic)]


# ---------------------------------------------------------------- contrat et lecture (sans base)

class EnvelopeTests(unittest.TestCase):
    def valid(self, **changes):
        envelope = {
            "event_id": events.stable_event_id("bank", "bank_transaction", "x"), "source": "bank",
            "customer_id": "bank:ttrs:1", "event_type": "bank_transaction", "event_time": "2019-01-01T00:00:00Z",
            "ingested_at": "2019-02-01T10:00:00Z", "schema_version": events.SCHEMA_VERSION, "origin": "replayed",
            "is_simulated": False, "payload": {"amount_raw": 1}}
        return {**envelope, **changes}

    def test_valid_envelope_passes(self):
        self.assertEqual(events.validate(self.valid(), "customer-events.bank")["source"], "bank")
        events.validate(self.valid(batch_id="bank-r1"))

    def test_each_violation_is_named(self):
        broken = {
            "missing_field": {k: v for k, v in self.valid().items() if k != "event_time"},
            "unknown_field": self.valid(extra=1),
            "schema_version": self.valid(schema_version="events-9"),
            "bad_event_id": self.valid(event_id="123"),
            "unknown_source": self.valid(source="crm", customer_id="crm:1"),
            "customer_scope": self.valid(customer_id="ttrs:1"),
            "bad_time": self.valid(event_time="2019-01-01"),
            "bad_origin": self.valid(origin="observed"),
            "simulation_flag": self.valid(origin="synthetic", is_simulated=False),
            "bad_type": self.valid(payload=[1]),
            "bad_batch_id": self.valid(batch_id="a b"),
        }
        for rule, envelope in broken.items():
            with self.assertRaises(events.InvalidEvent, msg=rule) as caught:
                events.validate(envelope)
            self.assertEqual(caught.exception.rule, rule)
        with self.assertRaises(events.InvalidEvent) as caught:
            events.validate(self.valid(), "customer-events.kkbox")
        self.assertEqual(caught.exception.rule, "source_topic_mismatch")
        for raw, rule in ((b"\xff\xfe", "not_json"), (b"{oops", "not_json")):
            with self.assertRaises(events.InvalidEvent) as caught:
                events.decode(raw)
            self.assertEqual(caught.exception.rule, rule)
        with self.assertRaises(events.InvalidEvent) as caught:
            events.validate([1, 2])
        self.assertEqual(caught.exception.rule, "not_an_object")

    def test_event_time_is_utc_text(self):
        self.assertEqual(events.event_time_text(date(2019, 3, 5)), "2019-03-05T00:00:00Z")
        self.assertEqual(events.event_time_text(datetime(2019, 3, 5, 7, 8, 9)), "2019-03-05T07:08:09Z")
        with self.assertRaises(TypeError):
            events.event_time_text("2019-03-05")


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def stream(self, spec_key=("bank", "transactions"), **kwargs):
        spec = events.EVENT_SPECS[spec_key]
        return [e for _, _, e in source.iter_events(self.tmp / spec.file_name, spec,
                                                    ingested_at="2020-01-01T00:00:00Z", **kwargs)]

    def test_events_are_chronological_and_complete(self):
        write_bank(self.tmp)
        got = self.stream(window_days=3)
        self.assertEqual(len(got), 40)
        times = [e["event_time"] for e in got]
        self.assertEqual(times, sorted(times))
        self.assertEqual({e["origin"] for e in got}, {"replayed"})
        self.assertEqual({e["is_simulated"] for e in got}, {False})
        self.assertTrue(all(e["customer_id"].startswith("bank:ttrs:") for e in got))
        self.assertNotIn("transaction_id", got[0]["payload"])
        self.assertEqual(set(got[0]["payload"]), {"source_row_number", "amount_raw", "currency",
                                                  "account_type_code", "merchant_category_code"})

    def test_same_events_whatever_the_row_order_and_window(self):
        write_bank(self.tmp)
        reference = self.stream(window_days=7)
        write_bank(self.tmp, shuffle=True)
        self.assertEqual(self.stream(window_days=7), reference)
        self.assertEqual(self.stream(window_days=2), reference)  # la fenêtre ne change ni l'ordre ni les identifiants

    def test_event_ids_are_stable_and_unique(self):
        write_bank(self.tmp)
        ids = [e["event_id"] for e in self.stream()]
        self.assertEqual(len(set(ids)), 40)
        self.assertEqual(ids, [e["event_id"] for e in self.stream()])
        self.assertIn(events.stable_event_id("bank", "bank_transaction", "ttrs:abc:1"), ids)

    def test_date_range_is_inclusive(self):
        write_bank(self.tmp)
        got = self.stream(date_from=date(2019, 1, 3), date_to=date(2019, 1, 5))
        self.assertEqual({e["event_time"][:10] for e in got}, {"2019-01-03", "2019-01-04", "2019-01-05"})
        self.assertEqual(len(got), 12)

    def test_keyless_table_keeps_identical_rows_as_distinct_events(self):
        write_kkbox_transactions(self.tmp)
        got = self.stream(("kkbox", "transactions"))
        self.assertEqual(len(got), 8)
        self.assertEqual(len({e["event_id"] for e in got}), 8)
        self.assertEqual({e["event_type"] for e in got}, {"payment"})
        self.assertEqual(got[0]["customer_id"][:6], "kkbox:")
        self.assertEqual(got[0]["payload"]["membership_expire_date"][:4], "2017")
        # Rejouer donne les mêmes identifiants.
        self.assertEqual([e["event_id"] for e in got],
                         [e["event_id"] for e in self.stream(("kkbox", "transactions"))])

    def test_nan_and_null_become_json_null(self):
        write_amex(self.tmp)
        got = self.stream(("amex", "statements"))
        payloads = {e["customer_id"] + e["event_time"]: e["payload"] for e in got}
        self.assertIsNone(payloads["amex:c02018-01-15T00:00:00Z"]["P_2"])
        self.assertIsNone(payloads["amex:c12018-01-15T00:00:00Z"]["D_39"])
        for e in got:
            json.loads(events.dumps(e))  # sérialisable en JSON strict (allow_nan=False)
        self.assertTrue(all(isinstance(e["payload"]["P_2"], (float, type(None))) for e in got))
        self.assertFalse(any(isinstance(v, float) and math.isnan(v) for e in got for v in e["payload"].values()))

    def test_telco_has_no_replay(self):
        with self.assertRaisesRegex(ValueError, "Telco"):
            source.event_spec("telco", "customers")

    def test_speed_paces_event_time(self):
        write_bank(self.tmp)
        now, slept = [0.0], []

        def sleep(seconds):
            slept.append(seconds)
            now[0] += seconds

        broker = MemoryBroker()
        sent = producer.replay(broker, "bank", "transactions", self.tmp, date_to=date(2019, 1, 3), speed=86400,
                               sleep=sleep, clock=lambda: now[0], log=lambda *_: None)
        self.assertEqual(sent, 12)
        self.assertAlmostEqual(sum(slept), 2.0)  # 3 jours d'événements à un jour par seconde
        slept.clear()
        producer.replay(MemoryBroker(), "bank", "transactions", self.tmp, speed=0, sleep=sleep,
                        log=lambda *_: None)
        self.assertEqual(slept, [])

    def test_customer_events_keep_their_order_in_a_partition(self):
        write_bank(self.tmp)
        broker = MemoryBroker(partitions=3)
        producer.replay(broker, "bank", "transactions", self.tmp, log=lambda *_: None)
        by_customer = {}
        for partition in broker.topics["customer-events.bank"]:
            for message in partition:
                by_customer.setdefault(message.key, set()).add(message.partition)
        self.assertTrue(all(len(p) == 1 for p in by_customer.values()))  # un client = une partition
        for partition in broker.topics["customer-events.bank"]:
            last = {}
            for message in partition:
                envelope = json.loads(message.value)
                self.assertGreaterEqual(envelope["event_time"], last.get(message.key, ""))
                last[message.key] = envelope["event_time"]

    def test_producer_resumes_from_checkpoint(self):
        write_bank(self.tmp)
        checkpoint = self.tmp / "replay.json"
        broker = MemoryBroker()
        kwargs = dict(checkpoint=checkpoint, checkpoint_every=10, window_days=3, log=lambda *_: None)

        def crash(sent):
            if sent == 25:
                raise Crash

        with self.assertRaises(Crash):
            producer.replay(broker, "bank", "transactions", self.tmp, hook=crash, **kwargs)
        self.assertEqual(json.loads(checkpoint.read_text())["sent"], 20)
        sent = producer.replay(broker, "bank", "transactions", self.tmp, **kwargs)
        self.assertEqual(sent, 20)  # repart de la position 20, relit les 5 événements envoyés sans être confirmés
        messages = all_events(broker, "customer-events.bank")
        self.assertEqual(len(messages), 45)
        self.assertEqual(len({m["event_id"] for m in messages}), 40)  # aucun événement manquant
        again = producer.replay(broker, "bank", "transactions", self.tmp, **kwargs)
        self.assertEqual(again, 0)  # rejeu terminé : rien n'est renvoyé

    def test_checkpoint_of_another_replay_is_refused(self):
        write_bank(self.tmp)
        checkpoint = self.tmp / "replay.json"
        producer.replay(MemoryBroker(), "bank", "transactions", self.tmp, checkpoint=checkpoint, max_events=5,
                        log=lambda *_: None)
        with self.assertRaisesRegex(ValueError, "autre rejeu"):
            producer.replay(MemoryBroker(), "bank", "transactions", self.tmp, checkpoint=checkpoint,
                            date_to=date(2019, 1, 2), log=lambda *_: None)
        producer.replay(MemoryBroker(), "bank", "transactions", self.tmp, checkpoint=checkpoint,
                        date_to=date(2019, 1, 2), restart=True, log=lambda *_: None)

    def test_max_events_then_continue(self):
        write_bank(self.tmp)
        checkpoint = self.tmp / "replay.json"
        broker = MemoryBroker()
        first = producer.replay(broker, "bank", "transactions", self.tmp, checkpoint=checkpoint, max_events=15,
                                checkpoint_every=100, log=lambda *_: None)
        second = producer.replay(broker, "bank", "transactions", self.tmp, checkpoint=checkpoint,
                                 checkpoint_every=100, log=lambda *_: None)
        self.assertEqual((first, second), (15, 25))
        self.assertEqual(len({m["event_id"] for m in all_events(broker, "customer-events.bank")}), 40)


class KafkaClientConfigTests(unittest.TestCase):
    """Sans broker : librdkafka accepte la configuration et l'interface d'assignation (aucune connexion exigée)."""

    def test_consumer_client_builds_assigns_and_polls(self):
        try:
            import confluent_kafka  # noqa: F401
        except ImportError:
            self.skipTest("confluent-kafka non installé")
        client = KafkaBroker("127.0.0.1:1").consumer("config-test")
        client.assign({("customer-events.bank", 0): 0, ("customer-events.bank", 1): 12})
        self.assertEqual(client.poll(10, 0.2), [])
        client.close()
        KafkaBroker("127.0.0.1:1").producer()


# ---------------------------------------------------------------- consommateur (PostgreSQL)

class ConsumerScenarios:
    """Scénarios communs au broker en mémoire et au vrai Kafka."""

    def make_broker(self):
        raise NotImplementedError

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.conn = db.connect(DSN)
        self.addCleanup(self.conn.close)
        self.conn.execute("DROP SCHEMA IF EXISTS events CASCADE")
        db.apply_schema(self.conn)
        self.broker = self.make_broker()
        self.topic = events.topic_for("bank")
        self.group = f"test-{uuid.uuid4().hex[:8]}"

    def replay(self, **kwargs):
        return producer.replay(self.broker, "bank", "transactions", self.tmp, log=lambda *_: None, **kwargs)

    def consume(self, **kwargs):
        options = dict(group=self.group, idle_timeout=self.idle, log=lambda *_: None)
        return consumer.run_consumer(self.conn, self.broker, [self.topic], **{**options, **kwargs})

    def one(self, query, *params):
        return self.conn.execute(query, params).fetchone()[0]

    def test_replay_then_consume_stores_every_event_once(self):
        write_bank(self.tmp)
        self.replay(batch_id="bank-r1")
        stats = self.consume()
        self.assertEqual((stats.stored, stats.duplicates, stats.rejected), (40, 0, 0))
        self.assertEqual(self.one("SELECT count(*) FROM events.customer_events"), 40)
        row = self.conn.execute("SELECT source, origin, is_simulated, batch_id, schema_version, "
                                "payload->>'amount_raw' FROM events.customer_events WHERE customer_id = 'bank:ttrs:1' "
                                "ORDER BY event_time LIMIT 1").fetchone()
        self.assertEqual(row[:5], ("bank", "replayed", False, "bank-r1", events.SCHEMA_VERSION))
        self.assertEqual(self.one("SELECT sum(next_offset) FROM events.consumer_offsets"), 40)

    def test_same_event_delivered_twice_has_one_effect(self):
        write_bank(self.tmp)
        self.replay()
        self.replay()  # producteur relancé depuis le début : 80 messages pour 40 événements
        self.assertEqual(len(self.broker_messages()), 80)
        stats = self.consume()
        self.assertEqual((stats.stored, stats.duplicates), (40, 40))
        self.assertEqual(self.one("SELECT count(*) FROM events.customer_events"), 40)
        self.assertEqual(self.one("SELECT sum(duplicates) FROM events.consumer_offsets"), 40)

    def test_consumer_stop_and_resume_loses_and_duplicates_nothing(self):
        write_bank(self.tmp)
        self.replay()
        count = {"n": 0}

        def crash_midway(_message):
            count["n"] += 1
            if count["n"] == 17:
                raise Crash

        with self.assertRaises(Crash):
            self.consume(batch_size=8, hook=crash_midway)
        committed = self.one("SELECT count(*) FROM events.customer_events")
        self.assertEqual(committed, 16)  # deux lots complets ; le lot interrompu est annulé en entier
        self.assertEqual(self.one("SELECT coalesce(sum(next_offset), 0) FROM events.consumer_offsets"), committed)

        stats = self.consume(batch_size=8)  # reprise : repart de la progression conservée
        self.assertEqual(stats.stored, 24)
        self.assertEqual(self.one("SELECT count(*) FROM events.customer_events"), 40)
        self.assertEqual(self.one("SELECT count(DISTINCT event_id) FROM events.customer_events"), 40)
        self.assertEqual(self.one("SELECT sum(duplicates) FROM events.consumer_offsets"), 0)
        self.assertEqual(self.consume().read, 0)  # rien de plus à lire

    def test_invalid_messages_are_rejected_without_stopping_consumption(self):
        write_bank(self.tmp, n=10)
        self.replay()
        producer_client = self.broker.producer()
        good = json.loads(self.broker_messages()[0].value)
        bad_version = {**good, "event_id": str(uuid.uuid4()), "schema_version": "events-9"}
        wrong_scope = {**good, "event_id": str(uuid.uuid4()), "customer_id": "ttrs:12"}
        for raw in (b"pas du json", events.dumps(bad_version).encode(), events.dumps(wrong_scope).encode()):
            producer_client.send(self.topic, b"k", raw)
        producer.replay(self.broker, "bank", "transactions", self.tmp, date_to=date(2019, 1, 1),
                        log=lambda *_: None)  # événements valides envoyés après les invalides
        producer_client.flush()
        stats = self.consume()
        self.assertEqual(stats.rejected, 3)
        self.assertEqual(self.one("SELECT count(*) FROM events.customer_events"), 10)
        rules = sorted(r[0] for r in self.conn.execute("SELECT rule FROM events.rejected_events"))
        self.assertEqual(rules, ["customer_scope", "not_json", "schema_version"])
        raw = bytes(self.one("SELECT raw_value FROM events.rejected_events WHERE rule = 'not_json'"))
        self.assertEqual(raw, b"pas du json")  # message d'origine conservé tel quel
        self.assertEqual(self.one("SELECT count(*) FROM events.rejected_events WHERE resolved_at IS NULL"), 3)
        # Relancer le consommateur ne rejette pas deux fois les mêmes messages.
        self.assertEqual(self.consume().rejected, 0)
        self.assertEqual(self.one("SELECT count(*) FROM events.rejected_events"), 3)

    def test_rejected_event_can_be_repaired_and_stays_traceable(self):
        write_bank(self.tmp, n=4)
        self.replay()
        good = json.loads(self.broker_messages()[0].value)
        broken = {**good, "event_id": str(uuid.uuid4()), "event_time": "2019-01-01"}
        self.broker.producer().send(self.topic, b"k", events.dumps(broken).encode())
        self.consume()
        reject_id = self.one("SELECT reject_id FROM events.rejected_events")
        self.assertEqual(consumer.retry_rejects(self.conn), (0, 1))  # le contrat n'a pas changé : toujours invalide
        consumer.repair_reject(self.conn, reject_id, {**broken, "event_time": "2019-01-01T00:00:00Z"})
        row = self.conn.execute("SELECT resolution, resolved_at IS NOT NULL FROM events.rejected_events").fetchone()
        self.assertEqual(row, ("repaired", True))
        self.assertEqual(self.one("SELECT repaired_from FROM events.customer_events WHERE event_id = %s",
                                  broken["event_id"]), reject_id)
        with self.assertRaisesRegex(ValueError, "déjà résolu"):
            consumer.repair_reject(self.conn, reject_id, broken)
        with self.assertRaisesRegex(ValueError, "introuvable"):
            consumer.repair_reject(self.conn, reject_id + 1000, broken)

    def test_late_events_are_kept_and_flagged(self):
        write_bank(self.tmp, n=5)
        self.replay()
        producer_client = self.broker.producer()
        recent = {**json.loads(self.broker_messages()[0].value), "event_id": str(uuid.uuid4()),
                  "event_time": "2019-06-01T00:00:00Z"}
        old = {**recent, "event_id": str(uuid.uuid4()), "event_time": "2019-03-01T00:00:00Z"}
        near = {**recent, "event_id": str(uuid.uuid4()), "event_time": "2019-05-31T12:00:00Z"}
        for envelope in (recent, old, near):
            producer_client.send(self.topic, b"same-key", events.dumps(envelope).encode())
        stats = self.consume()
        self.assertEqual((stats.stored, stats.late), (8, 1))
        flags = dict(self.conn.execute("SELECT event_id::text, is_late FROM events.customer_events "
                                       "WHERE event_time >= '2019-03-01'").fetchall())
        self.assertEqual(flags, {recent["event_id"]: False, old["event_id"]: True, near["event_id"]: False})
        self.assertEqual(self.one("SELECT max(max_event_time) = '2019-06-01T00:00:00Z' FROM events.watermarks"), True)

    def test_source_topic_isolation(self):
        write_bank(self.tmp, n=3)
        self.replay()
        good = json.loads(self.broker_messages()[0].value)
        stray = {**good, "event_id": str(uuid.uuid4()), "source": "kkbox", "customer_id": "kkbox:abc"}
        self.broker.producer().send(self.topic, b"k", events.dumps(stray).encode())
        self.consume()
        self.assertEqual(self.one("SELECT rule FROM events.rejected_events"), "source_topic_mismatch")
        self.assertEqual(self.one("SELECT count(*) FROM events.customer_events WHERE source <> 'bank'"), 0)

    def test_replayed_events_are_identifiable(self):
        write_bank(self.tmp, n=5)
        self.replay()
        self.consume()
        self.assertEqual(self.one("SELECT count(*) FROM events.customer_events "
                                  "WHERE origin = 'replayed' AND NOT is_simulated"), 5)

    def test_producer_crash_and_resume_end_to_end(self):
        write_bank(self.tmp)
        checkpoint = self.tmp / "replay.json"
        kwargs = dict(checkpoint=checkpoint, checkpoint_every=10)

        def crash(sent):
            if sent == 25:
                raise Crash

        with self.assertRaises(Crash):
            self.replay(hook=crash, **kwargs)
        self.consume()  # le consommateur travaille pendant que le producteur est arrêté
        self.replay(**kwargs)
        stats = self.consume()
        self.assertEqual(self.one("SELECT count(*) FROM events.customer_events"), 40)
        self.assertEqual(self.one("SELECT sum(duplicates) FROM events.consumer_offsets"), 5)
        self.assertEqual(stats.duplicates, 5)


@unittest.skipUnless(DSN, "PFA_TEST_DSN non défini : tests PostgreSQL ignorés")
class MemoryBrokerConsumerTests(ConsumerScenarios, unittest.TestCase):
    idle = 0

    def make_broker(self):
        return MemoryBroker(partitions=3)

    def broker_messages(self):
        return self.broker.all_messages(self.topic)

    def test_cli_rejects_retry_and_repair(self):
        write_bank(self.tmp, n=3)
        self.replay()
        good = json.loads(self.broker_messages()[0].value)
        broken = {**good, "event_id": str(uuid.uuid4()), "event_time": "hier"}
        self.broker.producer().send(self.topic, b"k", events.dumps(broken).encode())
        self.consume()
        env = {**os.environ, "POSTGRES_DSN": DSN}

        def run(*args):
            return subprocess.run([sys.executable, str(HERE / "consumer.py"), *args], capture_output=True,
                                  text=True, env=env, cwd=HERE)

        listing = run("rejects")
        self.assertIn("bad_time", listing.stdout)
        self.assertIn("1 rejet(s) affiché(s)", listing.stdout)
        self.assertIn("0 rejet(s) repris, 1 toujours invalide(s)", run("retry-rejects").stdout)
        fixed = self.tmp / "fixed.json"
        fixed.write_text(json.dumps({**broken, "event_time": "2019-01-02T00:00:00Z"}), encoding="utf-8")
        reject_id = self.one("SELECT reject_id FROM events.rejected_events")
        done = run("repair", str(reject_id), str(fixed))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("0 rejet(s) affiché(s)", run("rejects").stdout)
        self.assertIn("(repaired)", run("rejects", "--all").stdout)
        self.assertEqual(run("repair", str(reject_id), str(fixed)).returncode, 1)

    def test_consumer_reads_only_assigned_topics(self):
        write_bank(self.tmp, n=5)
        self.replay()
        self.broker.ensure_topics(["customer-events.kkbox"])
        stats = consumer.run_consumer(self.conn, self.broker, ["customer-events.kkbox"], group=self.group,
                                      idle_timeout=0, log=lambda *_: None)
        self.assertEqual(stats.read, 0)


@unittest.skipUnless(DSN and KAFKA, "T07_KAFKA_INTEGRATION=1 et PFA_TEST_DSN requis (broker Kafka démarré)")
class KafkaConsumerTests(ConsumerScenarios, unittest.TestCase):
    """Mêmes scénarios sur un vrai broker, dans des sujets propres à l'exécution."""

    idle = 8

    def make_broker(self):
        self.prefix = f"t07-{uuid.uuid4().hex[:8]}"
        self._previous = events.TOPIC_PREFIX
        events.TOPIC_PREFIX = self.prefix
        self.addCleanup(setattr, events, "TOPIC_PREFIX", self._previous)
        broker = KafkaBroker()
        self.addCleanup(self.delete_topics, broker)
        return broker

    def delete_topics(self, broker):
        from confluent_kafka.admin import AdminClient

        admin = AdminClient({"bootstrap.servers": broker.bootstrap})
        for future in admin.delete_topics([events.topic_for(s) for s in events.SOURCES]).values():
            try:
                future.result()
            except Exception:
                pass

    def broker_messages(self):
        client = self.broker.consumer(f"peek-{uuid.uuid4().hex[:6]}")
        client.assign({(self.topic, p): 0 for p in client.partitions(self.topic)})
        out, empty = [], 0
        while empty < 3:
            batch = client.poll(500, 2.0)
            out += batch
            empty = 0 if batch else empty + 1
        client.close()
        return out


if __name__ == "__main__":
    unittest.main()
