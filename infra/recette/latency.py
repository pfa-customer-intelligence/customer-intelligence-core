"""Mesure séquentielle de trois routes de lecture sur un lot Telco de recette."""

import argparse
import json
from math import ceil
import os
from statistics import median
from time import perf_counter

import httpx


ROUTES = (
    "/api/v1/health",
    "/api/v1/customers?source=telco&page_size=25",
    "/api/v1/dashboard?source=telco",
)


def measure(client, repetitions: int = 30) -> list[dict]:
    evidence = []
    for route in ROUTES:
        samples = []
        for index in range(3 + repetitions):
            start = perf_counter()
            response = client.get(route)
            duration = (perf_counter() - start) * 1000
            if response.status_code != 200:
                raise RuntimeError(f"{route} : HTTP {response.status_code}")
            payload = response.json()
            if not isinstance(payload, dict) or not payload:
                raise RuntimeError(f"{route} : réponse JSON vide ou inattendue")
            if route.startswith("/api/v1/customers?") and not payload.get("items"):
                raise RuntimeError(f"{route} : aucun client de recette")
            if index >= 3:
                samples.append(duration)
        p95 = sorted(samples)[ceil(0.95 * len(samples)) - 1]
        evidence.append({
            "route": route,
            "requests": len(samples),
            "median_ms": round(median(samples), 2),
            "p95_ms": round(p95, 2),
            "max_ms": round(max(samples), 2),
        })
    return evidence


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base_url", help="URL de la pile de recette")
    parser.add_argument("--requests", default=30, type=int)
    args = parser.parse_args()
    if args.requests < 20:
        parser.error("--requests doit valoir au moins 20")
    token = os.environ.get("T28_BEARER_TOKEN")
    if not token:
        parser.error("T28_BEARER_TOKEN doit contenir un jeton de recette autorisé")
    with httpx.Client(
        base_url=args.base_url.rstrip("/"),
        headers={"Authorization": f"Bearer {token}"},
        timeout=10,
        trust_env=False,
    ) as client:
        evidence = measure(client, args.requests)
    print(json.dumps(evidence, indent=2))


if __name__ == "__main__":
    main()
