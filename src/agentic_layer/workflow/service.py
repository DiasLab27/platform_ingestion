"""The outer business workflow.

Sequence (each numbered item is a durable step):

    1. validate event            5. business review policy
    2. get/create processing run 6. review task + wait + merge (only if required)
    3. invoke LangGraph          7. persist approved intelligence
    4. persist AgenticResult     8. emit document.approved

Reasoning loops live in LangGraph; waits, retries and approvals live here.
"""

from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from agentic_layer.events.names import EventName
from agentic_layer.events.schemas import (
    AgenticCompletedEvent,
    DocumentApprovedEvent,
    DocumentCanonicalizedEvent,
    DocumentRejectedEvent,
    ReprocessRequestedEvent,
    ReviewRequestedEvent,
)
from agentic_layer.graph.runner import AgenticGraphRunner
from agentic_layer.persistence.repositories import (
    AgentResultRepository,
    ApprovedIntelligenceRepository,
    ProcessingRunRepository,
    ReviewTaskRepository,
)
from agentic_layer.policy.review_policy import ReviewPolicy
from agentic_layer.schemas.results import AgenticResult, Disposition
from agentic_layer.schemas.review import (
    ApprovedIntelligence,
    MetadataLayers,
    ReviewDecision,
)
from agentic_layer.workflow.steps import StepRunner

logger = logging.getLogger(__name__)

REVIEW_WAIT_TIMEOUT = timedelta(days=7)
"""How long Inngest holds the run open waiting for a reviewer."""


def make_intelligence_id(run_id: str) -> str:
    return f"int-{hashlib.sha256(run_id.encode('utf-8')).hexdigest()[:20]}"


@dataclass(slots=True)
class WorkflowOutcome:
    run_id: str
    document_id: str
    status: str
    disposition: str
    risk_score: float = 0.0
    review_id: str | None = None
    intelligence_id: str | None = None
    review_reasons: list[str] = field(default_factory=list)
    approval_mode: str | None = None


