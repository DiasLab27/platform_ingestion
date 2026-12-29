"""Inngest functions.

Thin bindings only: every function validates its event, resolves the container
and delegates to `AgenticWorkflowService` or a downstream consumer. Business
logic never lives in this module, which is what keeps it testable without a
running Inngest server.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import inngest

from agentic_layer.config import get_settings
from agentic_layer.events.names import EventName
from agentic_layer.events.schemas import DocumentApprovedEvent, DocumentCanonicalizedEvent
from agentic_layer.workflow.container import Container
from agentic_layer.workflow.steps import InngestStepRunner

logger = logging.getLogger(__name__)

ContainerProvider = Callable[[], Container]


def _step(ctx: Any, step: Any | None) -> Any:
    """Support both the (ctx, step) and (ctx) SDK signatures."""
    return step if step is not None else ctx.step


def register_functions(
    client: inngest.Inngest,
    get_container: ContainerProvider,
) -> list[Any]:
    """Create every function bound to a container provider."""
    settings = get_settings()

    @client.create_function(
        fn_id="agentic-pipeline",
        name="Agentic document intelligence",
        trigger=inngest.TriggerEvent(event=EventName.DOCUMENT_CANONICALIZED.value),
        retries=3,
        # Defense in depth: the outbox dedupes emission, this dedupes execution.
        idempotency="event.data.idempotency_key",
        concurrency=[inngest.Concurrency(limit=8, key="event.data.tenant_id")],
    )
    async def agentic_pipeline(ctx: inngest.Context, step: Any = None) -> dict[str, Any]:
        # 1. Validate the event before anything else touches it.
        event = DocumentCanonicalizedEvent.model_validate(ctx.event.data)
        container = get_container()
        outcome = await container.workflow.execute(event, InngestStepRunner(_step(ctx, step)))
        return {
            "run_id": outcome.run_id,
            "status": outcome.status,
            "disposition": outcome.disposition,
            "risk_score": outcome.risk_score,
            "review_id": outcome.review_id,
            "intelligence_id": outcome.intelligence_id,
        }

    @client.create_function(
        fn_id="document-vector-indexing",
        name="Index approved document",
        trigger=inngest.TriggerEvent(event=EventName.APPROVED.value),
        retries=5,
    )
    async def vector_indexing(ctx: inngest.Context, step: Any = None) -> dict[str, Any]:
        event = DocumentApprovedEvent.model_validate(ctx.event.data)
        container = get_container()
        return await _step(ctx, step).run(
            "vector-upsert", lambda: container.vector_indexer.handle(event)
        )

    @client.create_function(
        fn_id="document-catalog-sync",
        name="Synchronize OpenMetadata",
        trigger=inngest.TriggerEvent(event=EventName.APPROVED.value),
        retries=5,
    )
    async def catalog_sync(ctx: inngest.Context, step: Any = None) -> dict[str, Any]:
        event = DocumentApprovedEvent.model_validate(ctx.event.data)
        container = get_container()
        return await _step(ctx, step).run(
            "catalog-upsert", lambda: container.catalog_sync.handle(event)
        )

    @client.create_function(
        fn_id="document-delta-write",
        name="Write final Delta record",
        trigger=inngest.TriggerEvent(event=EventName.APPROVED.value),
        retries=5,
    )
    async def delta_write(ctx: inngest.Context, step: Any = None) -> dict[str, Any]:
        event = DocumentApprovedEvent.model_validate(ctx.event.data)
        container = get_container()
        return await _step(ctx, step).run(
            "delta-merge", lambda: container.delta_writer.handle(event)
        )

    @client.create_function(
        fn_id="document-notifications",
        name="Notify stakeholders",
        trigger=inngest.TriggerEvent(event=EventName.APPROVED.value),
        retries=2,
    )
    async def notifications(ctx: inngest.Context, step: Any = None) -> dict[str, Any]:
        event = DocumentApprovedEvent.model_validate(ctx.event.data)
        container = get_container()
        return await _step(ctx, step).run(
            "send-notification", lambda: container.notifier.handle(event)
        )

    @client.create_function(
        fn_id="document-reprocess-handoff",
        name="Hand reprocessing back to Dagster",
        trigger=inngest.TriggerEvent(event=EventName.REPROCESS_REQUESTED.value),
        retries=3,
    )
    async def reprocess_handoff(ctx: inngest.Context, step: Any = None) -> dict[str, Any]:
        # Dagster owns re-parsing; this function only signals it.
        data = dict(ctx.event.data)
        logger.warning(
            "reprocess.requested document_id=%s reason=%s",
            data.get("document_id"),
            data.get("reason"),
        )
        return {"handed_off": True, "target": "dagster", "environment": settings.environment}

    return [
        agentic_pipeline,
        vector_indexing,
        catalog_sync,
        delta_write,
        notifications,
        reprocess_handoff,
    ]


__all__ = ["register_functions"]
