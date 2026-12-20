"""Banc d'essai des modèles Ollama locaux pour les agents T21 (texte de proposition) et T20 (SQL Gold).

Depuis ``app/backend`` ::

    python -m app.agents.bench_ollama --output ~/code/pfa-ci/data/agents/bench_ollama.json \\
        --model qwen2.5:1.5b-instruct --model qwen2.5:7b-instruct

Mesures par modèle : validité JSON, respect du schéma et des contrôles du texte de proposition
(6 propositions du jeu synthétique T16), validité SQL sur 10 questions Gold simples (lecture seule,
``EXPLAIN`` DuckDB sur un schéma Gold vide), latence médiane. Le résultat est écrit hors du dépôt.

Mesure T20 (``--measure copilot_framing``, seule ou avec ``--measure all``) : cadrage du Copilot sur 5 questions
(une source, période, deux sources, ambiguë, hors périmètre) avec le prompt ``copilot_frame_v1`` : JSON valide,
schéma ``Frame``, intention, sources et période attendues, latence médiane ::

    python -m app.agents.bench_ollama --measure copilot_framing --model qwen2.5:1.5b-instruct \
        --output ~/code/pfa-ci/data/agents/bench_ollama_t20.json
"""

import argparse
import json
import os
import platform
import statistics
import time
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import httpx
from pydantic import ValidationError

from app import REPOSITORY_ROOT
from app.agents.copilot.text import FRAME_SCHEMA, frame_messages, parse_frame
from app.agents.retention import selection
from app.agents.retention.llm import LLMUnavailable, OllamaClient
from app.agents.retention.run import load_demo_input
from app.agents.retention.text import OUTPUT_SCHEMA, ProposalText, build_messages, validate_text

SAMPLE = REPOSITORY_ROOT / "models/offers/examples/sample_scores.json"
GOLD_SCHEMA = {
    "gold.gold_telco_customers": "customer_key varchar, batch_id varchar, contract varchar, tenure_in_months integer, "
                                 "monthly_charge double, churn integer, senior_citizen integer, internet_service integer",
    "gold.gold_kkbox_members": "customer_key varchar, batch_id varchar, registration_init_time timestamp, registered_via integer",
    "gold.gold_kkbox_transactions": "customer_key varchar, batch_id varchar, transaction_date timestamp, "
                                    "membership_expire_date timestamp, actual_amount_paid double",
    "gold.gold_amex_labels": "customer_key varchar, batch_id varchar, target integer",
}
SQL_QUESTIONS = (
    "Combien de clients Telco y a-t-il ?",
    "Quelle est la charge mensuelle moyenne des clients Telco par type de contrat ?",
    "Combien de clients Telco ont résilié (churn égal à 1) ?",
    "Quelle est l'ancienneté moyenne en mois des clients Telco ?",
    "Combien de clients Telco sont seniors (senior_citizen égal à 1) ?",
    "Quel est le montant total payé par les membres KKBox en 2017 ?",
    "Combien de transactions KKBox y a-t-il par mois ?",
    "Quels sont les 5 membres KKBox ayant payé le plus au total ?",
    "Combien de membres KKBox par canal d'inscription (registered_via) ?",
    "Quel est le taux de défaut observé AmEx (moyenne de target) ?",
)
# Question, intention attendue, sources attendues, période attendue (début, fin) ou None.
FRAMING_QUESTIONS = (
    ("Taux de churn Telco par type de contrat", "analyse", ["telco"], None),
    ("Nombre de transactions KKBox par mois en 2017", "analyse", ["kkbox"], ("2017-01-01", "2017-12-31")),
    ("Clients Telco par contrat et membres KKBox par canal d'inscription", "analyse", ["kkbox", "telco"], None),
    ("Donne-moi une moyenne", "ambigu", [], None),
    ("Quelle météo fera-t-il à Paris demain ?", "hors_perimetre", [], None),
)
FRAMING_CONTEXT_CHARS = 20000
SQL_SCHEMA = {"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"], "additionalProperties": False}


