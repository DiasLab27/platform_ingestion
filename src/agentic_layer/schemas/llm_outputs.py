"""What the model is allowed to return.

Drafts are deliberately narrower than the final result contracts: deterministic
code folds a draft plus verified signals into the persisted result, so the model
can never set fields like `risk_score` or `disposition` by itself.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from agentic_layer.schemas.results import ComplianceFinding, StrictResult


class ClassificationDraft(StrictResult):
    document_type: str = Field(min_length=1, max_length=120)
    category: str = Field(min_length=1, max_length=120)
    tags: list[str] = Field(default_factory=list, max_length=25)
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[str] = Field(default_factory=list, max_length=10)


class EntityDraft(StrictResult):
    name: str = Field(min_length=1, max_length=200)
    entity_type: Literal["organization", "person", "product", "location", "other"] = "other"


class MetadataDraft(StrictResult):
    title: str | None = Field(default=None, max_length=500)
    business_domain: str | None = Field(default=None, max_length=120)
    department: str | None = Field(default=None, max_length=120)
    owner: str | None = Field(default=None, max_length=200)
    language: str | None = Field(default=None, max_length=16)
    entities: list[EntityDraft] = Field(default_factory=list, max_length=50)
    dates: list[str] = Field(default_factory=list, max_length=25)
    products: list[str] = Field(default_factory=list, max_length=25)
    locations: list[str] = Field(default_factory=list, max_length=25)
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class QualityAssessment(StrictResult):
    semantic_score: float = Field(ge=0.0, le=1.0)
    extraction_complete: bool = True
    ocr_problem: bool = False
    missing_content_suspected: bool = False
    tables_suspicious: bool = False
    issues: list[str] = Field(default_factory=list, max_length=25)
    recommendation: Literal["PASS", "REPROCESS", "HUMAN_REVIEW"] = "PASS"


class ComplianceAssessment(StrictResult):
    confirmed_findings: list[ComplianceFinding] = Field(default_factory=list, max_length=200)
    additional_findings: list[ComplianceFinding] = Field(default_factory=list, max_length=50)
    false_positive_samples: list[str] = Field(default_factory=list, max_length=50)
    notes: str = Field(default="", max_length=2000)


class EnrichmentDraft(StrictResult):
    organizations: list[str] = Field(default_factory=list, max_length=50)
    products: list[str] = Field(default_factory=list, max_length=50)
    regions: list[str] = Field(default_factory=list, max_length=50)
    topics: list[str] = Field(default_factory=list, max_length=50)
    summary: str = Field(default="", max_length=4000)


__all__ = [
    "ClassificationDraft",
    "ComplianceAssessment",
    "EnrichmentDraft",
    "EntityDraft",
    "MetadataDraft",
    "QualityAssessment",
]
