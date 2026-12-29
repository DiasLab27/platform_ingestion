"""Workflow tests: approval, review/resume, rejection, reprocessing, idempotency."""

from __future__ import annotations

import copy
from typing import Any

from sqlalchemy import func, select

from agentic_layer.config import Settings, Thresholds
from agentic_layer.dagster_handoff.emitter import build_canonicalized_event
from agentic_layer.events.keys import make_review_id
from agentic_layer.events.publisher import InMemoryEventPublisher
from agentic_layer.events.schemas import DocumentCanonicalizedEvent
from agentic_layer.llm.client import StubLLMClient
from agentic_layer.persistence.models import DocumentPassage
from agentic_layer.schemas.review import ReviewDecision, ReviewStatus
from agentic_layer.tools import Toolbox
from agentic_layer.workflow.container import Container, build_container
from agentic_layer.workflow.steps import LocalStepRunner


def _decision_inbox(run_id: str, decision: str, **extra: Any) -> dict[str, dict[str, Any]]:
    review_id = make_review_id(run_id=run_id)
    return {
        f"document.review.completed:{review_id}": {
            "decision": decision,
            "reviewer_id": "reviewer.one",
            "review_id": review_id,
            **extra,
        }
    }


async def test_review_required_path_resumes_after_decision(
    container: Container,
    transport: InMemoryEventPublisher,
    event: DocumentCanonicalizedEvent,
) -> None:
    step = LocalStepRunner(
        publisher=transport, inbox=_decision_inbox(event.run_id, "APPROVED")
    )
    outcome = await container.workflow.execute(event, step)

    assert outcome.status == "APPROVED"
    assert outcome.approval_mode == "HUMAN"
    assert outcome.review_id is not None
    assert transport.names() == [
        "document.agentic.completed",
        "document.review.requested",
        "document.approved",
    ]

    review = await container.reviews.get(outcome.review_id)
    assert review is not None
    assert review.status is ReviewStatus.COMPLETED, "the resume reconciles the task"
    assert review.reviewer_id == "reviewer.one"
    run = await container.runs.get(event.run_id)
    assert run is not None and run.status == "APPROVED"


async def test_human_edits_are_layered_not_overwritten(
    container: Container,
    transport: InMemoryEventPublisher,
    event: DocumentCanonicalizedEvent,
) -> None:
    inbox = _decision_inbox(
        event.run_id,
        "APPROVED_WITH_EDITS",
        human_edits={"title": "Invoice INV-2026-0042 (corrected)", "department": "Procurement"},
    )
    step = LocalStepRunner(publisher=transport, inbox=inbox)
    outcome = await container.workflow.execute(event, step)

    assert outcome.approval_mode == "HUMAN_WITH_EDITS"
    approved = await container.approvals.get_by_run(event.run_id)
    assert approved is not None
    layers = approved.metadata_layers
    ai_title = layers["agent_extracted_metadata"]["title"]
    human_title = layers["human_approved_metadata"]["title"]
    assert ai_title != human_title
    assert approved.ai_result["metadata"]["title"] == ai_title, "AI output preserved verbatim"
    assert approved.human_overrides["department"] == "Procurement"


async def test_rejection_stops_the_flow(
    container: Container,
    transport: InMemoryEventPublisher,
    event: DocumentCanonicalizedEvent,
) -> None:
    step = LocalStepRunner(
        publisher=transport,
        inbox=_decision_inbox(event.run_id, "REJECTED", notes="wrong document"),
    )
    outcome = await container.workflow.execute(event, step)

    assert outcome.status == "REJECTED"
    assert "document.rejected" in transport.names()
    assert "document.approved" not in transport.names()
    assert await container.approvals.get_by_run(event.run_id) is None


async def test_reviewer_can_request_reprocessing(
    container: Container,
    transport: InMemoryEventPublisher,
    event: DocumentCanonicalizedEvent,
) -> None:
    step = LocalStepRunner(
        publisher=transport, inbox=_decision_inbox(event.run_id, "REQUEST_REPROCESSING")
    )
    outcome = await container.workflow.execute(event, step)

    assert outcome.status == "REPROCESS_REQUESTED"
    assert "document.reprocess.requested" in transport.names()


