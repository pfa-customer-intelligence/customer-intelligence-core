"""Métriques Prometheus de l'API (T27) : requêtes, erreurs et durées, sans identifiant ni paramètre."""

import time

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from starlette.responses import Response

REQUESTS = Counter("ci_api_requests_total", "Requêtes HTTP traitées.", ["method", "route", "status"])
DURATION = Histogram("ci_api_request_duration_seconds", "Durée des requêtes HTTP.", ["method", "route"],
                     buckets=(0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 120))
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"}


class MetricsMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] == "/metrics":
            await self.app(scope, receive, send)
            return
        status = 500  # conservé si une exception remonte avant toute réponse
        start = time.perf_counter()

        async def record(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, record)
        finally:
            # Gabarit de route (ex. /customers/{customer_id}) : jamais l'URL réelle.
            route = getattr(scope.get("route"), "path", "unmatched")
            method = scope["method"] if scope["method"] in METHODS else "OTHER"
            REQUESTS.labels(method, route, str(status)).inc()
            DURATION.labels(method, route).observe(time.perf_counter() - start)


async def metrics_endpoint(_request):
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
