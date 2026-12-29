"""Composition root.

One place where settings, database, tools, model, graph and workflow are wired
together. Everything else takes its dependencies as constructor arguments.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from agentic_layer.config import Settings, get_settings
from agentic_layer.events.publisher import (
    EventPublisher,
    IdempotentEventPublisher,
    InMemoryEventPublisher,
    InngestEventPublisher,
)
from agentic_layer.graph.checkpointer import checkpointer_context
from agentic_layer.graph.deps import GraphDeps
from agentic_layer.graph.runner import AgenticGraphRunner
from agentic_layer.llm.client import LLMClient
from agentic_layer.observability.tracing import configure_tracing, flush_tracing
from agentic_layer.persistence.database import Database
from agentic_layer.persistence.repositories import (
    AgentResultRepository,
    ApprovedIntelligenceRepository,
    EmittedEventRepository,
    ProcessingRunRepository,
    ReviewTaskRepository,
)
from agentic_layer.policy.review_policy import ReviewPolicy
from agentic_layer.rate_limit import RateLimiter
from agentic_layer.search import PgVectorIndex, build_embedder
from agentic_layer.tools import Toolbox
from agentic_layer.workflow.downstream import (
    DeltaWriter,
    Notifier,
    OpenMetadataSynchronizer,
    VectorIndexer,
)
from agentic_layer.workflow.service import AgenticWorkflowService


@dataclass(slots=True)
class Container:
    settings: Settings
    database: Database
    graph_deps: GraphDeps
    graph_runner: AgenticGraphRunner
    workflow: AgenticWorkflowService
    runs: ProcessingRunRepository
    results: AgentResultRepository
    reviews: ReviewTaskRepository
    approvals: ApprovedIntelligenceRepository
    events: EmittedEventRepository
    publisher: IdempotentEventPublisher
    transport: EventPublisher
    search_index: PgVectorIndex
    vector_indexer: VectorIndexer
    catalog_sync: OpenMetadataSynchronizer
    delta_writer: DeltaWriter
    notifier: Notifier
    rate_limiter: RateLimiter


@asynccontextmanager
async def build_container(
    *,
    settings: Settings | None = None,
    llm: LLMClient | None = None,
    toolbox: Toolbox | None = None,
    transport: EventPublisher | None = None,
) -> AsyncIterator[Container]:
    """Build every dependency and tear it down cleanly."""
    resolved = settings or get_settings()
    configure_tracing(
        enabled=resolved.otel_enabled,
        endpoint=resolved.otel_endpoint,
        service_name=resolved.otel_service_name,
    )

    database = Database(resolved.database_url)
    try:
        await database.verify_schema()
    except BaseException:
        await database.dispose()
        raise

    runs = ProcessingRunRepository(database)
    results = AgentResultRepository(database)
    reviews = ReviewTaskRepository(database)
    approvals = ApprovedIntelligenceRepository(database)
    emitted = EmittedEventRepository(database)

    event_transport = transport or (
        InngestEventPublisher(
            base_url=resolved.inngest_base_url, event_key=resolved.inngest_event_key
        )
        if resolved.environment != "test"
        else InMemoryEventPublisher()
    )
    publisher = IdempotentEventPublisher(transport=event_transport, store=emitted)

    search_index = PgVectorIndex(
        database, build_embedder(resolved), min_score=resolved.search_min_score
    )
    graph_deps = GraphDeps.build(
        settings=resolved,
        llm=llm,
        toolbox=toolbox
        or Toolbox.build(
            document_root=resolved.document_root,
            storage_options=resolved.storage_options,
            semantic_index=search_index,
        ),
    )

    async with checkpointer_context(resolved) as checkpointer:
        graph_runner = AgenticGraphRunner(graph_deps, checkpointer=checkpointer)
        workflow = AgenticWorkflowService(
            graph_runner=graph_runner,
            runs=runs,
            results=results,
            reviews=reviews,
            approvals=approvals,
            policy=ReviewPolicy(resolved.thresholds),
        )
        try:
            yield Container(
                settings=resolved,
                database=database,
                graph_deps=graph_deps,
                graph_runner=graph_runner,
                workflow=workflow,
                runs=runs,
                results=results,
                reviews=reviews,
                approvals=approvals,
                events=emitted,
                publisher=publisher,
                transport=event_transport,
                search_index=search_index,
                vector_indexer=VectorIndexer(
                    approvals=approvals,
                    documents=graph_deps.toolbox.document_store,
                    index=search_index,
                ),
                catalog_sync=OpenMetadataSynchronizer(approvals=approvals),
                delta_writer=DeltaWriter(),
                notifier=Notifier(),
                rate_limiter=RateLimiter(resolved.review_api_requests_per_minute),
            )
        finally:
            flush_tracing()
            await database.dispose()


__all__ = ["Container", "build_container"]
