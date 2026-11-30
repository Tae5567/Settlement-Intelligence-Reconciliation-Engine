"""Application settings, read from environment variables (and an optional .env file).

Centralising configuration in one typed object means a missing or malformed setting
fails loudly at startup instead of deep inside a request.
"""

from functools import lru_cache
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Settlement & Reconciliation Engine"
    app_env: str = "development"

    # Defaults match docker-compose so the app works with zero configuration.
    database_url: str = "postgresql+psycopg://recon:recon@db:5432/recon"
    test_database_url: str = "postgresql+psycopg://recon:recon@db:5432/recon_test"
    redis_url: str = "redis://redis:6379/0"

    # 10 MB upload limit for CSV imports.
    max_upload_bytes: int = 10 * 1024 * 1024

    # The CSV sources carry no merchant/provider identifiers: one deployment reconciles
    # one merchant's account with one provider. These codes pick the fee rule.
    merchant_code: str = "default-merchant"
    provider_code: str = "default-provider"

    # "celery": reconciliation runs on the worker via Redis (default, docker-compose).
    # "inline": runs in the API process after the response is sent. A fallback for free
    # hosting tiers that don't offer a background worker or Redis.
    task_mode: Literal["celery", "inline"] = "celery"
    # A queued/running run untouched for this long is considered stuck (worker died).
    stuck_run_minutes: int = 30

    # Investigation assistant. "offline" (default) needs no network or key.
    # "openai_compatible" calls AGENT_BASE_URL/chat/completions, e.g. a local Ollama at
    # http://host.docker.internal:11434/v1 with AGENT_MODEL=llama3.1.
    agent_provider: Literal["offline", "openai_compatible"] = "offline"
    agent_base_url: str = ""
    agent_model: str = ""
    agent_api_key: str = ""
    agent_timeout_seconds: float = 30.0

    # Comma-separated origins allowed to call the API from a browser (the React app).
    cors_origins: str = "http://localhost:5173"

    @field_validator("database_url", "test_database_url")
    @classmethod
    def _use_psycopg_driver(cls, url: str) -> str:
        # Managed hosts (Neon, Render, ...) hand out "postgres://" or "postgresql://" URLs.
        # SQLAlchemy would then look for psycopg2, which isn't installed; point it at psycopg 3.
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url[len(prefix) :]
        return url


@lru_cache
def get_settings() -> Settings:
    # Cached so every caller shares one Settings instance; tests can call
    # get_settings.cache_clear() after changing environment variables.
    return Settings()
