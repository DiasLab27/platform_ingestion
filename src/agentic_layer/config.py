"""Environment-driven settings. Every value has a local-friendly default."""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Thresholds(BaseSettings):
    """Deterministic policy thresholds — never derived from LLM self-reports alone."""

    model_config = SettingsConfigDict(env_prefix="AGENTIC_", extra="ignore")

    classification_confidence_threshold: float = Field(default=0.75, ge=0.0, le=1.0)
    metadata_confidence_threshold: float = Field(default=0.60, ge=0.0, le=1.0)
    quality_score_threshold: float = Field(default=0.70, ge=0.0, le=1.0)
    compliance_risk_threshold: float = Field(default=0.50, ge=0.0, le=1.0)
    auto_approve_risk_threshold: float = Field(default=0.35, ge=0.0, le=1.0)
    quality_reprocess_score: float = Field(default=0.35, ge=0.0, le=1.0)


class ReviewApiKey(BaseModel):
    """One reviewer credential; only the key's SHA-256 digest is configured."""

    model_config = ConfigDict(extra="forbid")

    reviewer_id: str = Field(min_length=1, max_length=128)
    tenant_id: str = Field(min_length=1)
    key_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    # Required in production; without it the key never expires.
    expires_at: AwareDatetime | None = None


class Settings(BaseSettings):
    """Application settings shared by the graph, workflow, API and scripts."""

    model_config = SettingsConfigDict(
        env_prefix="AGENTIC_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # "production" refuses to start with development settings (see production.py).
    environment: Literal["local", "test", "production"] = "local"

    # Persistence — local PostgreSQL, no container required
    database_url: str = "postgresql+asyncpg://agentic:agentic@localhost:5432/agentic"
    checkpoint_database_url: str = "postgresql://agentic:agentic@localhost:5432/agentic"

    # LLM
    llm_provider: str = "stub"
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = 60.0
    llm_max_output_tokens: int = 2048

    # Search. "hash" works offline and matches words; "openai" matches meaning but sends
    # document text to OpenAI. Run agentic-reindex after changing either value.
    embedding_provider: Literal["hash", "openai"] = "hash"
    embedding_model: str = "text-embedding-3-small"
    search_min_score: float = Field(default=0.1, ge=0.0, lt=1.0)

    # Inngest
    inngest_app_id: str = "agentic-layer"
    inngest_dev: bool = True
    inngest_base_url: str = "http://localhost:8288"
    inngest_event_key: str = ""
    inngest_signing_key: str = ""

    # Review API credentials (JSON list). Empty means every request is refused.
    review_api_keys: list[ReviewApiKey] = Field(default_factory=list)
    # Per reviewer and per API process.
    review_api_requests_per_minute: int = Field(default=120, ge=1)

    # Observability
    otel_enabled: bool = False
    otel_endpoint: str = "http://localhost:6006/v1/traces"
    otel_service_name: str = "agentic-layer"

    # Bounded reasoning limits (LangGraph owns these loops)
    max_classification_retries: int = Field(default=1, ge=0, le=3)
    max_metadata_attempts: int = Field(default=2, ge=1, le=4)

    # Tool guardrails
    tool_timeout_seconds: float = Field(default=15.0, gt=0)
    max_document_chars_per_tool_call: int = Field(default=20_000, gt=0)

    # Canonical documents: a local directory or an object storage URI such as
    # s3://bucket/prefix. Remote documents are only read from below this root.
    document_root: Annotated[str, BeforeValidator(str)] = "./output"
    storage_options: dict[str, Any] = Field(default_factory=dict)

    thresholds: Thresholds = Field(default_factory=Thresholds)

    @property
    def psycopg_dsn(self) -> str:
        """`database_url` without the SQLAlchemy driver suffix (psql/psycopg form)."""
        return self.database_url.replace("+asyncpg", "").replace("+psycopg", "")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached settings accessor used by long-lived processes."""
    return Settings()


__all__ = ["ReviewApiKey", "Settings", "Thresholds", "get_settings"]
