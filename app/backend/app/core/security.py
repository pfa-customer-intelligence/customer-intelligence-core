"""Keycloak/OIDC JWT verification and role/scope enforcement.

Security rules (T17 / SEC-01):
- Tokens are verified server-side (signature, issuer, audience, expiry).
- Authorization is enforced by the backend, never by the frontend alone.
- Missing/invalid/insufficient token => 401/403 with no data leak.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import Settings, get_settings

bearer_scheme = HTTPBearer(auto_error=False)

# Business roles used by the PFA. Keycloak roles must map to these names.
ROLE_ANALYST = "analyst"
ROLE_MANAGER = "manager"
ROLE_ADMIN = "admin"
KNOWN_ROLES = {ROLE_ANALYST, ROLE_MANAGER, ROLE_ADMIN}


class AuthError(HTTPException):
    def __init__(self, status_code: int, detail: str, code: str):
        super().__init__(
            status_code=status_code,
            detail={"code": code, "message": detail},
        )


@dataclass
class UserContext:
    subject: str
    username: str | None
    email: str | None
    roles: set[str] = field(default_factory=set)
    # Data/action scope. For the PFA this is carried as a token claim.
    # A missing scope means no data scope is granted.
    scopes: set[str] = field(default_factory=set)
    claims: dict[str, Any] = field(default_factory=dict)

    def has_role(self, role: str) -> bool:
        return role in self.roles or ROLE_ADMIN in self.roles

    def has_any_role(self, roles: set[str]) -> bool:
        return bool(self.roles.intersection(roles)) or ROLE_ADMIN in self.roles


class JWKSVerifier:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._jwks_client = jwt.PyJWKClient(settings.oidc_jwks_url)

    def decode(self, token: str) -> dict[str, Any]:
        try:
            signing_key = self._jwks_client.get_signing_key_from_jwt(token)
            return jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256", "RS384", "RS512", "ES256", "ES384", "ES512"],
                audience=self.settings.oidc_audience,
                issuer=self.settings.oidc_issuer_url,
                options={"require": ["exp", "iss", "sub"]},
            )
        except jwt.PyJWKClientConnectionError as exc:
            # JWKS endpoint unavailable: fail closed. Must precede PyJWTError (its base class).
            raise AuthError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Authentication service unavailable.",
                "auth_service_unavailable",
            ) from exc
        except jwt.ExpiredSignatureError as exc:
            raise AuthError(status.HTTP_401_UNAUTHORIZED, "Token expired.", "token_expired") from exc
        except jwt.InvalidAudienceError as exc:
            raise AuthError(status.HTTP_401_UNAUTHORIZED, "Invalid token audience.", "invalid_audience") from exc
        except jwt.InvalidIssuerError as exc:
            raise AuthError(status.HTTP_401_UNAUTHORIZED, "Invalid token issuer.", "invalid_issuer") from exc
        except jwt.PyJWTError as exc:
            raise AuthError(status.HTTP_401_UNAUTHORIZED, "Invalid or malformed token.", "invalid_token") from exc


def _extract_roles(claims: dict[str, Any], client_id: str) -> set[str]:
    roles: set[str] = set()
    realm_access = claims.get("realm_access") or {}
    roles.update(realm_access.get("roles") or [])
    resource_access = claims.get("resource_access") or {}
    client_access = resource_access.get(client_id) or {}
    roles.update(client_access.get("roles") or [])
    # Keep only business roles; ignore Keycloak default roles.
    return {r for r in roles if r in KNOWN_ROLES}


def _extract_scopes(claims: dict[str, Any]) -> set[str]:
    # Convention for the PFA: a "data_scopes" claim contains data/action scopes,
    # e.g. ["source:telco", "source:kkbox", "campaign:write"]. Admin can also
    # receive ["*"]. The standard OAuth "scope" claim is deliberately ignored.
    raw = claims.get("data_scopes", [])
    if isinstance(raw, str):
        raw = [s for s in raw.split() if s]
    if not isinstance(raw, list):
        return set()
    return {str(s) for s in raw if str(s)}


_verifier: JWKSVerifier | None = None


def get_verifier(settings: Settings = Depends(get_settings)) -> JWKSVerifier:
    global _verifier
    if _verifier is None or _verifier.settings.oidc_jwks_url != settings.oidc_jwks_url:
        _verifier = JWKSVerifier(settings)
    return _verifier


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    settings: Settings = Depends(get_settings),
    verifier: JWKSVerifier = Depends(get_verifier),
) -> UserContext:
    if settings.auth_disabled:
        # Explicit test-only mode. Never enable in dev/prod.
        return UserContext(
            subject="test-user",
            username="test",
            email="test@example.local",
            roles=set(KNOWN_ROLES),
            scopes={"*"},
            claims={"sub": "test-user"},
        )

    if credentials is None or not credentials.credentials:
        raise AuthError(status.HTTP_401_UNAUTHORIZED, "Authentication required.", "missing_token")

    claims = verifier.decode(credentials.credentials)
    roles = _extract_roles(claims, settings.oidc_client_id)
    return UserContext(
        subject=str(claims.get("sub")),
        username=claims.get("preferred_username"),
        email=claims.get("email"),
        roles=roles,
        scopes=_extract_scopes(claims),
        claims=claims,
    )


def require_roles(*roles: str):
    required = set(roles)

    def dependency(user: UserContext = Depends(get_current_user)) -> UserContext:
        if not user.has_any_role(required):
            raise AuthError(
                status.HTTP_403_FORBIDDEN,
                "Insufficient role for this operation.",
                "forbidden_role",
            )
        return user

    return dependency


def require_scope(scope: str):
    def dependency(user: UserContext = Depends(get_current_user)) -> UserContext:
        if "*" in user.scopes or scope in user.scopes:
            return user
        raise AuthError(
            status.HTTP_403_FORBIDDEN,
            "Insufficient data scope for this operation.",
            "forbidden_scope",
        )

    return dependency
