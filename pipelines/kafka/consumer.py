"""Consommateur des événements : écrit dans events.customer_events, conserve sa progression, isole les rejets.

Garanties :
- les effets d'un lot de messages et la progression (décalages) sont validés dans la même transaction PostgreSQL :
  un arrêt à n'importe quel moment puis une reprise ne perdent ni ne doublent aucun événement ;
- un `event_id` reçu plusieurs fois n'a qu'un seul effet (clé primaire) ; les répétitions sont comptées ;
- un message invalide est placé dans events.rejected_events avec son motif, sans interrompre la consommation ;
- un événement tardif est conservé et marqué `is_late`, jamais écarté.
"""

import argparse
import json
import signal
import sys
import time
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from psycopg import Error as PgError
from psycopg.types.json import Jsonb

import db
from broker import KafkaBroker
from events import SOURCES, InvalidEvent, decode, parse_event_time, topic_for, validate

DEFAULT_GROUP = "customer-events-sink"


@dataclass
class Stats:
    read: int = 0
    stored: int = 0
    duplicates: int = 0
    rejected: int = 0
    late: int = 0
    skipped: int = 0   # déjà traités selon la progression conservée

    def add(self, other):
        for name in self.__dataclass_fields__:
            setattr(self, name, getattr(self, name) + getattr(other, name))


class Watermarks:
    """Plus grand event_time vu par partition ; un événement plus ancien que lui (moins la tolérance) est tardif.

    La mesure se fait par partition, là où l'ordre d'arrivée est celui du rejeu : l'avance d'une partition sur
    une autre ne rend pas tardifs les événements de la plus lente.
    """

    def __init__(self, conn, tolerance):
        self.tolerance = tolerance
        self.values = {(t, p): m for t, p, m in conn.execute(
            "SELECT topic, kafka_partition, max_event_time FROM events.watermarks")}
        self.changed = set()

    def observe(self, topic, partition, event_time):
        """Retourne True si l'événement est tardif, puis avance le repère."""
        key = (topic, partition)
        current = self.values.get(key)
        late = current is not None and event_time < current - self.tolerance
        if current is None or event_time > current:
            self.values[key] = event_time
            self.changed.add(key)
        return late

    def save(self, conn):
        for topic, partition in sorted(self.changed):
            conn.execute(
                "INSERT INTO events.watermarks (topic, kafka_partition, max_event_time) VALUES (%s, %s, %s) "
                "ON CONFLICT (topic, kafka_partition) DO UPDATE SET "
                "max_event_time = GREATEST(events.watermarks.max_event_time, EXCLUDED.max_event_time)",
                (topic, partition, self.values[(topic, partition)]))


def _store_event(conn, envelope, topic, partition, offset, is_late, repaired_from=None):
    """Insère l'événement ; retourne False s'il existait déjà (même event_id)."""
    return conn.execute(
        "INSERT INTO events.customer_events (event_id, source, customer_id, event_type, event_time, ingested_at, "
        "schema_version, origin, is_simulated, is_late, batch_id, payload, topic, kafka_partition, kafka_offset, "
        "repaired_from) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT (event_id) DO NOTHING",
        (envelope["event_id"], envelope["source"], envelope["customer_id"], envelope["event_type"],
         envelope["event_time"], envelope["ingested_at"], envelope["schema_version"], envelope["origin"],
         envelope["is_simulated"], is_late, envelope.get("batch_id"), Jsonb(envelope["payload"]), topic,
         partition, offset, repaired_from),
    ).rowcount == 1


def stored_positions(conn, group):
    return {(t, p): n for t, p, n in conn.execute(
        "SELECT topic, kafka_partition, next_offset FROM events.consumer_offsets WHERE consumer_group = %s", (group,))}


