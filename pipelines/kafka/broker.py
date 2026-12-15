"""Accès au broker : implémentation Kafka (confluent-kafka) et broker en mémoire pour les tests.

Les deux exposent la même interface, ce qui permet de tester producteur et consommateur sans Kafka.
"""

import os
import zlib
from dataclasses import dataclass


@dataclass
class Message:
    topic: str
    partition: int
    offset: int
    key: bytes
    value: bytes


class MemoryBroker:
    """Journal en mémoire : partitions ordonnées, décalages, partitionnement par clé."""

    def __init__(self, partitions=3):
        self.default_partitions = partitions
        self.topics = {}

    def ensure_topics(self, names, partitions=None):
        for name in names:
            self.topics.setdefault(name, [[] for _ in range(partitions or self.default_partitions)])

    def producer(self):
        return _MemoryProducer(self)

    def consumer(self, group_id):
        return _MemoryConsumer(self)

    def all_messages(self, topic):
        return [m for part in self.topics[topic] for m in part]


class _MemoryProducer:
    def __init__(self, broker):
        self.broker = broker

    def send(self, topic, key, value):
        log = self.broker.topics[topic]
        partition = zlib.crc32(key) % len(log)
        log[partition].append(Message(topic, partition, len(log[partition]), key, value))

    def flush(self):
        pass


class _MemoryConsumer:
    def __init__(self, broker):
        self.broker = broker
        self.positions = {}

    def partitions(self, topic):
        return list(range(len(self.broker.topics[topic])))

    def assign(self, positions):
        self.positions = dict(positions)

    def poll(self, max_messages, timeout):
        out = []
        for (topic, partition), position in sorted(self.positions.items()):
            log = self.broker.topics[topic][partition]
            while position < len(log) and len(out) < max_messages:
                out.append(log[position])
                position += 1
            self.positions[(topic, partition)] = position
        return out

    def close(self):
        pass


class KafkaBroker:
    """Broker Kafka réel. confluent-kafka est importé à l'usage pour que les tests n'en dépendent pas."""

    def __init__(self, bootstrap_servers=None):
        self.bootstrap = bootstrap_servers or os.getenv("KAFKA_BOOTSTRAP_SERVERS", "localhost:9092")

    def ensure_topics(self, names, partitions=3):
        from confluent_kafka.admin import AdminClient, NewTopic
        from confluent_kafka import KafkaError

        admin = AdminClient({"bootstrap.servers": self.bootstrap})
        futures = admin.create_topics([NewTopic(n, num_partitions=partitions, replication_factor=1) for n in names])
        for name, future in futures.items():
            try:
                future.result()
            except Exception as exc:  # le sujet existe déjà : situation normale
                if not (exc.args and getattr(exc.args[0], "code", lambda: None)() == KafkaError.TOPIC_ALREADY_EXISTS):
                    raise

    def producer(self):
        return _KafkaProducer(self.bootstrap)

    def consumer(self, group_id):
        return _KafkaConsumer(self.bootstrap, group_id)


class _KafkaProducer:
    def __init__(self, bootstrap):
        from confluent_kafka import Producer

        self.errors = []
        self.producer = Producer({
            "bootstrap.servers": bootstrap,
            "enable.idempotence": True,
            "acks": "all",
            "linger.ms": 20,
            "compression.type": "lz4",
        })

    def _delivered(self, error, message):
        if error is not None:
            self.errors.append(str(error))

    def send(self, topic, key, value):
        while True:
            try:
                self.producer.produce(topic, key=key, value=value, on_delivery=self._delivered)
                break
            except BufferError:  # file locale pleine : laisser partir les messages
                self.producer.poll(0.5)
        self.producer.poll(0)

    def flush(self):
        remaining = self.producer.flush(120)
        if remaining or self.errors:
            raise RuntimeError(f"Livraison Kafka incomplète : {remaining} en attente, erreurs : {self.errors[:3]}")


class _KafkaConsumer:
    def __init__(self, bootstrap, group_id):
        from confluent_kafka import Consumer

        self.consumer = Consumer({
            "bootstrap.servers": bootstrap,
            "group.id": group_id,
            "enable.auto.commit": False,   # la progression est conservée dans PostgreSQL, avec les effets
            "auto.offset.reset": "earliest",
        })

    def partitions(self, topic):
        metadata = self.consumer.list_topics(topic, timeout=15).topics[topic]
        if metadata.error is not None:
            raise RuntimeError(f"Sujet {topic} indisponible : {metadata.error}")
        return sorted(metadata.partitions)

    def assign(self, positions):
        from confluent_kafka import TopicPartition

        self.consumer.assign([TopicPartition(t, p, offset) for (t, p), offset in sorted(positions.items())])

    def poll(self, max_messages, timeout):
        out = []
        for message in self.consumer.consume(num_messages=max_messages, timeout=timeout):
            if message.error() is not None:
                raise RuntimeError(f"Erreur Kafka : {message.error()}")
            out.append(Message(message.topic(), message.partition(), message.offset(), message.key() or b"",
                               message.value() or b""))
        return out

    def close(self):
        self.consumer.close()