class AgenticWorkflowService:
    """Framework-free workflow body; `StepRunner` supplies durability."""

    def __init__(
        self,
        *,
        graph_runner: AgenticGraphRunner,
        runs: ProcessingRunRepository,
        results: AgentResultRepository,
        reviews: ReviewTaskRepository,
        approvals: ApprovedIntelligenceRepository,
        policy: ReviewPolicy,
        review_base_url: str = "http://localhost:8000/api/reviews",
    ) -> None:
        self._graph_runner = graph_runner
        self._runs = runs
        self._results = results
        self._reviews = reviews
        self._approvals = approvals
        self._policy = policy
        self._review_base_url = review_base_url.rstrip("/")

    async def execute(
        self,
        event: DocumentCanonicalizedEvent,
        step: StepRunner,
    ) -> WorkflowOutcome:
        started = time.time()

        async def _create_run() -> dict[str, Any]:
            run, created = await self._runs.get_or_create(event)
            return {"run_id": run.run_id, "created": created, "status": run.status}

        run_info = await step.run("create-processing-run", _create_run)
        if not run_info["created"] and run_info["status"] in {"APPROVED", "REJECTED"}:
            # Replay of a terminal run: do nothing, report the existing outcome.
            logger.info("workflow.replay run_id=%s status=%s", event.run_id, run_info["status"])
            return WorkflowOutcome(
                run_id=event.run_id,
                document_id=event.document_id,
                status=run_info["status"],
                disposition="ALREADY_PROCESSED",
            )

        await self._runs.set_status(event.run_id, "AGENTIC_RUNNING")

        async def _invoke_graph() -> dict[str, Any]:
            result = await self._graph_runner.run(event)
            return result.model_dump(mode="json")

        result = AgenticResult.model_validate(await step.run("invoke-langgraph", _invoke_graph))

        async def _persist_result() -> str:
            await self._results.save(result)
            return result.run_id

        await step.run("persist-agentic-result", _persist_result)
        await self._runs.set_status(
            event.run_id,
            "AGENTIC_COMPLETED",
            latency_ms=int((time.time() - started) * 1000),
        )
        await step.send_event(
            "emit-agentic-completed",
            AgenticCompletedEvent(
                document_id=result.document_id,
                run_id=result.run_id,
                tenant_id=result.tenant_id,
                risk_score=result.risk_score,
                recommended_disposition=result.recommended_disposition.value,
                review_reasons=result.review_reasons,
                graph_version=result.graph_version,
            ),
            idempotency_key=f"{result.run_id}:agentic",
        )

        verdict = self._policy.evaluate(
            classification=result.classification,
            metadata=result.metadata,
            quality=result.quality,
            compliance=result.compliance,
        )

        if verdict.requires_reprocessing or result.recommended_disposition is (
            Disposition.REPROCESS
        ):
            return await self._request_reprocessing(event, result, step)

        if not verdict.requires_review:
            return await self._approve(
                event, result, step, approval_mode="AUTO", approved_by="policy"
            )

        return await self._human_review(event, result, step, verdict_reasons=verdict.reasons)

    # -- branches -----------------------------------------------------------
    async def _request_reprocessing(
        self,
        event: DocumentCanonicalizedEvent,
        result: AgenticResult,
        step: StepRunner,
    ) -> WorkflowOutcome:
        """Hand the document back to Dagster; this layer never re-parses."""
        await self._runs.set_status(event.run_id, "REPROCESS_REQUESTED", completed=True)
        await step.send_event(
            "emit-reprocess-requested",
            ReprocessRequestedEvent(
                document_id=result.document_id,
                run_id=result.run_id,
                tenant_id=result.tenant_id,
                reason=";".join(result.review_reasons) or "quality_reprocess",
                source_uri=event.source_uri,
            ),
            idempotency_key=f"{result.run_id}:reprocess",
        )
        return WorkflowOutcome(
            run_id=result.run_id,
            document_id=result.document_id,
            status="REPROCESS_REQUESTED",
            disposition=Disposition.REPROCESS.value,
            risk_score=result.risk_score,
            review_reasons=result.review_reasons,
        )

    async def _human_review(
        self,
        event: DocumentCanonicalizedEvent,
        result: AgenticResult,
        step: StepRunner,
        *,
        verdict_reasons: list[str],
    ) -> WorkflowOutcome:
        async def _create_task() -> dict[str, Any]:
            record = await self._reviews.create_for_result(result)
            return {"review_id": record.review_id}

        review_id = (await step.run("create-review-task", _create_task))["review_id"]
        await self._runs.set_status(event.run_id, "AWAITING_REVIEW")
        await step.send_event(
            "emit-review-requested",
            ReviewRequestedEvent(
                document_id=result.document_id,
                run_id=result.run_id,
                tenant_id=result.tenant_id,
                review_id=review_id,
                risk_score=result.risk_score,
                review_reasons=verdict_reasons or result.review_reasons,
                document_type=result.classification.document_type,
                review_url=f"{self._review_base_url}/{review_id}",
            ),
            idempotency_key=f"{result.run_id}:review-requested",
        )

        received = await step.wait_for_event(
            "wait-for-review",
            event_name=EventName.REVIEW_COMPLETED.value,
            timeout=REVIEW_WAIT_TIMEOUT,
            match_field="review_id",
            match_value=review_id,
        )
        if received is None:
            # Escalation/timeout handling is Inngest's job, not LangGraph's.
            await self._runs.set_status(event.run_id, "REVIEW_TIMEOUT")
            return WorkflowOutcome(
                run_id=result.run_id,
                document_id=result.document_id,
                status="REVIEW_TIMEOUT",
                disposition=result.recommended_disposition.value,
                risk_score=result.risk_score,
                review_id=review_id,
                review_reasons=result.review_reasons,
            )

        decision = ReviewDecision(received["decision"])
        reviewer_id = str(received.get("reviewer_id", "unknown"))
        human_edits = dict(received.get("human_edits") or {})

        # The review API normally closes the task before emitting the event, but the
        # decision may also arrive from another channel. Completing is idempotent, so
        # reconciling here keeps the task row consistent with the workflow either way.
        await self._reviews.complete(
            review_id=review_id,
            decision=decision,
            reviewer_id=reviewer_id,
            human_edits=human_edits,
            notes=received.get("notes"),
        )

        if decision is ReviewDecision.REJECTED:
            await self._runs.set_status(event.run_id, "REJECTED", completed=True)
            await step.send_event(
                "emit-rejected",
                DocumentRejectedEvent(
                    document_id=result.document_id,
                    run_id=result.run_id,
                    tenant_id=result.tenant_id,
                    reason=str(received.get("notes") or "rejected by reviewer"),
                    rejected_by=reviewer_id,
                    review_id=review_id,
                ),
                idempotency_key=f"{result.run_id}:rejected",
            )
            return WorkflowOutcome(
                run_id=result.run_id,
                document_id=result.document_id,
                status="REJECTED",
                disposition="REJECTED",
                risk_score=result.risk_score,
                review_id=review_id,
            )

        if decision is ReviewDecision.REQUEST_REPROCESSING:
            outcome = await self._request_reprocessing(event, result, step)
            outcome.review_id = review_id
            return outcome

        approval_mode = (
            "HUMAN_WITH_EDITS" if decision is ReviewDecision.APPROVED_WITH_EDITS else "HUMAN"
        )
        return await self._approve(
            event,
            result,
            step,
            approval_mode=approval_mode,
            approved_by=reviewer_id,
            human_edits=human_edits,
            review_id=review_id,
        )

    async def _approve(
        self,
        event: DocumentCanonicalizedEvent,
        result: AgenticResult,
        step: StepRunner,
        *,
        approval_mode: str,
        approved_by: str,
        human_edits: dict[str, Any] | None = None,
        review_id: str | None = None,
    ) -> WorkflowOutcome:
        intelligence_id = make_intelligence_id(result.run_id)
        edits = human_edits or {}

        async def _persist_approval() -> str:
            record = ApprovedIntelligence(
                intelligence_id=intelligence_id,
                run_id=result.run_id,
                document_id=result.document_id,
                tenant_id=result.tenant_id,
                canonical_uri=event.canonical_uri,
                document_type=edits.get("document_type") or result.classification.document_type,
                category=edits.get("category") or result.classification.category,
                taxonomy_path=result.classification.taxonomy_path,
                risk_score=result.risk_score,
                approval_mode=approval_mode,
                approved_by=approved_by,
                metadata_layers=self._layers(event, result, edits),
                # The AI prediction is stored verbatim and never overwritten.
                ai_result=result.model_dump(mode="json"),
                human_overrides=edits,
            )
            await self._approvals.save(record)
            return record.intelligence_id

        await step.run("persist-approved-intelligence", _persist_approval)
        await self._runs.set_status(event.run_id, "APPROVED", completed=True)
        await step.send_event(
            "emit-approved",
            DocumentApprovedEvent(
                document_id=result.document_id,
                run_id=result.run_id,
                tenant_id=result.tenant_id,
                canonical_uri=event.canonical_uri,
                document_type=result.classification.document_type,
                risk_score=result.risk_score,
                approved_by=approved_by,
                approval_mode=approval_mode,  # type: ignore[arg-type]
                intelligence_id=intelligence_id,
            ),
            idempotency_key=f"{result.run_id}:approved",
        )
        return WorkflowOutcome(
            run_id=result.run_id,
            document_id=result.document_id,
            status="APPROVED",
            disposition=result.recommended_disposition.value,
            risk_score=result.risk_score,
            review_id=review_id,
            intelligence_id=intelligence_id,
            review_reasons=result.review_reasons,
            approval_mode=approval_mode,
        )

    @staticmethod
    def _layers(
        event: DocumentCanonicalizedEvent,
        result: AgenticResult,
        human_edits: dict[str, Any],
    ) -> MetadataLayers:
        """Each provenance layer is preserved independently."""
        return MetadataLayers(
            source_metadata=dict(event.metadata),
            deterministic_metadata={
                "page_count": event.page_count,
                "checksum_sha256": event.checksum_sha256,
                "mime_type": event.mime_type,
                "deterministic_quality_score": event.deterministic_quality_score,
                "pipeline_version": event.pipeline_version,
                "parser_used": event.lineage.parser_used,
            },
            agent_extracted_metadata=result.metadata.model_dump(mode="json"),
            agent_enriched_metadata={
                "topics": result.enrichment.topics,
                "organizations": result.enrichment.organizations,
                "regions": result.enrichment.regions,
                "linked_entity_ids": result.enrichment.linked_entity_ids,
                "summary": result.enrichment.summary,
                **result.enrichment.enriched_metadata,
            },
            human_approved_metadata=human_edits,
        )


__all__ = ["AgenticWorkflowService", "WorkflowOutcome", "make_intelligence_id"]
