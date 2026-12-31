from functools import lru_cache
from pathlib import Path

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

    # T25 : base MLflow SQLite locale hors dépôt (sqlite:///.../tracking.db) pour le registre.
    mlflow_tracking_uri: str | None = Field(
        default=None,
        description="Base MLflow SQLite du registre de modèles (T25), ex. sqlite:///chemin/tracking.db",
    )

    # Base applicative (T21/T20) : compte d'écriture limité aux schémas agents et retention,
    # distinct de la connexion Gold, qui reste en lecture seule.
    app_database_url: str | None = None
    app_duckdb_path: str | None = None
    # Checkpoints LangGraph sans APP_DATABASE_URL : fichier SQLite hors dépôt
    # (par défaut à côté de APP_DUCKDB_PATH).
    agent_checkpoint_path: str | None = None

    # Limites des agents : valeurs provisoires, à ajuster après mesure en recette.
    agent_max_steps: int = Field(default=25, ge=5, le=500, description="Étapes LangGraph par exécution.")
    agent_max_seconds: int = Field(default=600, ge=5, le=7200, description="Durée maximale d'une exécution.")
    agent_max_proposals: int = Field(default=20, ge=1, le=5000, description="Propositions préparées par exécution, les mieux classées d'abord.")
    agent_max_llm_attempts: int = Field(default=3, ge=1, le=10, description="Tentatives LLM par proposition.")
    agent_max_context_chars: int = Field(default=6000, ge=500, le=100_000, description="Taille maximale des données transmises au LLM.")

    # Copilot (T20) : bornes de la requête SQL contrôlée, valeurs provisoires à mesurer en recette.
    copilot_max_rows: int = Field(default=200, ge=1, le=10_000, description="Lignes renvoyées par requête et par source.")
    copilot_statement_timeout_seconds: int = Field(default=10, ge=1, le=600, description="Durée maximale d'une requête.")
    copilot_max_result_bytes: int = Field(default=200_000, ge=1_000, le=10_000_000, description="Taille maximale du résultat sérialisé.")
    copilot_direct_queries: bool = Field(default=True, description="Questions simples : requête construite par le code, sans le LLM.")
    copilot_max_question_chars: int = Field(default=1000, ge=10, le=10_000, description="Longueur maximale d'une question.")
    # Compte PostgreSQL copilot_reader (vues copilot.*, voir infra/sql/copilot_reader.sql) ; sinon connexion Gold.
    copilot_database_url: str | None = None

    # LLM local uniquement (aucune API payante).
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:1.5b-instruct"
    ollama_timeout_seconds: float = Field(default=120, gt=0, le=1800)

    @model_validator(mode="after")
    def _forbid_auth_disabled_outside_test(self) -> "Settings":
        # Refuse to start with the authentication bypass outside the test environment.
        if self.auth_disabled and self.environment != "test":
            raise ValueError("AUTH_DISABLED=true is only allowed when ENVIRONMENT=test.")
        if self.gold_duckdb_path and (self.environment == "prod" or self.gold_database_url):
            raise ValueError("GOLD_DUCKDB_PATH is for local development/tests only, without GOLD_DATABASE_URL.")
        if self.app_duckdb_path and (self.environment == "prod" or self.app_database_url):
            raise ValueError("APP_DUCKDB_PATH is for local development/tests only, without APP_DATABASE_URL.")
        if self.app_database_url and self.app_database_url == self.gold_database_url:
            raise ValueError("APP_DATABASE_URL must use a write account separate from the Gold read account.")
        if self.copilot_database_url and self.copilot_database_url == self.app_database_url:
            raise ValueError("COPILOT_DATABASE_URL must use the copilot_reader account, separate from the application write account.")
        if self.app_duckdb_path and self.gold_duckdb_path and Path(self.app_duckdb_path).resolve() == Path(self.gold_duckdb_path).resolve():
            raise ValueError("APP_DUCKDB_PATH must differ from GOLD_DUCKDB_PATH: Gold stays read-only.")
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