async def test_review_timeout_leaves_run_awaiting_escalation(
    container: Container,
    transport: InMemoryEventPublisher,
    event: DocumentCanonicalizedEvent,
) -> None:
    step = LocalStepRunner(publisher=transport, inbox={})  # nothing arrives
    outcome = await container.workflow.execute(event, step)

    assert outcome.status == "REVIEW_TIMEOUT"
    run = await container.runs.get(event.run_id)
    assert run is not None and run.status == "REVIEW_TIMEOUT"


async def test_auto_approval_when_policy_is_satisfied(
    settings: Settings,
    toolbox: Toolbox,
    transport: InMemoryEventPublisher,
    sample_canonical: dict[str, Any],
    write_canonical: Any,
) -> None:
    clean = copy.deepcopy(sample_canonical)
    clean["document_id"] = "clean-doc"
    clean["blocks"] = [
        block for block in clean["blocks"] if "billing@contoso" not in block["text"]
    ]
    path = write_canonical(clean, "clean.json")
    event = build_canonicalized_event(
        canonical=clean, tenant_id="t1", canonical_uri=path.as_uri()
    )
    permissive = settings.model_copy(
        update={
            "thresholds": Thresholds(
                classification_confidence_threshold=0.5,
                metadata_confidence_threshold=0.4,
                quality_score_threshold=0.5,
                auto_approve_risk_threshold=0.6,
            )
        }
    )

    async with build_container(
        settings=permissive, llm=StubLLMClient(), toolbox=toolbox, transport=transport
    ) as container:
        step = LocalStepRunner(publisher=transport, inbox={})
        outcome = await container.workflow.execute(event, step)

    assert outcome.status == "APPROVED"
    assert outcome.approval_mode == "AUTO"
    assert "create-review-task" not in step.executed_steps
    assert "document.review.requested" not in transport.names()


async def test_replaying_a_completed_run_is_a_no_op(
    container: Container,
    transport: InMemoryEventPublisher,
    event: DocumentCanonicalizedEvent,
) -> None:
    inbox = _decision_inbox(event.run_id, "APPROVED")
    await container.workflow.execute(event, LocalStepRunner(publisher=transport, inbox=inbox))
    events_after_first = list(transport.names())

    second = await container.workflow.execute(
        event, LocalStepRunner(publisher=transport, inbox=inbox)
    )

    assert second.status == "APPROVED"
    assert second.disposition == "ALREADY_PROCESSED"
    assert transport.names() == events_after_first, "replay must not re-emit events"


async def test_downstream_consumers_are_idempotent(
    container: Container,
    transport: InMemoryEventPublisher,
    event: DocumentCanonicalizedEvent,
) -> None:
    step = LocalStepRunner(
        publisher=transport, inbox=_decision_inbox(event.run_id, "APPROVED")
    )
    await container.workflow.execute(event, step)
    approved = transport.of("document.approved")[0]

    for _ in range(3):
        await container.vector_indexer.handle(approved)  # type: ignore[arg-type]
        await container.catalog_sync.handle(approved)  # type: ignore[arg-type]
        await container.delta_writer.handle(approved)  # type: ignore[arg-type]

    async with container.database.session() as session:
        passages = await session.scalar(select(func.count()).select_from(DocumentPassage))
    indexed = await container.vector_indexer.handle(approved)  # type: ignore[arg-type]
    assert indexed["vectors"] == passages > 0
    assert len(container.catalog_sync.entities) == 1
    assert len(container.delta_writer.rows) == 1


async def test_review_completion_is_idempotent(
    container: Container,
    transport: InMemoryEventPublisher,
    event: DocumentCanonicalizedEvent,
) -> None:
    step = LocalStepRunner(
        publisher=transport, inbox=_decision_inbox(event.run_id, "APPROVED")
    )
    outcome = await container.workflow.execute(event, step)
    assert outcome.review_id is not None

    first = await container.reviews.complete(
        review_id=outcome.review_id,
        decision=ReviewDecision.APPROVED,
        reviewer_id="reviewer.one",
    )
    second = await container.reviews.complete(
        review_id=outcome.review_id,
        decision=ReviewDecision.REJECTED,
        reviewer_id="reviewer.two",
    )
    assert first is not None and second is not None
    assert second.decision is ReviewDecision.APPROVED, "first decision wins"
    assert second.reviewer_id == "reviewer.one"
