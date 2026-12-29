"""Dagster wiring example.

Import this module only from a Dagster code location; `dagster` is an optional
dependency of this package. The asset deliberately does nothing except publish
the handoff event — canonicalization itself stays in the existing pipeline.
"""

from __future__ import annotations

import asyncio
from typing import Any

from agentic_layer.config import get_settings
from agentic_layer.dagster_handoff.emitter import CanonicalizedEventEmitter
from agentic_layer.events.publisher import (
    IdempotentEventPublisher,
    InngestEventPublisher,
)
from agentic_layer.persistence.database import Database
from agentic_layer.persistence.repositories import EmittedEventRepository
from agentic_layer.production import handoff_problems, require_safe

try:  # pragma: no cover - exercised only inside a Dagster process
    from dagster import AssetExecutionContext, MetadataValue, Output, asset
except ImportError:  # pragma: no cover
    raise ImportError(
        "Dagster is not installed. Install it with: pip install 'agentic-layer[all]' dagster"
    ) from None


def _emitter(database: Database) -> CanonicalizedEventEmitter:
    settings = get_settings()
    transport = InngestEventPublisher(
        base_url=settings.inngest_base_url,
        event_key=settings.inngest_event_key,
    )
    publisher = IdempotentEventPublisher(
        transport=transport,
        store=EmittedEventRepository(database),
    )
    return CanonicalizedEventEmitter(publisher=publisher)


@asset(
    name="agentic_handoff",
    description="Emits document.canonicalized after canonical persistence succeeds.",
    required_resource_keys=set(),
)
def agentic_handoff(
    context: AssetExecutionContext,
    canonical_document: dict[str, Any],
) -> Output[dict[str, str]]:
    """Upstream asset must return the persisted canonical document as a dict.

    Expected keys in `canonical_document`: the serialized `CanonicalDocument`
    plus `canonical_uri` (and optionally `text_uri`, `tenant_id`).
    """
    settings = get_settings()
    require_safe(settings, handoff_problems(settings))
    database = Database(settings.database_url)

    async def _run() -> dict[str, str]:
        await database.verify_schema()
        emitter = _emitter(database)
        try:
            event = await emitter.emit_from_dict(
                canonical_document["canonical"],
                canonical_uri=canonical_document["canonical_uri"],
                source_uri=canonical_document.get("source_uri"),
                text_uri=canonical_document.get("text_uri"),
                tenant_id=canonical_document.get("tenant_id"),
            )
        finally:
            await database.dispose()
        return {
            "document_id": event.document_id,
            "run_id": event.run_id,
            "idempotency_key": event.idempotency_key,
        }

    result = asyncio.run(_run())
    context.log.info("Emitted document.canonicalized for run %s", result["run_id"])
    return Output(
        result,
        metadata={
            "document_id": MetadataValue.text(result["document_id"]),
            "run_id": MetadataValue.text(result["run_id"]),
            "event": MetadataValue.text("document.canonicalized"),
        },
    )


__all__ = ["agentic_handoff"]
