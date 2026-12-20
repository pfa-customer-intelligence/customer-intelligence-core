from functools import lru_cache
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration.

    Values come from environment variables or a local .env file.
    Secrets must never be committed to Git.
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Customer Intelligence API"
    app_version: str = "0.1.0"
    api_v1_prefix: str = "/api/v1"
    environment: str = Field(default="dev", description="dev|test|prod")
    debug: bool = False

    # CORS: comma-separated origins, e.g. http://localhost:5173
    cors_origins: str = "http://localhost:5173"

    # Keycloak / OIDC
    oidc_issuer_url: str = Field(
        default="http://localhost:8080/realms/customer-intelligence",
        description="Expected token issuer (iss claim).",
    )
    oidc_audience: str = Field(
        default="customer-intelligence-api",
        description="Expected audience (aud claim) for API tokens.",
    )
    oidc_jwks_url: str = Field(
        default="http://localhost:8080/realms/customer-intelligence/protocol/openid-connect/certs",
        description="JWKS endpoint used to verify JWT signatures.",
    )
    oidc_client_id: str = Field(
        default="customer-intelligence-app",
        description="Frontend client id; used for role extraction fallback.",
    )
    auth_disabled: bool = Field(
        default=False,
        description="Test-only bypass. Must remain false outside tests.",
    )
    gold_database_url: str | None = None
    gold_duckdb_path: str | None = None
    freshness_days: int = Field(default=30, ge=1, le=3650)

    @model_validator(mode="after")
    def _forbid_auth_disabled_outside_test(self) -> "Settings":
        # Refuse to start with the authentication bypass outside the test environment.
        if self.auth_disabled and self.environment != "test":
            raise ValueError("AUTH_DISABLED=true is only allowed when ENVIRONMENT=test.")
        if self.gold_duckdb_path and (self.environment == "prod" or self.gold_database_url):
            raise ValueError("GOLD_DUCKDB_PATH is for local development/tests only, without GOLD_DATABASE_URL.")
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
