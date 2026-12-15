"""Producteur de rejeu : relit une table Silver en ordre chronologique et publie les événements dans Kafka.

- périmètre : une source et une table par exécution, un sujet par source ;
- plage : --from et --to (jours inclus) ;
- vitesse : --speed N rejoue N secondes d'événements par seconde réelle (86400 = un jour par seconde),
  0 = sans limitation ;
- reprise : avec --checkpoint, un arrêt puis une relance repartent de la dernière position confirmée par le
  broker. La livraison est « au moins une fois » : les répétitions éventuelles sont absorbées par le consommateur.
"""

import argparse
import hashlib
import json
import os
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path

from broker import KafkaBroker
from events import EVENT_SPECS, SOURCES, dumps, parse_event_time, topic_for
from source import event_spec, iter_events


def _params_hash(params):
    return hashlib.sha256(dumps(params).encode()).hexdigest()


def _file_sha256(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _write_checkpoint(path, params_hash, window, rank, sent, completed):
    state = {"params": params_hash, "window_start": window.isoformat() if window else None, "rank": rank,
             "sent": sent, "completed": completed}
    temporary = Path(f"{path}.tmp")
    temporary.write_text(json.dumps(state), encoding="utf-8")
    os.replace(temporary, path)


def replay(broker, source, table, input_dir, date_from=None, date_to=None, speed=0.0, window_days=7,
           batch_id=None, payload_columns=None, max_events=None, checkpoint=None, checkpoint_every=10_000,
           partitions=3, restart=False, sleep=time.sleep, clock=time.monotonic, hook=None, log=print):
    """Rejoue la table ; retourne le nombre d'événements envoyés pendant cet appel."""
    spec = event_spec(source, table)
    path = Path(input_dir) / spec.file_name
    if not path.is_file():
        raise FileNotFoundError(f"{path} introuvable.")
    if speed < 0:
        raise ValueError("La vitesse ne peut pas être négative.")
    topic = topic_for(source)

    resume_window, skip, already_sent, params_hash = None, 0, 0, None
    if checkpoint:
        checkpoint = Path(checkpoint)
        params_hash = _params_hash({
            "source": source, "table": table, "file": _file_sha256(path), "from": str(date_from),
            "to": str(date_to), "window_days": window_days, "payload": payload_columns, "batch_id": batch_id})
        if restart and checkpoint.exists():
            checkpoint.unlink()
        if checkpoint.exists():
            state = json.loads(checkpoint.read_text(encoding="utf-8"))
            if state["params"] != params_hash:
                raise ValueError("Le point de reprise correspond à un autre rejeu (fichier ou paramètres "
                                 "différents). Utiliser --restart pour recommencer.")
            if state["completed"]:
                log("Rejeu déjà terminé selon le point de reprise (--restart pour le refaire).")
                return 0
            if state["window_start"]:
                resume_window, skip = date.fromisoformat(state["window_start"]), state["rank"]
            already_sent = state["sent"]
            log(f"Reprise après {already_sent} événements (fenêtre {resume_window}, rang {skip}).")

    broker.ensure_topics([topic], partitions)
    client = broker.producer()
    sent = 0
    first_time, wall_start = None, None
    last_window, last_rank = resume_window, skip
    stream = iter_events(path, spec, date_from, date_to, window_days, batch_id=batch_id,
                         payload_columns=payload_columns, resume_window=resume_window, skip_in_window=skip)
    for window, rank, envelope in stream:
        if max_events is not None and sent >= max_events:
            break
        if speed > 0:
            moment = parse_event_time(envelope["event_time"])
            if first_time is None:
                first_time, wall_start = moment, clock()
            delay = (moment - first_time).total_seconds() / speed - (clock() - wall_start)
            if delay > 0:
                sleep(delay)
        client.send(topic, envelope["customer_id"].encode(), dumps(envelope).encode())
        sent += 1
        last_window, last_rank = window, rank
        if hook:
            hook(sent)
        if checkpoint and sent % checkpoint_every == 0:
            client.flush()
            _write_checkpoint(checkpoint, params_hash, last_window, last_rank, already_sent + sent, False)
    client.flush()
    finished = max_events is None or sent < max_events
    if checkpoint:
        _write_checkpoint(checkpoint, params_hash, last_window, last_rank, already_sent + sent, finished)
    log(f"{sent} événements envoyés vers {topic}" + ("" if finished else " (arrêt sur --max-events)") + ".")
    return sent


def parse_day(text):
    return datetime.strptime(text, "%Y-%m-%d").date()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", choices=sorted({s for s, _ in EVENT_SPECS}))
    parser.add_argument("table")
    parser.add_argument("--input-dir", type=Path, required=True, help="Dossier contenant les Parquet Silver")
    parser.add_argument("--from", dest="date_from", type=parse_day, metavar="AAAA-MM-JJ")
    parser.add_argument("--to", dest="date_to", type=parse_day, metavar="AAAA-MM-JJ")
    parser.add_argument("--speed", type=float, default=0.0, help="Secondes d'événements par seconde réelle")
    parser.add_argument("--window-days", type=int, default=7, help="Taille des fenêtres de tri (défaut 7 jours)")
    parser.add_argument("--batch-id", help="Lot Silver d'origine (T05/T06), copié dans chaque événement")
    parser.add_argument("--payload-columns", help="Colonnes du contenu utile, séparées par des virgules")
    parser.add_argument("--max-events", type=int)
    parser.add_argument("--checkpoint", type=Path, help="Fichier de reprise")
    parser.add_argument("--checkpoint-every", type=int, default=10_000)
    parser.add_argument("--restart", action="store_true", help="Ignorer le point de reprise existant")
    parser.add_argument("--partitions", type=int, default=3)
    parser.add_argument("--bootstrap-servers")
    args = parser.parse_args()
    try:
        columns = args.payload_columns.split(",") if args.payload_columns else None
        replay(KafkaBroker(args.bootstrap_servers), args.source, args.table, args.input_dir, args.date_from,
               args.date_to, args.speed, args.window_days, args.batch_id, columns, args.max_events, args.checkpoint,
               args.checkpoint_every, args.partitions, args.restart)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Erreur de rejeu : {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
