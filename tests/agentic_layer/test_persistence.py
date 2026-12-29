"""Repository behaviour, with an emphasis on idempotent writes."""

from __future__ import annotations

from agentic_layer.events.schemas import DocumentCanonicalizedEvent
from agentic_layer.graph.runner import AgenticGraphRunner
from agentic_layer.schemas.review import (
    ApprovedIntelligence,
    MetadataLayers,
    ReviewDecision,
)
from agentic_layer.workflow.container import Container


async def test_processing_run_is_created_once(
    container: Container, event: DocumentCanonicalizedEvent
) -> None:
    first, created_first = await container.runs.get_or_create(event)
    second, created_second = await container.runs.get_or_create(event)

    assert created_first is True and created_second is False
    assert first.run_id == second.run_id
    assert second.attempt == 2, "replays increment the attempt counter"


async def test_agent_result_upsert_does_not_duplicate(
    container: Container, event: DocumentCanonicalizedEvent
) -> None:
    await container.runs.get_or_create(event)
    result = await AgenticGraphRunner(container.graph_deps).run(event)

    await container.results.save(result)
    await container.results.save(result)

    stored = await container.results.latest_for_run(event.run_id)
    assert stored is not None
    assert stored.total_tokens == result.token_usage.total_tokens
    assert stored.graph_version == result.graph_version


async def test_review_task_reuses_deterministic_id(
    container: Container, event: DocumentCanonicalizedEvent
) -> None:
    await container.runs.get_or_create(event)
    result = await AgenticGraphRunner(container.graph_deps).run(event)

    first = await container.reviews.create_for_result(result)
    second = await container.reviews.create_for_result(result)
    assert first.review_id == second.review_id

    pending = await container.reviews.list_pending(tenant_id=event.tenant_id)
    assert len(pending) == 1

    completed = await container.reviews.complete(
        review_id=first.review_id,
        decision=ReviewDecision.APPROVED_WITH_EDITS,
        reviewer_id="r1",
        human_edits={"title": "Corrected"},
    )
    assert completed is not None and completed.human_edits["title"] == "Corrected"
    assert await container.reviews.list_pending() == []


async def test_approved_intelligence_upsert_keyed_by_run(
    container: Container, event: DocumentCanonicalizedEvent
) -> None:
    record = ApprovedIntelligence(
        intelligence_id="int-1",
        run_id=event.run_id,
        document_id=event.document_id,
        tenant_id=event.tenant_id,
        canonical_uri=event.canonical_uri,
        document_type="invoice",
        metadata_layers=MetadataLayers(source_metadata={"title": "T"}),
    )
    await container.approvals.save(record)
    await container.approvals.save(record.model_copy(update={"risk_score": 0.42}))

    stored = await container.approvals.get_by_run(event.run_id)
    assert stored is not None
    assert stored.risk_score == 0.42
    assert stored.pipeline_version


async def test_metadata_layer_resolution_order() -> None:
    layers = MetadataLayers(
        source_metadata={"title": "source", "author": "a"},
        deterministic_metadata={"page_count": 2},
        agent_extracted_metadata={"title": "extracted"},
        agent_enriched_metadata={"topics": ["x"]},
        human_approved_metadata={"title": "human"},
    )
    effective = layers.effective()
    assert effective["title"] == "human"
    assert effective["author"] == "a"
    assert effective["page_count"] == 2
    assert layers.agent_extracted_metadata["title"] == "extracted", "layers stay intact"


async def test_emitted_event_store_deduplicates(container: Container) -> None:
    assert await container.events.already_emitted("evt-1") is False
    await container.events.mark_emitted(event_id="evt-1", event_name="x", run_id="r")
    await container.events.mark_emitted(event_id="evt-1", event_name="x", run_id="r")
    assert await container.events.already_emitted("evt-1") is True
