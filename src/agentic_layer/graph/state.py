"""Shared LangGraph state.

State holds *references* plus AI outputs. The only document content it carries is
a bounded excerpt fetched through the document tools — never the PDF, never the
full text — so checkpoints stay small and replay stays cheap.

`run_id` is used as the LangGraph `thread_id`.
"""

from __future__ import annotations

from typing import Any, TypedDict


class DocumentState(TypedDict, total=False):
    # --- references (set once by the caller) ---
    run_id: str
    document_id: str
    tenant_id: str
    canonical_uri: str
    text_uri: str | None
    pipeline_version: str
    checksum_sha256: str

    # --- deterministic inputs from ingestion ---
    deterministic_quality_score: float
    deterministic_metrics: dict[str, Any]
    source_metadata: dict[str, Any]

    # --- bounded working context ---
    excerpt: str
    sections: list[str]
    taxonomy_hits: list[dict[str, Any]]
    candidate_findings: list[dict[str, Any]]
    resolved_entities: list[dict[str, Any]]
    related_documents: list[dict[str, Any]]

    # --- AI outputs (serialized result models) ---
    classification: dict[str, Any] | None
    metadata: dict[str, Any] | None
    metadata_validation: dict[str, Any] | None
    quality: dict[str, Any] | None
    compliance: dict[str, Any] | None
    enrichment: dict[str, Any] | None

    # --- bounded loop counters (LangGraph owns these) ---
    classification_retry_count: int
    metadata_retry_count: int

    # --- verdict ---
    agentic_result: dict[str, Any] | None
    requires_reprocessing: bool
    requires_human_review: bool
    review_reasons: list[str]
    risk_score: float
    recommended_disposition: str
    status: str

    # --- accounting ---
    token_usage: dict[str, Any]
    node_errors: list[str]
    started_at: float


def initial_state(
    *,
    run_id: str,
    document_id: str,
    tenant_id: str,
    canonical_uri: str,
    text_uri: str | None = None,
    pipeline_version: str = "",
    checksum_sha256: str = "",
    deterministic_quality_score: float = 0.0,
    source_metadata: dict[str, Any] | None = None,
) -> DocumentState:
    """Build the entry state. Callers pass references only."""
    return DocumentState(
        run_id=run_id,
        document_id=document_id,
        tenant_id=tenant_id,
        canonical_uri=canonical_uri,
        text_uri=text_uri,
        pipeline_version=pipeline_version,
        checksum_sha256=checksum_sha256,
        deterministic_quality_score=deterministic_quality_score,
        source_metadata=source_metadata or {},
        deterministic_metrics={},
        excerpt="",
        sections=[],
        taxonomy_hits=[],
        candidate_findings=[],
        resolved_entities=[],
        related_documents=[],
        classification=None,
        metadata=None,
        metadata_validation=None,
        quality=None,
        compliance=None,
        enrichment=None,
        agentic_result=None,
        classification_retry_count=0,
        metadata_retry_count=0,
        requires_reprocessing=False,
        requires_human_review=False,
        review_reasons=[],
        risk_score=0.0,
        recommended_disposition="HUMAN_REVIEW",
        status="STARTED",
        token_usage={},
        node_errors=[],
    )


__all__ = ["DocumentState", "initial_state"]
