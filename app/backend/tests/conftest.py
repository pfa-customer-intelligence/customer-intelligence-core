import os
import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm

# Configure test settings before importing the app.
os.environ.setdefault("AUTH_DISABLED", "false")
os.environ.setdefault("OIDC_ISSUER_URL", "http://keycloak.test/realms/customer-intelligence")
os.environ.setdefault("OIDC_AUDIENCE", "customer-intelligence-api")
os.environ.setdefault("OIDC_JWKS_URL", "http://keycloak.test/realms/customer-intelligence/protocol/openid-connect/certs")
os.environ.setdefault("OIDC_CLIENT_ID", "customer-intelligence-app")

from app.core.config import get_settings  # noqa: E402
from app.core import security  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def rsa_keys():
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_key = private_key.public_key()
    return private_key, public_key


@pytest.fixture(autouse=True)
def clear_settings_cache():
    get_settings.cache_clear()
    security._verifier = None
    yield
    get_settings.cache_clear()
    security._verifier = None


class StubPyJWKClient:
    """Stands in for jwt.PyJWKClient: serves the test RSA public key without any network call."""

    public_jwk: dict[str, Any] = {}
    unavailable = False

    def __init__(self, uri: str, *args: Any, **kwargs: Any):
        self.uri = uri

    def get_signing_key_from_jwt(self, token: str) -> jwt.PyJWK:
        # Same header parsing as the real client, so malformed tokens fail the same way.
        jwt.get_unverified_header(token)
        if self.unavailable:
            raise jwt.PyJWKClientConnectionError(f'Fail to fetch data from the url, err: "{self.uri}"')
        return jwt.PyJWK(self.public_jwk)


@pytest.fixture()
def jwks_client(rsa_keys, monkeypatch):
    _, public_key = rsa_keys
    public_jwk = RSAAlgorithm.to_jwk(public_key, as_dict=True)
    public_jwk.update({"alg": "RS256", "use": "sig"})
    monkeypatch.setattr(StubPyJWKClient, "public_jwk", public_jwk)
    monkeypatch.setattr(StubPyJWKClient, "unavailable", False)
    # Only the JWKS client is replaced: security.JWKSVerifier itself runs unchanged.
    monkeypatch.setattr(security.jwt, "PyJWKClient", StubPyJWKClient)
    return StubPyJWKClient


@pytest.fixture()
def client(jwks_client):
    with TestClient(app) as c:
        yield c


def make_token(rsa_keys, *, sub="user-1", roles=None, scopes=None, audience=None, issuer=None, expired=False, extra=None):
    private_key, _ = rsa_keys
    now = int(time.time())
    payload = {
        "sub": sub,
        "preferred_username": sub,
        "email": f"{sub}@example.test",
        "iss": issuer or "http://keycloak.test/realms/customer-intelligence",
        "aud": audience or "customer-intelligence-api",
        "iat": now - 60,
        "exp": now - 10 if expired else now + 300,
        "realm_access": {"roles": roles or []},
        "data_scopes": scopes or [],
    }
    if extra:
        payload.update(extra)
    return jwt.encode(payload, private_key, algorithm="RS256")


@pytest.fixture()
def token_factory(rsa_keys):
    def _factory(**kwargs):
        return make_token(rsa_keys, **kwargs)
    return _factory


def auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
