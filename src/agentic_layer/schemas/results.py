"""Typed AI outputs. Every LLM response is validated against one of these models."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agentic_layer.events.schemas import utc_now


class StrictResult(BaseModel):
    """Base for model-generated structures: unknown keys are a validation failure."""

    model_config = ConfigDict(extra="forbid")


class QualityRecommendation(StrEnum):
    PASS = "PASS"
    REPROCESS = "REPROCESS"
    HUMAN_REVIEW = "HUMAN_REVIEW"


class ComplianceDisposition(StrEnum):
    ALLOW = "ALLOW"
    REDACT = "REDACT"
    REVIEW = "REVIEW"
    QUARANTINE = "QUARANTINE"


class Disposition(StrEnum):
    """Overall recommendation LangGraph hands to the business workflow."""

    AUTO_APPROVE = "AUTO_APPROVE"
    HUMAN_REVIEW = "HUMAN_REVIEW"
    REPROCESS = "REPROCESS"
    QUARANTINE = "QUARANTINE"


class Severity(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------
class ClassificationResult(StrictResult):
    document_type: str = Field(min_length=1, max_length=120)
    category: str = Field(min_length=1, max_length=120)
    taxonomy_path: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list, max_length=25)
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[str] = Field(default_factory=list, max_length=10)
    in_taxonomy: bool = True
    attempts: int = Field(default=1, ge=1)


# ---------------------------------------------------------------------------
# Metadata
# ---------------------------------------------------------------------------
class ExtractedEntity(StrictResult):
    name: str = Field(min_length=1, max_length=200)
    entity_type: Literal["organization", "person", "product", "location", "other"] = "other"
    resolved_id: str | None = None
    resolved: bool = False
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class MetadataResult(StrictResult):
    title: str | None = Field(default=None, max_length=500)
    business_domain: str | None = Field(default=None, max_length=120)
    department: str | None = Field(default=None, max_length=120)
    owner: str | None = Field(default=None, max_length=200)
    language: str | None = Field(default=None, max_length=16)
    entities: list[ExtractedEntity] = Field(default_factory=list, max_length=50)
    dates: list[str] = Field(default_factory=list, max_length=25)
    products: list[str] = Field(default_factory=list, max_length=25)
    locations: list[str] = Field(default_factory=list, max_length=25)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    attempts: int = Field(default=1, ge=1)


class ValidationIssue(StrictResult):
    field: str
    message: str
    severity: Severity = Severity.MEDIUM


class ValidationReport(StrictResult):
    valid: bool
    issues: list[ValidationIssue] = Field(default_factory=list)
    unresolved_critical_fields: list[str] = Field(default_factory=list)

    @property
    def repairable(self) -> bool:
        return not self.valid and bool(self.issues)


# ---------------------------------------------------------------------------
# Quality
# ---------------------------------------------------------------------------
class QualityResult(StrictResult):
    score: float = Field(ge=0.0, le=1.0)
    extraction_complete: bool = True
    ocr_problem: bool = False
    missing_content_suspected: bool = False
    tables_suspicious: bool = False
    issues: list[str] = Field(default_factory=list, max_length=25)
    recommendation: QualityRecommendation = QualityRecommendation.PASS
    deterministic_score: float = Field(default=0.0, ge=0.0, le=1.0)
    semantic_score: float = Field(default=0.0, ge=0.0, le=1.0)


# ---------------------------------------------------------------------------
# Compliance / PII
# ---------------------------------------------------------------------------
class ComplianceFinding(StrictResult):
    type: str = Field(min_length=1, max_length=80)
    severity: Severity = Severity.MEDIUM
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    location: str = Field(default="", max_length=200)
    recommended_action: str = Field(default="review", max_length=120)
    detector: Literal["regex", "ner", "secret", "llm"] = "regex"
    redacted_sample: str = Field(default="", max_length=120)


class ComplianceResult(StrictResult):
    contains_pii: bool = False
    contains_secrets: bool = False
    findings: list[ComplianceFinding] = Field(default_factory=list, max_length=200)
    risk_score: float = Field(default=0.0, ge=0.0, le=1.0)
    disposition: ComplianceDisposition = ComplianceDisposition.ALLOW
    policy_version: str = ""


# ---------------------------------------------------------------------------
# Enrichment
# ---------------------------------------------------------------------------
class EnrichmentResult(StrictResult):
    organizations: list[str] = Field(default_factory=list, max_length=50)
    products: list[str] = Field(default_factory=list, max_length=50)
    regions: list[str] = Field(default_factory=list, max_length=50)
    topics: list[str] = Field(default_factory=list, max_length=50)
    linked_entity_ids: list[str] = Field(default_factory=list, max_length=100)
    related_document_ids: list[str] = Field(default_factory=list, max_length=25)
    summary: str = Field(default="", max_length=4000)
    enriched_metadata: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Terminal contract
# ---------------------------------------------------------------------------
class TokenUsage(StrictResult):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_usd: float = 0.0
    llm_calls: int = 0

    def merged(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
            cost_usd=round(self.cost_usd + other.cost_usd, 6),
            llm_calls=self.llm_calls + other.llm_calls,
        )


class AgenticResult(BaseModel):
    """What LangGraph terminates with. Business approval starts after this."""

    model_config = ConfigDict(extra="forbid")

    document_id: str
    run_id: str
    tenant_id: str = "default"
    classification: ClassificationResult
    metadata: MetadataResult
    quality: QualityResult
    compliance: ComplianceResult
    enrichment: EnrichmentResult
    risk_score: float = Field(ge=0.0, le=1.0)
    recommended_disposition: Disposition = Disposition.HUMAN_REVIEW
    review_reasons: list[str] = Field(default_factory=list)
    requires_reprocessing: bool = False
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    latency_ms: int = 0
    graph_version: str = ""
    agent_version: str = ""
    prompt_version: str = ""
    model_name: str = ""
    input_hash: str = ""
    completed_at: datetime = Field(default_factory=utc_now)


__all__ = [
    "AgenticResult",
    "ClassificationResult",
    "ComplianceDisposition",
    "ComplianceFinding",
    "ComplianceResult",
    "Disposition",
    "EnrichmentResult",
    "ExtractedEntity",
    "MetadataResult",
    "QualityRecommendation",
    "QualityResult",
    "Severity",
    "StrictResult",
    "TokenUsage",
    "ValidationIssue",
    "ValidationReport",
]
