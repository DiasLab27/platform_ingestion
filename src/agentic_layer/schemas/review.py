"""Human review contracts.

Metadata is kept in separate layers so a human decision never destroys the AI
prediction, and the AI prediction never silently overwrites source metadata.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from agentic_layer.events.schemas import utc_now
from agentic_layer.schemas.results import AgenticResult


class ReviewStatus(StrEnum):
    PENDING = "PENDING"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    EXPIRED = "EXPIRED"


class ReviewDecision(StrEnum):
    APPROVED = "APPROVED"
    APPROVED_WITH_EDITS = "APPROVED_WITH_EDITS"
    REJECTED = "REJECTED"
    REQUEST_REPROCESSING = "REQUEST_REPROCESSING"


class ReviewTaskRecord(BaseModel):
    """Full snapshot handed to a reviewer, plus their decision once made."""

    model_config = ConfigDict(extra="forbid")

    review_id: str
    run_id: str
    document_id: str
    tenant_id: str = "default"
    status: ReviewStatus = ReviewStatus.PENDING
    risk_score: float = Field(default=0.0, ge=0.0, le=1.0)
    review_reasons: list[str] = Field(default_factory=list)
    classification: dict[str, Any] = Field(default_factory=dict)
    metadata: dict[str, Any] = Field(default_factory=dict)
    quality: dict[str, Any] = Field(default_factory=dict)
    compliance: dict[str, Any] = Field(default_factory=dict)
    enrichment: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)
    completed_at: datetime | None = None
    reviewer_id: str | None = None
    decision: ReviewDecision | None = None
    human_edits: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = None

    @classmethod
    def from_result(cls, *, review_id: str, result: AgenticResult) -> ReviewTaskRecord:
        return cls(
            review_id=review_id,
            run_id=result.run_id,
            document_id=result.document_id,
            tenant_id=result.tenant_id,
            risk_score=result.risk_score,
            review_reasons=list(result.review_reasons),
            classification=result.classification.model_dump(mode="json"),
            metadata=result.metadata.model_dump(mode="json"),
            quality=result.quality.model_dump(mode="json"),
            compliance=result.compliance.model_dump(mode="json"),
            enrichment=result.enrichment.model_dump(mode="json"),
        )


class MetadataLayers(BaseModel):
    """Immutable provenance layers. Later layers never mutate earlier ones."""

    model_config = ConfigDict(extra="forbid")

    source_metadata: dict[str, Any] = Field(default_factory=dict)
    deterministic_metadata: dict[str, Any] = Field(default_factory=dict)
    agent_extracted_metadata: dict[str, Any] = Field(default_factory=dict)
    agent_enriched_metadata: dict[str, Any] = Field(default_factory=dict)
    human_approved_metadata: dict[str, Any] = Field(default_factory=dict)

    def effective(self) -> dict[str, Any]:
        """Resolution order: source < deterministic < extracted < enriched < human."""
        merged: dict[str, Any] = {}
        for layer in (
            self.source_metadata,
            self.deterministic_metadata,
            self.agent_extracted_metadata,
            self.agent_enriched_metadata,
            self.human_approved_metadata,
        ):
            merged.update({k: v for k, v in layer.items() if v is not None})
        return merged


class ApprovedIntelligence(BaseModel):
    """Final record published downstream after approval."""

    model_config = ConfigDict(extra="forbid")

    intelligence_id: str
    run_id: str
    document_id: str
    tenant_id: str = "default"
    canonical_uri: str
    document_type: str | None = None
    category: str | None = None
    taxonomy_path: list[str] = Field(default_factory=list)
    risk_score: float = Field(default=0.0, ge=0.0, le=1.0)
    approval_mode: str = "AUTO"
    approved_by: str = "policy"
    metadata_layers: MetadataLayers = Field(default_factory=MetadataLayers)
    ai_result: dict[str, Any] = Field(default_factory=dict)
    human_overrides: dict[str, Any] = Field(default_factory=dict)
    approved_at: datetime = Field(default_factory=utc_now)


__all__ = [
    "ApprovedIntelligence",
    "MetadataLayers",
    "ReviewDecision",
    "ReviewStatus",
    "ReviewTaskRecord",
]
