"""Review API: listing, fetching and submitting decisions."""

from __future__ import annotations

import httpx
import pytest
from fastapi import FastAPI

from agentic_layer.api.review_api import router
from agentic_layer.events.publisher import InMemoryEventPublisher
from agentic_layer.events.schemas import DocumentCanonicalizedEvent
from agentic_layer.graph.runner import AgenticGraphRunner
from agentic_layer.workflow.container import Container


@pytest.fixture
async def client(container: Container):
    app = FastAPI()
    app.include_router(router)
    app.state.container = container
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http_client:
        yield http_client


async def _open_review(container: Container, event: DocumentCanonicalizedEvent) -> str:
    await container.runs.get_or_create(event)
    result = await AgenticGraphRunner(container.graph_deps).run(event)
    record = await container.reviews.create_for_result(result)
    return record.review_id


async def test_list_and_fetch_pending_reviews(
    client: httpx.AsyncClient, container: Container, event: DocumentCanonicalizedEvent
) -> None:
    review_id = await _open_review(container, event)

    listing = await client.get("/api/reviews")
    assert listing.status_code == 200
    assert [item["review_id"] for item in listing.json()] == [review_id]

    detail = await client.get(f"/api/reviews/{review_id}")
    assert detail.status_code == 200
    body = detail.json()
    assert body["status"] == "PENDING"
    assert body["classification"]["document_type"] == "invoice"
    assert body["review_reasons"]


async def test_unknown_review_returns_404(client: httpx.AsyncClient) -> None:
    assert (await client.get("/api/reviews/rev-missing")).status_code == 404


async def test_submitting_a_decision_emits_the_completion_event(
    client: httpx.AsyncClient,
    container: Container,
    transport: InMemoryEventPublisher,
    event: DocumentCanonicalizedEvent,
) -> None:
    review_id = await _open_review(container, event)

    response = await client.post(
        f"/api/reviews/{review_id}/decision",
        json={
            "decision": "APPROVED_WITH_EDITS",
            "reviewer_id": "reviewer.one",
            "human_edits": {"department": "Procurement"},
            "notes": "corrected department",
        },
    )
    assert response.status_code == 200
    assert response.json()["event_emitted"] is True
    assert "document.review.completed" in transport.names()

    stored = await container.reviews.get(review_id)
    assert stored is not None and stored.status == "COMPLETED"
    assert stored.human_edits == {"department": "Procurement"}


async def test_decision_payload_is_validated(
    client: httpx.AsyncClient, container: Container, event: DocumentCanonicalizedEvent
) -> None:
    review_id = await _open_review(container, event)
    response = await client.post(
        f"/api/reviews/{review_id}/decision",
        json={"decision": "MAYBE", "reviewer_id": "r"},
    )
    assert response.status_code == 422


async def test_duplicate_decision_is_suppressed(
    client: httpx.AsyncClient,
    container: Container,
    transport: InMemoryEventPublisher,
    event: DocumentCanonicalizedEvent,
) -> None:
    review_id = await _open_review(container, event)
    payload = {"decision": "APPROVED", "reviewer_id": "reviewer.one"}

    first = await client.post(f"/api/reviews/{review_id}/decision", json=payload)
    second = await client.post(f"/api/reviews/{review_id}/decision", json=payload)

    assert first.json()["event_emitted"] is True
    assert second.json()["event_emitted"] is False, "outbox suppresses the duplicate"
    assert transport.names().count("document.review.completed") == 1
