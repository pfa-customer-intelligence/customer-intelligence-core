"""Mesure la durée et le résultat d'un traitement par lot (scoring, entraînement) vers Pushgateway.

    python -m infra.supervision.timed --name churn -- python -m <module de scoring> ...

Le code de sortie de la commande est conservé ; une supervision absente ne bloque pas le traitement.
"""

import argparse
import os
import re
import subprocess
import sys
import time
import urllib.request


def push(url: str, name: str, seconds: float, code: int) -> None:
    lines = [f"ci_job_last_duration_seconds {seconds:.3f}", f"ci_job_last_exit_code {code}",
             f"ci_job_last_run_timestamp_seconds {time.time():.0f}"]
    request = urllib.request.Request(f"{url.rstrip('/')}/metrics/job/ci_batch/name/{name}",
                                     data=("\n".join(lines) + "\n").encode(), method="PUT")
    urllib.request.urlopen(request, timeout=5).close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True)
    parser.add_argument("--gateway", default=os.getenv("PUSHGATEWAY_URL", "http://localhost:9091"))
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", args.name):
        parser.error("indiquer un --name simple puis la commande après --")
    start, code = time.monotonic(), 1
    try:
        code = subprocess.run(command).returncode
    except OSError as exc:
        print(f"Commande impossible : {exc}", file=sys.stderr)
        code = 127
    finally:
        try:
            push(args.gateway, args.name, time.monotonic() - start, code)
        except (OSError, ValueError) as exc:
            print(f"Mesure non envoyée : {exc}", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
