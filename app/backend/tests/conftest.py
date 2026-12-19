import os
import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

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


@pytest.fixture()
def client(rsa_keys, monkeypatch):
    private_key, public_key = rsa_keys
    public_pem = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )

    class FakeVerifier:
        settings = get_settings()

        def decode(self, token: str) -> dict[str, Any]:
            try:
                return jwt.decode(
                    token,
                    public_pem,
                    algorithms=["RS256"],
                    audience=self.settings.oidc_audience,
                    issuer=self.settings.oidc_issuer_url,
                    options={"require": ["exp", "iss", "sub"]},
                )
            except jwt.ExpiredSignatureError as exc:
                raise security.AuthError(401, "Token expired.", "token_expired") from exc
            except jwt.InvalidAudienceError as exc:
                raise security.AuthError(401, "Invalid token audience.", "invalid_audience") from exc
            except jwt.InvalidIssuerError as exc:
                raise security.AuthError(401, "Invalid token issuer.", "invalid_issuer") from exc
            except jwt.PyJWTError as exc:
                raise security.AuthError(401, "Invalid or malformed token.", "invalid_token") from exc

    app.dependency_overrides[security.get_verifier] = lambda: FakeVerifier()
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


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
        "scope": scopes or [],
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
