"""Relational models for PostgreSQL.

Structured payloads are stored as JSONB so they stay queryable and indexable
(`result -> 'classification' ->> 'document_type'`) instead of opaque text.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from agentic_layer.events.schemas import utc_now

JSONColumn = JSONB

# Changing this needs a migration and a rebuild of the search index.
EMBEDDING_DIMENSIONS = 1536


class Base(DeclarativeBase):
    pass


class VersionColumnsMixin:
    """Versions stamped on every row so results stay comparable across releases."""

    pipeline_version: Mapped[str] = mapped_column(String(32), default="")
    graph_version: Mapped[str] = mapped_column(String(32), default="")
    agent_version: Mapped[str] = mapped_column(String(32), default="")
    prompt_version: Mapped[str] = mapped_column(String(32), default="")
    policy_version: Mapped[str] = mapped_column(String(32), default="")
    taxonomy_version: Mapped[str] = mapped_column(String(32), default="")
    schema_version: Mapped[str] = mapped_column(String(32), default="")
    model_name: Mapped[str] = mapped_column(String(120), default="")


class DocumentProcessingRun(Base, VersionColumnsMixin):
    __tablename__ = "document_processing_runs"

    run_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    document_id: Mapped[str] = mapped_column(String(256), index=True)
    tenant_id: Mapped[str] = mapped_column(String(128), index=True)
    ingestion_run_id: Mapped[str] = mapped_column(String(128), default="")
    status: Mapped[str] = mapped_column(String(48), default="RECEIVED", index=True)
    canonical_uri: Mapped[str] = mapped_column(Text, default="")
    source_uri: Mapped[str] = mapped_column(Text, default="")
    checksum_sha256: Mapped[str] = mapped_column(String(64), default="")
    page_count: Mapped[int] = mapped_column(Integer, default=0)
    deterministic_quality_score: Mapped[float] = mapped_column(Float, default=0.0)
    input_hash: Mapped[str] = mapped_column(String(64), default="")
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    lineage: Mapped[dict[str, Any]] = mapped_column(JSONColumn, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class AgentResult(Base, VersionColumnsMixin):
    __tablename__ = "agent_results"
    __table_args__ = (
        UniqueConstraint("run_id", "graph_version", "input_hash", name="uq_agent_result_run"),
        Index("ix_agent_results_document", "document_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("document_processing_runs.run_id"), index=True
    )
    document_id: Mapped[str] = mapped_column(String(256))
    tenant_id: Mapped[str] = mapped_column(String(128), default="default")
    risk_score: Mapped[float] = mapped_column(Float, default=0.0)
    recommended_disposition: Mapped[str] = mapped_column(String(32), default="")
    review_reasons: Mapped[list[str]] = mapped_column(JSONColumn, default=list)
    result: Mapped[dict[str, Any]] = mapped_column(JSONColumn, default=dict)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    input_hash: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ReviewTask(Base):
    __tablename__ = "review_tasks"
    __table_args__ = (Index("ix_review_tasks_status", "status", "tenant_id"),)

    review_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(128), index=True)
    document_id: Mapped[str] = mapped_column(String(256), index=True)
    tenant_id: Mapped[str] = mapped_column(String(128), default="default")
    status: Mapped[str] = mapped_column(String(32), default="PENDING")
    risk_score: Mapped[float] = mapped_column(Float, default=0.0)
    review_reasons: Mapped[list[str]] = mapped_column(JSONColumn, default=list)
    classification: Mapped[dict[str, Any]] = mapped_column(JSONColumn, default=dict)
    doc_metadata: Mapped[dict[str, Any]] = mapped_column(JSONColumn, default=dict)
    quality: Mapped[dict[str, Any]] = mapped_column(JSONColumn, default=dict)
    compliance: Mapped[dict[str, Any]] = mapped_column(JSONColumn, default=dict)
    enrichment: Mapped[dict[str, Any]] = mapped_column(JSONColumn, default=dict)
    decision: Mapped[str | None] = mapped_column(String(32), nullable=True)
    reviewer_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    human_edits: Mapped[dict[str, Any]] = mapped_column(JSONColumn, default=dict)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ApprovedDocumentIntelligence(Base, VersionColumnsMixin):
    __tablename__ = "approved_document_intelligence"
    __table_args__ = (UniqueConstraint("run_id", name="uq_approved_run"),)

    intelligence_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(128), index=True)
    document_id: Mapped[str] = mapped_column(String(256), index=True)
    tenant_id: Mapped[str] = mapped_column(String(128), default="default")
    canonical_uri: Mapped[str] = mapped_column(Text, default="")
    document_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    category: Mapped[str | None] = mapped_column(String(120), nullable=True)
    taxonomy_path: Mapped[list[str]] = mapped_column(JSONColumn, default=list)
    risk_score: Mapped[float] = mapped_column(Float, default=0.0)
    approval_mode: Mapped[str] = mapped_column(String(32), default="AUTO")
    approved_by: Mapped[str] = mapped_column(String(128), default="policy")
    metadata_layers: Mapped[dict[str, Any]] = mapped_column(JSONColumn, default=dict)
    ai_result: Mapped[dict[str, Any]] = mapped_column(JSONColumn, default=dict)
    human_overrides: Mapped[dict[str, Any]] = mapped_column(JSONColumn, default=dict)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class DocumentPassage(Base):
    """Part of the latest approved version of a document, with sensitive values masked."""

    __tablename__ = "document_passages"
    __table_args__ = (
        Index(
            "ix_document_passages_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    tenant_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    document_id: Mapped[str] = mapped_column(String(256), primary_key=True)
    position: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    intelligence_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("approved_document_intelligence.intelligence_id", ondelete="CASCADE"),
        index=True,
    )
    page_number: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(Text)
    document_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    content: Mapped[str] = mapped_column(Text)
    embedding_model: Mapped[str] = mapped_column(String(120))
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class EmittedEvent(Base):
    """Outbox: guarantees at-most-once emission of each logical event."""

    __tablename__ = "emitted_events"

    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    event_name: Mapped[str] = mapped_column(String(80), index=True)
    run_id: Mapped[str] = mapped_column(String(128), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


__all__ = [
    "EMBEDDING_DIMENSIONS",
    "AgentResult",
    "ApprovedDocumentIntelligence",
    "Base",
    "DocumentPassage",
    "DocumentProcessingRun",
    "EmittedEvent",
    "ReviewTask",
]
