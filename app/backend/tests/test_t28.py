"""Régression T28 : les exports sont utilisables depuis le client web autorisé."""

import pytest

from tests.conftest import auth_header


@pytest.mark.parametrize("origin,status", [
    ("http://localhost:5173", 200),
    ("http://untrusted.example", 400),
])
def test_export_cors_preflight(client, origin, status):
    response = client.options("/api/v1/exports", headers={
        "Origin": origin,
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization, content-type, idempotency-key",
    })
    assert response.status_code == status
    if status == 200:
        assert response.headers["access-control-allow-origin"] == origin
        assert "idempotency-key" in response.headers["access-control-allow-headers"].lower()
    else:
        assert "access-control-allow-origin" not in response.headers


def test_jwks_outage_recovers_without_api_restart(client, token_factory, jwks_client, monkeypatch):
    headers = auth_header(token_factory(roles=["analyst"], scopes=["source:telco"]))
    url = "/api/v1/customers?source=telco"
    monkeypatch.setattr(jwks_client, "unavailable", True)
    outage = client.get(url, headers=headers)
    assert (outage.status_code, outage.json()["error"]["code"]) == (503, "auth_service_unavailable")

    monkeypatch.setattr(jwks_client, "unavailable", False)
    assert client.get(url, headers=headers).status_code == 200
