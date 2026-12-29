"""Event contracts, deterministic keys and idempotent Dagster handoff."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from agentic_layer.dagster_handoff.emitter import (
    CanonicalizedEventEmitter,
    build_canonicalized_event,
    deterministic_quality_score,
)
from agentic_layer.events.keys import make_event_id, make_idempotency_key, make_run_id
from agentic_layer.events.publisher import (
    IdempotentEventPublisher,
    InMemoryEmittedEventStore,
    InMemoryEventPublisher,
)
from agentic_layer.events.schemas import DocumentCanonicalizedEvent, parse_event


def test_idempotency_key_is_stable_and_input_sensitive() -> None:
    first = make_idempotency_key(document_id="doc", checksum_sha256="abc", pipeline_version="1")
    second = make_idempotency_key(document_id="doc", checksum_sha256="abc", pipeline_version="1")
    different = make_idempotency_key(
        document_id="doc", checksum_sha256="abc", pipeline_version="2"
    )
    assert first == second
    assert first != different
    assert make_run_id(idempotency_key=first) == make_run_id(idempotency_key=second)


def test_event_rejects_unknown_fields(event: DocumentCanonicalizedEvent) -> None:
    payload = event.model_dump(mode="json")
    payload["surprise"] = "nope"
    with pytest.raises(ValidationError):
        DocumentCanonicalizedEvent.model_validate(payload)


def test_parse_event_round_trip(event: DocumentCanonicalizedEvent) -> None:
    parsed = parse_event("document.canonicalized", event.model_dump(mode="json"))
    assert isinstance(parsed, DocumentCanonicalizedEvent)
    assert parsed.run_id == event.run_id


def test_event_carries_references_not_content(event: DocumentCanonicalizedEvent) -> None:
    serialized = json.dumps(event.model_dump(mode="json"))
    assert "Conveyor belt" not in serialized
    assert event.canonical_uri.endswith(".json")


def test_deterministic_quality_score_reflects_report(sample_canonical: dict[str, Any]) -> None:
    good = deterministic_quality_score(sample_canonical)
    degraded = dict(sample_canonical)
    degraded["quality_report"] = {"outcome": "fail", "checks": [], "summary": ""}
    degraded["pages"] = [{"page_number": 1, "char_count": 0, "has_usable_text": False}]
    assert good > deterministic_quality_score(degraded)


async def test_emitter_is_idempotent(
    canonical_path: Path, sample_canonical: dict[str, Any]
) -> None:
    transport = InMemoryEventPublisher()
    publisher = IdempotentEventPublisher(
        transport=transport, store=InMemoryEmittedEventStore()
    )
    emitter = CanonicalizedEventEmitter(publisher=publisher, tenant_id="t1")

    first = await emitter.emit_from_path(canonical_path)
    second = await emitter.emit_from_path(canonical_path)

    assert first.run_id == second.run_id
    assert len(transport.events) == 1, "replay must not re-emit the handoff event"


def test_event_id_is_derived_from_name_and_key() -> None:
    key = make_idempotency_key(document_id="d", checksum_sha256="c", pipeline_version="1")
    assert make_event_id(event_name="document.approved", idempotency_key=key) != make_event_id(
        event_name="document.rejected", idempotency_key=key
    )


def test_build_event_uses_canonical_metadata(
    sample_canonical: dict[str, Any], canonical_path: Path
) -> None:
    event = build_canonicalized_event(
        canonical=sample_canonical,
        tenant_id="t1",
        canonical_uri=canonical_path.as_uri(),
    )
    assert event.page_count == 2
    assert event.lineage.parser_used == "docling"
    assert event.metadata["block_count"] == 6