def process_batch(conn, group, messages, lateness=timedelta(days=1), hook=None):
    """Traite des messages dans une seule transaction (effets + progression)."""
    stats = Stats()
    with conn.transaction():
        done = stored_positions(conn, group)
        marks = Watermarks(conn, lateness)
        progress, repeats = {}, {}
        for message in messages:
            key = (message.topic, message.partition)
            if message.offset < done.get(key, 0):
                stats.skipped += 1
                continue
            stats.read += 1
            progress[key] = max(progress.get(key, 0), message.offset + 1)
            try:
                envelope = validate(decode(message.value), message.topic)
            except InvalidEvent as exc:
                conn.execute(
                    "INSERT INTO events.rejected_events (topic, kafka_partition, kafka_offset, rule, detail, raw_value) "
                    "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (topic, kafka_partition, kafka_offset) DO NOTHING",
                    (message.topic, message.partition, message.offset, exc.rule, str(exc), message.value))
                stats.rejected += 1
                continue
            when = parse_event_time(envelope["event_time"])
            exists = conn.execute("SELECT 1 FROM events.customer_events WHERE event_id = %s",
                                  (envelope["event_id"],)).fetchone()
            if exists:
                stats.duplicates += 1
                repeats[key] = repeats.get(key, 0) + 1
                continue
            late = marks.observe(message.topic, message.partition, when)
            _store_event(conn, envelope, message.topic, message.partition, message.offset, late)
            stats.stored += 1
            stats.late += late
            if hook:
                hook(message)
        for (topic, partition), next_offset in sorted(progress.items()):
            conn.execute(
                "INSERT INTO events.consumer_offsets (consumer_group, topic, kafka_partition, next_offset, duplicates) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT (consumer_group, topic, kafka_partition) DO UPDATE SET "
                "next_offset = GREATEST(events.consumer_offsets.next_offset, EXCLUDED.next_offset), "
                "duplicates = events.consumer_offsets.duplicates + EXCLUDED.duplicates, updated_at = now()",
                (group, topic, partition, next_offset, repeats.get((topic, partition), 0)))
        marks.save(conn)
    return stats


def run_consumer(conn, broker, topics, group=DEFAULT_GROUP, batch_size=500, poll_timeout=1.0, idle_timeout=10.0,
                 max_messages=None, lateness=timedelta(days=1), stop=lambda: False, hook=None,
                 clock=time.monotonic, log=print):
    """Lit les sujets depuis la progression conservée. S'arrête après `idle_timeout` secondes sans message
    (None : continue jusqu'à `stop()`), ou après `max_messages` messages lus."""
    client = broker.consumer(group)
    total = Stats()
    try:
        done = stored_positions(conn, group)
        positions = {(t, p): done.get((t, p), 0) for t in topics for p in client.partitions(t)}
        client.assign(positions)
        idle_since = clock()
        while not stop():
            wanted = batch_size if max_messages is None else min(batch_size, max_messages - total.read)
            if wanted <= 0:
                break
            messages = client.poll(wanted, poll_timeout)
            if not messages:
                if idle_timeout is not None and clock() - idle_since >= idle_timeout:
                    break
                continue
            idle_since = clock()
            stats = process_batch(conn, group, messages, lateness, hook)
            total.add(stats)
            log(f"{total.read} lus, {total.stored} enregistrés, {total.duplicates} répétés, "
                f"{total.rejected} rejetés, {total.late} tardifs")
    finally:
        client.close()
    return total


# ---------------------------------------------------------------- reprise des rejets

def retry_rejects(conn, lateness=timedelta(days=1)):
    """Revalide les rejets non résolus avec le contrat actuel. Retourne (repris, toujours invalides)."""
    reprocessed = still_invalid = 0
    with conn.transaction():
        marks = Watermarks(conn, lateness)
        rows = conn.execute("SELECT reject_id, topic, kafka_partition, kafka_offset, raw_value FROM "
                            "events.rejected_events WHERE resolved_at IS NULL ORDER BY reject_id").fetchall()
        for reject_id, topic, partition, offset, raw in rows:
            try:
                envelope = validate(decode(bytes(raw)), topic)
            except InvalidEvent:
                still_invalid += 1
                continue
            late = marks.observe(topic, partition, parse_event_time(envelope["event_time"]))
            _store_event(conn, envelope, topic, partition, offset, late, repaired_from=reject_id)
            conn.execute("UPDATE events.rejected_events SET resolved_at = now(), resolution = 'reprocessed' "
                         "WHERE reject_id = %s", (reject_id,))
            reprocessed += 1
        marks.save(conn)
    return reprocessed, still_invalid


def repair_reject(conn, reject_id, corrected, lateness=timedelta(days=1)):
    """Enregistre l'enveloppe corrigée d'un rejet ; le rejet est marqué résolu et reste consultable."""
    with conn.transaction():
        row = conn.execute("SELECT topic, kafka_partition, kafka_offset, resolved_at FROM events.rejected_events "
                           "WHERE reject_id = %s FOR UPDATE", (reject_id,)).fetchone()
        if row is None:
            raise ValueError(f"Rejet {reject_id} introuvable.")
        if row[3] is not None:
            raise ValueError(f"Rejet {reject_id} déjà résolu.")
        envelope = validate(corrected, row[0])
        marks = Watermarks(conn, lateness)
        late = marks.observe(row[0], row[1], parse_event_time(envelope["event_time"]))
        if not _store_event(conn, envelope, row[0], row[1], row[2], late, repaired_from=reject_id):
            raise ValueError("Un événement avec cet event_id existe déjà.")
        marks.save(conn)
        conn.execute("UPDATE events.rejected_events SET resolved_at = now(), resolution = 'repaired' "
                     "WHERE reject_id = %s", (reject_id,))