def ensure_outside_repo(path: str) -> Path:
    resolved = Path(path).expanduser().resolve()
    if resolved.is_relative_to(REPOSITORY_ROOT):
        raise ValueError("Le résultat du banc doit être écrit hors du dépôt Git.")
    return resolved


def machine() -> dict:
    memory_kb = next((int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()
                      if line.startswith("MemTotal")), None) if Path("/proc/meminfo").exists() else None
    return {"system": f"{platform.system()} {platform.release()}", "cpu": platform.processor() or platform.machine(),
            "cpu_count": os.cpu_count(), "ram_gb": round(memory_kb / 1024 / 1024, 1) if memory_kb else None,
            "gpu": "aucun (inférence CPU)"}


def model_info(base_url: str, model: str) -> dict:
    try:
        data = httpx.post(f"{base_url}/api/show", json={"model": model}, timeout=30).json()
    except (httpx.HTTPError, ValueError):
        return {"error": "show_failed"}
    details = data.get("details") or {}
    license_text = (data.get("license") or "").strip().splitlines()
    return {"parameter_size": details.get("parameter_size"), "quantization": details.get("quantization_level"),
            "license": license_text[0][:80] if license_text else None}


def sql_valid(sql: str) -> bool:
    """Requête unique en lecture (SELECT/WITH) acceptée par DuckDB sur le schéma Gold vide."""
    text = sql.strip().rstrip(";")
    if ";" in text or not text.lower().startswith(("select", "with")):
        return False
    with duckdb.connect() as db:
        db.execute("CREATE SCHEMA gold")
        for table, columns in GOLD_SCHEMA.items():
            db.execute(f"CREATE TABLE {table} ({columns})")
        try:
            db.execute(f"EXPLAIN {text}")
        except duckdb.Error:
            return False
    return True


def timed(client: OllamaClient, messages, schema) -> tuple[str | None, float, str | None]:
    start = time.perf_counter()
    try:
        raw = client.chat(messages, schema, client.timeout)
    except LLMUnavailable as exc:
        return None, time.perf_counter() - start, exc.code
    return raw, time.perf_counter() - start, None


def bench_model(base_url: str, model: str, timeout: float) -> dict:
    client = OllamaClient(base_url, model, timeout)
    drafts = selection.select(load_demo_input(str(SAMPLE), "telco"))["drafts"]
    latencies, text, sql, errors = [], {"json": 0, "schema": 0, "checks": 0, "total": len(drafts)}, {"valid": 0, "total": len(SQL_QUESTIONS)}, []
    for draft in drafts:
        raw, seconds, error = timed(client, build_messages(draft, 6000), OUTPUT_SCHEMA)
        latencies.append(seconds)
        if error:
            errors.append(error)
            continue
        try:
            payload = json.loads(raw)
            text["json"] += 1
            ProposalText.model_validate(payload)
            text["schema"] += 1
        except (ValueError, ValidationError):
            continue
        text["checks"] += not validate_text(raw, draft)[1]
    schema_text = "\n".join(f"{table}({columns})" for table, columns in GOLD_SCHEMA.items())
    for question in SQL_QUESTIONS:
        messages = [{"role": "system", "content": "Tu écris une seule requête SQL DuckDB en lecture (SELECT) sur ces tables, "
                                                  f"sans commentaire. Réponds en JSON {{\"sql\": ...}}.\n{schema_text}"},
                    {"role": "user", "content": question}]
        raw, seconds, error = timed(client, messages, SQL_SCHEMA)
        latencies.append(seconds)
        if error:
            errors.append(error)
            continue
        try:
            sql["valid"] += sql_valid(json.loads(raw)["sql"])
        except (ValueError, KeyError, TypeError):
            continue
    return {"model": model, **model_info(base_url, model), "proposal_text": text, "sql": sql,
            "median_latency_s": round(statistics.median(latencies), 1) if latencies else None,
            "errors": sorted(set(errors))}


