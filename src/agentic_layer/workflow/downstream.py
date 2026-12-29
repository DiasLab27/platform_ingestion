"""Downstream consumers of `document.approved`.

Each is an independent, idempotent handler. They are deliberately *not* graph
nodes: a vector-store outage must not re-run reasoning, and each one retries on
its own schedule under its own Inngest function.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Protocol

from agentic_layer.events.schemas import DocumentApprovedEvent
from agentic_layer.persistence.repositories import ApprovedIntelligenceRepository

logger = logging.getLogger(__name__)


class DownstreamConsumer(Protocol):
    name: str

    async def handle(self, event: DocumentApprovedEvent) -> dict[str, Any]: ...


@dataclass
class VectorIndexer:
    """UPSERT by (tenant_id, document_id): replays overwrite, never duplicate."""

    name: str = "vector-indexing"
    index: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    approvals: ApprovedIntelligenceRepository | None = None

    async def handle(self, event: DocumentApprovedEvent) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "document_id": event.document_id,
            "intelligence_id": event.intelligence_id,
            "canonical_uri": event.canonical_uri,
            "document_type": event.document_type,
        }
        if self.approvals is not None:
            record = await self.approvals.get_by_run(event.run_id)
            if record is not None:
                payload["summary"] = (record.metadata_layers or {}).get(
                    "agent_enriched_metadata", {}
                ).get("summary", "")
                payload["taxonomy_path"] = record.taxonomy_path
        self.index[(event.tenant_id, event.document_id)] = payload
        logger.info("vector.upsert document_id=%s", event.document_id)
        return {"indexed": True, "vectors": 1}


@dataclass
class OpenMetadataSynchronizer:
    """Catalog sync. Real implementation calls the OpenMetadata REST API."""

    name: str = "catalog-sync"
    entities: dict[str, dict[str, Any]] = field(default_factory=dict)
    approvals: ApprovedIntelligenceRepository | None = None

    async def handle(self, event: DocumentApprovedEvent) -> dict[str, Any]:
        entity = {
            "fully_qualified_name": f"documents.{event.tenant_id}.{event.document_id}",
            "document_type": event.document_type,
            "risk_score": event.risk_score,
            "intelligence_id": event.intelligence_id,
            "approval_mode": event.approval_mode,
        }
        if self.approvals is not None:
            record = await self.approvals.get_by_run(event.run_id)
            if record is not None:
                entity["tags"] = record.taxonomy_path
                entity["owner"] = (record.metadata_layers or {}).get(
                    "agent_extracted_metadata", {}
                ).get("owner")
        self.entities[entity["fully_qualified_name"]] = entity
        logger.info("catalog.sync fqn=%s", entity["fully_qualified_name"])
        return {"synchronized": True}


@dataclass
class DeltaWriter:
    """Final analytics write; keyed for idempotent MERGE semantics."""

    name: str = "delta-write"
    rows: dict[str, dict[str, Any]] = field(default_factory=dict)

    async def handle(self, event: DocumentApprovedEvent) -> dict[str, Any]:
        self.rows[event.intelligence_id] = {
            "intelligence_id": event.intelligence_id,
            "document_id": event.document_id,
            "tenant_id": event.tenant_id,
            "document_type": event.document_type,
            "risk_score": event.risk_score,
            "approved_at": event.occurred_at.isoformat(),
        }
        return {"written": True}


@dataclass
class Notifier:
    name: str = "notifications"
    sent: list[dict[str, Any]] = field(default_factory=list)

    async def handle(self, event: DocumentApprovedEvent) -> dict[str, Any]:
        message = {
            "channel": f"tenant-{event.tenant_id}",
            "text": (
                f"Document {event.document_id} approved "
                f"({event.approval_mode}, risk={event.risk_score:.2f})"
            ),
        }
        self.sent.append(message)
        return {"notified": True}


__all__ = [
    "DeltaWriter",
    "DownstreamConsumer",
    "Notifier",
    "OpenMetadataSynchronizer",
    "VectorIndexer",
]
