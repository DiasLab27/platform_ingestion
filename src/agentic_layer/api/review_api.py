"""Human review API.

Reviewers read pending tasks and submit decisions here. Submitting a decision
persists it and emits `document.review.completed`, which is what wakes the
waiting Inngest run — the API itself never resumes a workflow directly.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from agentic_layer.events.schemas import ReviewCompletedEvent
from agentic_layer.schemas.review import ReviewDecision, ReviewTaskRecord
from agentic_layer.workflow.container import Container

router = APIRouter(prefix="/api/reviews", tags=["reviews"])


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: ReviewDecision
    reviewer_id: str = Field(min_length=1, max_length=128)
    human_edits: dict[str, Any] = Field(default_factory=dict)
    notes: str | None = Field(default=None, max_length=4000)


class DecisionResponse(BaseModel):
    review_id: str
    run_id: str
    decision: ReviewDecision
    event_emitted: bool


def _container(request: Request) -> Container:
    container = getattr(request.app.state, "container", None)
    if container is None:  # pragma: no cover - misconfiguration guard
        raise HTTPException(status_code=503, detail="Application container not ready")
    return container


@router.get("", response_model=list[ReviewTaskRecord])
async def list_reviews(
    request: Request,
    tenant_id: str | None = None,
    limit: int = 50,
) -> list[ReviewTaskRecord]:
    return await _container(request).reviews.list_pending(tenant_id=tenant_id, limit=limit)


@router.get("/{review_id}", response_model=ReviewTaskRecord)
async def get_review(request: Request, review_id: str) -> ReviewTaskRecord:
    record = await _container(request).reviews.get(review_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Review {review_id} not found")
    return record


@router.post("/{review_id}/decision", response_model=DecisionResponse)
async def submit_decision(
    request: Request,
    review_id: str,
    payload: DecisionRequest,
) -> DecisionResponse:
    container = _container(request)
    record = await container.reviews.complete(
        review_id=review_id,
        decision=payload.decision,
        reviewer_id=payload.reviewer_id,
        human_edits=payload.human_edits,
        notes=payload.notes,
    )
    if record is None:
        raise HTTPException(status_code=404, detail=f"Review {review_id} not found")

    emitted = await container.publisher.publish(
        ReviewCompletedEvent(
            document_id=record.document_id,
            run_id=record.run_id,
            tenant_id=record.tenant_id,
            review_id=record.review_id,
            decision=payload.decision.value,
            reviewer_id=payload.reviewer_id,
            human_edits=payload.human_edits,
            notes=payload.notes,
        ),
        idempotency_key=f"{record.run_id}:review-completed",
    )
    return DecisionResponse(
        review_id=record.review_id,
        run_id=record.run_id,
        decision=payload.decision,
        event_emitted=emitted,
    )


__all__ = ["DecisionRequest", "DecisionResponse", "router"]
