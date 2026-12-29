"""Typed event payloads.

Events carry references and metadata only — never document bodies. Consumers
resolve `canonical_uri` / `text_uri` through the document tools.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agentic_layer.events.names import EventName
from agentic_layer.versions import SCHEMA_VERSION


def utc_now() -> datetime:
    return datetime.now(UTC)


class EventBase(BaseModel):
    """Common envelope fields. Extra keys are rejected to keep contracts honest."""

    model_config = ConfigDict(extra="forbid")

    document_id: str = Field(min_length=1, max_length=256)
    run_id: str = Field(min_length=1, max_length=128)
    tenant_id: str = Field(min_length=1, max_length=128)
    schema_version: str = SCHEMA_VERSION
    occurred_at: datetime = Field(default_factory=utc_now)

    @property
    def name(self) -> str:  # pragma: no cover - overridden by subclasses
        raise NotImplementedError


class DocumentLineage(BaseModel):
    """Upstream lineage captured by the deterministic pipeline."""

    model_config = ConfigDict(extra="forbid")

    ingestion_run_id: str
    parser_used: str | None = None
    parser_policy_version: str | None = None
    contract_version: str | None = None
    execution_version: int = 1
    upstream_asset: str | None = None
    correlation_id: str | None = None


class DocumentCanonicalizedEvent(EventBase):
    """Emitted by Dagster once the canonical document is durably persisted."""

    ingestion_run_id: str
    source_uri: str
    canonical_uri: str
    text_uri: str | None = None
    mime_type: str = "application/pdf"
    checksum_sha256: str = Field(min_length=64, max_length=64)
    page_count: int = Field(default=0, ge=0)
    deterministic_quality_score: float = Field(default=0.0, ge=0.0, le=1.0)
    pipeline_version: str
    idempotency_key: str
    lineage: DocumentLineage
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def name(self) -> str:
        return EventName.DOCUMENT_CANONICALIZED.value


class AgenticCompletedEvent(EventBase):
    """LangGraph finished. Business approval has *not* run yet."""

    risk_score: float = Field(ge=0.0, le=1.0)
    recommended_disposition: str
    review_reasons: list[str] = Field(default_factory=list)
    graph_version: str

    @property
    def name(self) -> str:
        return EventName.AGENTIC_COMPLETED.value


class ReviewRequestedEvent(EventBase):
    """A human review task is open and waiting for a decision."""

    review_id: str
    risk_score: float = Field(ge=0.0, le=1.0)
    review_reasons: list[str] = Field(default_factory=list)
    document_type: str | None = None
    review_url: str | None = None

    @property
    def name(self) -> str:
        return EventName.REVIEW_REQUESTED.value


class ReviewCompletedEvent(EventBase):
    """Reviewer decision. Correlated back to the waiting Inngest run."""

    review_id: str
    decision: Literal["APPROVED", "APPROVED_WITH_EDITS", "REJECTED", "REQUEST_REPROCESSING"]
    reviewer_id: str
    human_edits: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = None

    @property
    def name(self) -> str:
        return EventName.REVIEW_COMPLETED.value


class ReprocessRequestedEvent(EventBase):
    """Hand control back to Dagster; the agentic layer never re-parses."""

    reason: str
    source_uri: str
    requested_by: str = "agentic-layer"

    @property
    def name(self) -> str:
        return EventName.REPROCESS_REQUESTED.value


class DocumentApprovedEvent(EventBase):
    """Terminal success. Downstream consumers fan out from here."""

    canonical_uri: str
    document_type: str | None = None
    risk_score: float = Field(default=0.0, ge=0.0, le=1.0)
    approved_by: str
    approval_mode: Literal["AUTO", "HUMAN", "HUMAN_WITH_EDITS"]
    intelligence_id: str

    @property
    def name(self) -> str:
        return EventName.APPROVED.value


class DocumentRejectedEvent(EventBase):
    """Terminal rejection recorded for audit; no downstream fan-out."""

    reason: str
    rejected_by: str
    review_id: str | None = None

    @property
    def name(self) -> str:
        return EventName.REJECTED.value


class IndexingRequestedEvent(EventBase):
    canonical_uri: str
    intelligence_id: str

    @property
    def name(self) -> str:
        return EventName.INDEXING_REQUESTED.value


class CatalogSyncRequestedEvent(EventBase):
    canonical_uri: str
    intelligence_id: str

    @property
    def name(self) -> str:
        return EventName.CATALOG_SYNC_REQUESTED.value


EVENT_MODELS: dict[str, type[EventBase]] = {
    EventName.DOCUMENT_CANONICALIZED.value: DocumentCanonicalizedEvent,
    EventName.AGENTIC_COMPLETED.value: AgenticCompletedEvent,
    EventName.REVIEW_REQUESTED.value: ReviewRequestedEvent,
    EventName.REVIEW_COMPLETED.value: ReviewCompletedEvent,
    EventName.REPROCESS_REQUESTED.value: ReprocessRequestedEvent,
    EventName.APPROVED.value: DocumentApprovedEvent,
    EventName.REJECTED.value: DocumentRejectedEvent,
    EventName.INDEXING_REQUESTED.value: IndexingRequestedEvent,
    EventName.CATALOG_SYNC_REQUESTED.value: CatalogSyncRequestedEvent,
}


def parse_event(event_name: str, payload: dict[str, Any]) -> EventBase:
    """Validate an inbound payload against its registered contract."""
    model = EVENT_MODELS.get(event_name)
    if model is None:
        raise ValueError(f"Unknown event: {event_name}")
    return model.model_validate(payload)


__all__ = [
    "EVENT_MODELS",
    "AgenticCompletedEvent",
    "CatalogSyncRequestedEvent",
    "DocumentApprovedEvent",
    "DocumentCanonicalizedEvent",
    "DocumentLineage",
    "DocumentRejectedEvent",
    "EventBase",
    "IndexingRequestedEvent",
    "ReprocessRequestedEvent",
    "ReviewCompletedEvent",
    "ReviewRequestedEvent",
    "parse_event",
    "utc_now",
]
