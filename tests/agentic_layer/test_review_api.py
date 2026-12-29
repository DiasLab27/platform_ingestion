"""Review API: listing, fetching and submitting decisions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI

from agentic_layer.api.auth import hash_key
from agentic_layer.api.review_api import router
from agentic_layer.config import ReviewApiKey
from agentic_layer.events.publisher import InMemoryEventPublisher
from agentic_layer.events.schemas import DocumentCanonicalizedEvent
from agentic_layer.graph.runner import AgenticGraphRunner
from agentic_layer.rate_limit import RateLimiter
from agentic_layer.schemas.review import ReviewDecision
from agentic_layer.scripts import create_review_key
from agentic_layer.workflow.container import Container


def _auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


@pytest.fixture
async def client(container: Container, event: DocumentCanonicalizedEvent):
    container.settings.review_api_keys = [
        ReviewApiKey(reviewer_id=reviewer, tenant_id=tenant, key_sha256=hash_key(key))
        for reviewer, tenant, key in (
            ("reviewer.one", event.tenant_id, "key-one"),
            ("reviewer.two", event.tenant_id, "key-two"),
            ("outsider", "another-tenant", "key-outsider"),
        )
    ]
    app = FastAPI()
    app.include_router(router)
    app.state.container = container
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test", headers=_auth("key-one")
    ) as http_client:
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
    assert stored.reviewer_id == "reviewer.one", "identity comes from the key"


async def test_decision_payload_is_validated(
    client: httpx.AsyncClient, container: Container, event: DocumentCanonicalizedEvent
) -> None:
    review_id = await _open_review(container, event)
    response = await client.post(
        f"/api/reviews/{review_id}/decision",
        json={"decision": "MAYBE"},
    )
    assert response.status_code == 422


async def test_duplicate_decision_is_suppressed(
    client: httpx.AsyncClient,
    container: Container,
    transport: InMemoryEventPublisher,
    event: DocumentCanonicalizedEvent,
) -> None:
    review_id = await _open_review(container, event)
    payload = {"decision": "APPROVED"}

    first = await client.post(f"/api/reviews/{review_id}/decision", json=payload)
    second = await client.post(f"/api/reviews/{review_id}/decision", json=payload)

    assert first.json()["event_emitted"] is True
    assert second.json()["event_emitted"] is False, "outbox suppresses the duplicate"
    assert transport.names().count("document.review.completed") == 1


@pytest.mark.parametrize("header", [None, "Bearer wrong", "Bearer ", "Basic key-one"])
async def test_every_route_rejects_bad_credentials(
    client: httpx.AsyncClient, container: Container, event: DocumentCanonicalizedEvent, header
) -> None:
    review_id = await _open_review(container, event)
    del client.headers["Authorization"]
    headers = {"Authorization": header} if header else {}

    responses = [
        await client.get("/api/reviews", headers=headers),
        await client.get(f"/api/reviews/{review_id}", headers=headers),
        await client.post(
            f"/api/reviews/{review_id}/decision", json={"decision": "APPROVED"}, headers=headers
        ),
    ]

    assert [response.status_code for response in responses] == [401, 401, 401]
    assert responses[0].headers["WWW-Authenticate"] == "Bearer"
    stored = await container.reviews.get(review_id)
    assert stored is not None and stored.status == "PENDING"


async def test_no_configured_keys_refuses_everyone(
    client: httpx.AsyncClient, container: Container
) -> None:
    container.settings.review_api_keys = []
    assert (await client.get("/api/reviews")).status_code == 401


async def test_other_tenants_reviews_are_invisible(
    client: httpx.AsyncClient, container: Container, event: DocumentCanonicalizedEvent
) -> None:
    review_id = await _open_review(container, event)
    outsider = _auth("key-outsider")

    listing = await client.get(f"/api/reviews?tenant_id={event.tenant_id}", headers=outsider)
    assert listing.json() == []
    assert (await client.get(f"/api/reviews/{review_id}", headers=outsider)).status_code == 404
    decision = await client.post(
        f"/api/reviews/{review_id}/decision", json={"decision": "APPROVED"}, headers=outsider
    )
    assert decision.status_code == 404
    stored = await container.reviews.get(review_id)
    assert stored is not None and stored.status == "PENDING"


async def test_reviewer_id_cannot_be_supplied(
    client: httpx.AsyncClient, container: Container, event: DocumentCanonicalizedEvent
) -> None:
    review_id = await _open_review(container, event)
    response = await client.post(
        f"/api/reviews/{review_id}/decision",
        json={"decision": "APPROVED", "reviewer_id": "someone.else"},
    )
    assert response.status_code == 422


async def test_conflicting_second_decision_is_rejected(
    client: httpx.AsyncClient,
    container: Container,
    transport: InMemoryEventPublisher,
    event: DocumentCanonicalizedEvent,
) -> None:
    review_id = await _open_review(container, event)
    # Decision stored, but its event was never sent (for example, Inngest was down).
    await container.reviews.complete(
        review_id=review_id, decision=ReviewDecision.REJECTED, reviewer_id="reviewer.one"
    )
    url = f"/api/reviews/{review_id}/decision"

    conflict = await client.post(url, json={"decision": "APPROVED"}, headers=_auth("key-two"))
    assert conflict.status_code == 409
    assert "document.review.completed" not in transport.names()

    retry = await client.post(url, json={"decision": "REJECTED"})
    assert retry.status_code == 200
    assert retry.json()["event_emitted"] is True


async def test_keys_stop_working_when_they_expire(
    client: httpx.AsyncClient, container: Container
) -> None:
    entry = container.settings.review_api_keys[0]
    entry.expires_at = datetime.now(UTC) + timedelta(minutes=1)
    assert (await client.get("/api/reviews")).status_code == 200

    entry.expires_at = datetime.now(UTC)
    expired = await client.get("/api/reviews")
    assert expired.status_code == 401
    assert expired.json()["detail"] == "This API key has expired"


async def test_requests_over_the_limit_are_refused_per_reviewer(
    client: httpx.AsyncClient, container: Container
) -> None:
    container.rate_limiter = RateLimiter(2, clock=lambda: 0.0)
    invalid = [await client.get("/api/reviews", headers=_auth("wrong")) for _ in range(3)]
    assert {response.status_code for response in invalid} == {401}

    responses = [await client.get("/api/reviews") for _ in range(3)]
    assert [response.status_code for response in responses] == [200, 200, 429]
    assert responses[-1].headers["Retry-After"] == "30"
    assert (await client.get("/api/reviews", headers=_auth("key-two"))).status_code == 200


def test_created_keys_expire(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["agentic-create-key", "--reviewer-id", "jane", "--tenant-id", "acme"]
    monkeypatch.setattr("sys.argv", argv)
    create_review_key.main()
    output = capsys.readouterr().out
    entry = ReviewApiKey.model_validate_json(output[output.index("{") :])
    key = next(word for word in output.split() if word.startswith("rvw_"))
    assert entry.key_sha256 == hash_key(key)
    assert entry.expires_at is not None
    assert timedelta(days=89) < entry.expires_at - datetime.now(UTC) <= timedelta(days=90)
