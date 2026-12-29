"""Routing policies: every conditional path and every loop bound."""

from __future__ import annotations

from agentic_layer.config import Settings
from agentic_layer.graph import routing
from agentic_layer.graph.state import DocumentState


def _settings() -> Settings:
    return Settings(environment="test", max_classification_retries=1, max_metadata_attempts=2)


def test_low_confidence_classification_retries_once() -> None:
    settings = _settings()
    state = DocumentState(classification={"confidence": 0.2}, classification_retry_count=1)
    assert routing.route_after_classification(state, settings) == routing.RETRY_CLASSIFICATION

    state["classification_retry_count"] = 2
    assert routing.route_after_classification(state, settings) == routing.CONTINUE_TO_METADATA


def test_confident_classification_moves_on() -> None:
    state = DocumentState(classification={"confidence": 0.91}, classification_retry_count=1)
    assert routing.route_after_classification(state, _settings()) == routing.CONTINUE_TO_METADATA


def test_metadata_repair_is_capped() -> None:
    settings = _settings()
    invalid = DocumentState(metadata_validation={"valid": False}, metadata_retry_count=1)
    assert routing.route_after_metadata_validation(invalid, settings) == routing.REPAIR_METADATA

    exhausted = DocumentState(metadata_validation={"valid": False}, metadata_retry_count=2)
    assert (
        routing.route_after_metadata_validation(exhausted, settings)
        == routing.CONTINUE_TO_QUALITY
    )


def test_valid_metadata_skips_repair() -> None:
    state = DocumentState(metadata_validation={"valid": True}, metadata_retry_count=1)
    assert routing.route_after_metadata_validation(state, _settings()) == (
        routing.CONTINUE_TO_QUALITY
    )


def test_reprocess_short_circuits_to_finalize() -> None:
    state = DocumentState(quality={"recommendation": "REPROCESS"})
    assert routing.route_after_quality(state) == routing.GO_TO_FINALIZE


def test_healthy_quality_continues_to_compliance() -> None:
    state = DocumentState(quality={"recommendation": "PASS"}, requires_reprocessing=False)
    assert routing.route_after_quality(state) == routing.CONTINUE_TO_COMPLIANCE


def test_quarantine_skips_enrichment() -> None:
    quarantined = DocumentState(compliance={"disposition": "QUARANTINE"})
    assert routing.route_after_compliance(quarantined) == routing.GO_TO_FINALIZE

    allowed = DocumentState(compliance={"disposition": "ALLOW"})
    assert routing.route_after_compliance(allowed) == routing.CONTINUE_TO_ENRICHMENT