# ---------------------------------------------------------------- ligne de commande

def cmd_consume(args):
    stop = {"now": False}

    def handler(*_):
        stop["now"] = True

    signal.signal(signal.SIGINT, handler)
    signal.signal(signal.SIGTERM, handler)
    conn = db.connect()
    db.apply_schema(conn)
    broker = KafkaBroker(args.bootstrap_servers)
    topics = [topic_for(s) for s in (args.sources or SOURCES)]
    broker.ensure_topics(topics)
    idle = None if args.follow else args.idle_timeout
    stats = run_consumer(conn, broker, topics, args.group, args.batch_size, idle_timeout=idle,
                         max_messages=args.max_messages, lateness=timedelta(days=args.lateness_days),
                         stop=lambda: stop["now"])
    print(f"Terminé : {stats.read} lus, {stats.stored} enregistrés, {stats.duplicates} répétés, "
          f"{stats.rejected} rejetés, {stats.late} tardifs.")


def cmd_rejects(args):
    conn = db.connect()
    db.apply_schema(conn)
    rows = conn.execute(
        "SELECT reject_id, topic, kafka_partition, kafka_offset, rule, detail, resolution FROM events.rejected_events "
        "WHERE (%s OR resolved_at IS NULL) ORDER BY reject_id LIMIT %s", (args.all, args.limit)).fetchall()
    for r in rows:
        print(f"#{r[0]} {r[1]}[{r[2]}]@{r[3]} {r[4]} : {r[5]}" + (f"  ({r[6]})" if r[6] else ""))
    print(f"{len(rows)} rejet(s) affiché(s).")


def cmd_retry(args):
    conn = db.connect()
    db.apply_schema(conn)
    reprocessed, still = retry_rejects(conn, timedelta(days=args.lateness_days))
    print(f"{reprocessed} rejet(s) repris, {still} toujours invalide(s).")


def cmd_repair(args):
    conn = db.connect()
    db.apply_schema(conn)
    corrected = json.loads(args.file.read_text(encoding="utf-8"))
    repair_reject(conn, args.reject_id, corrected, timedelta(days=args.lateness_days))
    print(f"Rejet {args.reject_id} corrigé et enregistré.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    consume = commands.add_parser("consume", help="Consommer les sujets et écrire dans PostgreSQL")
    consume.add_argument("--sources", nargs="+", choices=SOURCES, help="Sources à lire (défaut : toutes)")
    consume.add_argument("--group", default=DEFAULT_GROUP)
    consume.add_argument("--bootstrap-servers")
    consume.add_argument("--batch-size", type=int, default=500)
    consume.add_argument("--idle-timeout", type=float, default=10.0,
                         help="Secondes sans message avant l'arrêt (défaut 10)")
    consume.add_argument("--follow", action="store_true", help="Continuer jusqu'à Ctrl+C")
    consume.add_argument("--max-messages", type=int)
    consume.add_argument("--lateness-days", type=float, default=1.0)
    rejects = commands.add_parser("rejects", help="Lister les rejets")
    rejects.add_argument("--all", action="store_true", help="Inclure les rejets résolus")
    rejects.add_argument("--limit", type=int, default=20)
    retry = commands.add_parser("retry-rejects", help="Revalider les rejets avec le contrat actuel")
    retry.add_argument("--lateness-days", type=float, default=1.0)
    repair = commands.add_parser("repair", help="Enregistrer l'enveloppe corrigée d'un rejet")
    repair.add_argument("reject_id", type=int)
    repair.add_argument("file", type=Path, help="Fichier JSON contenant l'enveloppe corrigée")
    repair.add_argument("--lateness-days", type=float, default=1.0)
    args = parser.parse_args()
    try:
        {"consume": cmd_consume, "rejects": cmd_rejects, "retry-rejects": cmd_retry, "repair": cmd_repair}[
            args.command](args)
    except (OSError, ValueError, RuntimeError, PgError) as exc:
        print(f"Erreur du consommateur : {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
