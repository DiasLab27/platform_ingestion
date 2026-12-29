"""Typed event contracts and idempotency keys shared across Dagster/Inngest."""

from agentic_layer.events.keys import make_event_id, make_idempotency_key, make_run_id
from agentic_layer.events.names import EventName
from agentic_layer.events.schemas import (
    AgenticCompletedEvent,
    CatalogSyncRequestedEvent,
    DocumentApprovedEvent,
    DocumentCanonicalizedEvent,
    DocumentLineage,
    DocumentRejectedEvent,
    IndexingRequestedEvent,
    ReprocessRequestedEvent,
    ReviewCompletedEvent,
    ReviewRequestedEvent,
)

__all__ = [
    "AgenticCompletedEvent",
    "CatalogSyncRequestedEvent",
    "DocumentApprovedEvent",
    "DocumentCanonicalizedEvent",
    "DocumentLineage",
    "DocumentRejectedEvent",
    "EventName",
    "IndexingRequestedEvent",
    "ReprocessRequestedEvent",
    "ReviewCompletedEvent",
    "ReviewRequestedEvent",
    "make_event_id",
    "make_idempotency_key",
    "make_run_id",
]
