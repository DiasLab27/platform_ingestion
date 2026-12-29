"""Conditional routing.

Pure functions of state — no I/O, no model calls — so every path is unit-testable
and every loop is provably bounded.
"""

from __future__ import annotations

from agentic_layer.config import Settings
from agentic_layer.graph.state import DocumentState
from agentic_layer.schemas.results import ComplianceDisposition, QualityRecommendation

RETRY_CLASSIFICATION = "retry_classification"
CONTINUE_TO_METADATA = "metadata"
REPAIR_METADATA = "metadata_repair"
CONTINUE_TO_QUALITY = "quality"
CONTINUE_TO_COMPLIANCE = "compliance"
CONTINUE_TO_ENRICHMENT = "enrichment"
GO_TO_FINALIZE = "finalize"


def route_after_classification(state: DocumentState, settings: Settings) -> str:
    """One extra attempt when confidence is low; never more."""
    classification = state.get("classification") or {}
    confidence = float(classification.get("confidence", 0.0))
    attempts = int(state.get("classification_retry_count", 0))
    threshold = settings.thresholds.classification_confidence_threshold
    if confidence < threshold and attempts <= settings.max_classification_retries:
        return RETRY_CLASSIFICATION
    return CONTINUE_TO_METADATA


def route_after_metadata_validation(state: DocumentState, settings: Settings) -> str:
    """Repair only while attempts remain; otherwise let policy flag it for review."""
    report = state.get("metadata_validation") or {}
    if report.get("valid", False):
        return CONTINUE_TO_QUALITY
    attempts = int(state.get("metadata_retry_count", 0))
    if attempts < settings.max_metadata_attempts:
        return REPAIR_METADATA
    return CONTINUE_TO_QUALITY


def route_after_quality(state: DocumentState) -> str:
    """A document that must be re-ingested is not worth enriching."""
    quality = state.get("quality") or {}
    if quality.get("recommendation") == QualityRecommendation.REPROCESS.value:
        return GO_TO_FINALIZE
    if state.get("requires_reprocessing"):
        return GO_TO_FINALIZE
    return CONTINUE_TO_COMPLIANCE


def route_after_compliance(state: DocumentState) -> str:
    """Quarantined content is never sent to retrieval/enrichment backends."""
    compliance = state.get("compliance") or {}
    if compliance.get("disposition") == ComplianceDisposition.QUARANTINE.value:
        return GO_TO_FINALIZE
    return CONTINUE_TO_ENRICHMENT


__all__ = [
    "CONTINUE_TO_COMPLIANCE",
    "CONTINUE_TO_ENRICHMENT",
    "CONTINUE_TO_METADATA",
    "CONTINUE_TO_QUALITY",
    "GO_TO_FINALIZE",
    "REPAIR_METADATA",
    "RETRY_CLASSIFICATION",
    "route_after_classification",
    "route_after_compliance",
    "route_after_metadata_validation",
    "route_after_quality",
]