def bench_framing(base_url: str, model: str, timeout: float) -> dict:
    """Cadrage Copilot (T20) : une ligne par question, avec le cadrage obtenu et les écarts à l'attendu."""
    client = OllamaClient(base_url, model, timeout)
    cases, latencies, errors = [], [], []
    for question, intention, sources, period in FRAMING_QUESTIONS:
        raw, seconds, error = timed(client, frame_messages(question, FRAMING_CONTEXT_CHARS), FRAME_SCHEMA)
        latencies.append(seconds)
        case = {"question": question, "expected": {"intention": intention, "sources": sources, "period": period},
                "json": False, "schema": False, "intention": False, "sources": False, "period": False, "latency_s": round(seconds, 1)}
        if error:
            errors.append(error)
            cases.append(case)
            continue
        try:
            json.loads(raw)
            case["json"] = True
        except ValueError:
            cases.append(case)
            continue
        frame = parse_frame(raw)
        if frame is not None:
            got_period = (frame.periode_debut.isoformat(), frame.periode_fin.isoformat()) if frame.periode_debut and frame.periode_fin else None
            case.update(schema=True, intention=frame.intention == intention, sources=sorted(frame.sources) == sorted(sources),
                        period=got_period == period,
                        obtained={"intention": frame.intention, "sources": sorted(frame.sources), "period": got_period})
        cases.append(case)
    totals = {key: sum(case[key] for case in cases) for key in ("json", "schema", "intention", "sources", "period")}
    return {"model": model, **model_info(base_url, model), "total": len(cases), **totals,
            "median_latency_s": round(statistics.median(latencies), 1) if latencies else None,
            "errors": sorted(set(errors)), "cases": cases}


def markdown(report: dict) -> str:
    host = report["machine"]
    lines = [f"Machine : {host['system']}, {host['cpu_count']} cœurs, {host['ram_gb']} Go de RAM, {host['gpu']}.", ""]
    if report.get("copilot_framing"):
        lines += ["Cadrage Copilot (T20) :", "",
                  "| Modèle | JSON valide | Schéma | Intention | Sources | Période | Latence médiane | Erreurs |",
                  "|---|---|---|---|---|---|---|---|"]
        for item in report["copilot_framing"]:
            total = item["total"]
            lines.append(f"| `{item['model']}` | {item['json']}/{total} | {item['schema']}/{total} | {item['intention']}/{total} | "
                         f"{item['sources']}/{total} | {item['period']}/{total} | {item['median_latency_s']} s | {', '.join(item['errors']) or '—'} |")
        lines.append("")
    if not report.get("models"):
        return "\n".join(lines) + "\n"
    lines += ["| Modèle | Quantification | Licence | JSON valide | Schéma texte | Contrôles texte | SQL valide | Latence médiane | Erreurs |",
              "|---|---|---|---|---|---|---|---|---|"]
    for item in report["models"]:
        text, sql = item["proposal_text"], item["sql"]
        lines.append(f"| `{item['model']}` | {item.get('quantization')} | {item.get('license')} | {text['json']}/{text['total']} | "
                     f"{text['schema']}/{text['total']} | {text['checks']}/{text['total']} | {sql['valid']}/{sql['total']} | "
                     f"{item['median_latency_s']} s | {', '.join(item['errors']) or '—'} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", required=True, help="Fichier JSON hors dépôt (un .md est écrit à côté).")
    parser.add_argument("--model", action="append", required=True)
    parser.add_argument("--base-url", default=os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434"))
    parser.add_argument("--timeout", type=float, default=600)
    parser.add_argument("--measure", choices=("all", "t21", "copilot_framing"), default="t21",
                        help="t21 : mesures historiques (défaut) ; copilot_framing : cadrage T20 seul ; all : les deux.")
    args = parser.parse_args(argv)
    output = ensure_outside_repo(args.output)
    report = {"generated_at": datetime.now(timezone.utc).isoformat(), "machine": machine()}
    if args.measure in ("all", "t21"):
        report["models"] = [bench_model(args.base_url, model, args.timeout) for model in args.model]
    if args.measure in ("all", "copilot_framing"):
        report["copilot_framing"] = [bench_framing(args.base_url, model, args.timeout) for model in args.model]
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    output.with_suffix(".md").write_text(markdown(report), encoding="utf-8")
    print(markdown(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
