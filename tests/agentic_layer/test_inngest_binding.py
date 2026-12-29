"""Inngest binding: function registration and the step adapter.

Skipped when the optional SDK is absent — the workflow itself is covered without
it in `test_workflow.py`.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agentic_layer.config import Settings
from agentic_layer.events.keys import make_event_id
from agentic_layer.events.schemas import DocumentApprovedEvent
from agentic_layer.workflow.steps import InngestStepRunner

inngest = pytest.importorskip("inngest")

EXPECTED_FUNCTIONS = {
    "agentic-layer-agentic-pipeline",
    "agentic-layer-document-vector-indexing",
    "agentic-layer-document-catalog-sync",
    "agentic-layer-document-delta-write",
    "agentic-layer-document-notifications",
    "agentic-layer-document-reprocess-handoff",
}


class _FakeStep:
    """Records what the adapter asks the SDK to do."""

    def __init__(self, wait_result: Any = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.sent: list[Any] = []
        self._wait_result = wait_result

    async def run(self, step_id: str, handler: Any) -> Any:
        self.calls.append(("run", step_id))
        return await handler()

    async def wait_for_event(self, step_id: str, **kwargs: Any) -> Any:
        self.calls.append(("wait", step_id))
        self.kwargs = kwargs
        return self._wait_result

    async def send_event(self, step_id: str, event: Any) -> list[str]:
        self.calls.append(("send", step_id))
        self.sent.append(event)
        return [event.id]


def test_all_functions_register() -> None:
    from agentic_layer.inngest_app.client import build_inngest_client
    from agentic_layer.inngest_app.functions import register_functions

    client = build_inngest_client(Settings(environment="test", inngest_dev=True))
    functions = register_functions(client, lambda: None)  # type: ignore[arg-type,return-value]
    assert {function.get_id() for function in functions} == EXPECTED_FUNCTIONS


async def test_step_runner_delegates_run() -> None:
    step = _FakeStep()
    runner = InngestStepRunner(step)

    async def handler() -> str:
        return "done"

    assert await runner.run("my-step", handler) == "done"
    assert step.calls == [("run", "my-step")]


async def test_step_runner_unwraps_waited_event() -> None:
    step = _FakeStep(wait_result=inngest.Event(name="document.review.completed",
                                               data={"decision": "APPROVED"}))
    runner = InngestStepRunner(step)

    payload = await runner.wait_for_event(
        "wait-for-review",
        event_name="document.review.completed",
        timeout=timedelta(days=7),
        match_field="review_id",
        match_value="rev-123",
    )

    assert payload == {"decision": "APPROVED"}
    assert step.kwargs["if_exp"] == "async.data.review_id == 'rev-123'"


async def test_step_runner_timeout_returns_none() -> None:
    runner = InngestStepRunner(_FakeStep(wait_result=None))
    assert (
        await runner.wait_for_event(
            "wait-for-review",
            event_name="document.review.completed",
            timeout=timedelta(seconds=1),
            match_field="review_id",
            match_value="rev-123",
        )
        is None
    )


async def test_step_runner_sends_deterministic_event_id() -> None:
    step = _FakeStep()
    runner = InngestStepRunner(step)
    event = DocumentApprovedEvent(
        document_id="d1",
        run_id="run-1",
        tenant_id="t1",
        canonical_uri="file:///tmp/x.json",
        approved_by="policy",
        approval_mode="AUTO",
        intelligence_id="int-1",
    )

    await runner.send_event("emit-approved", event, idempotency_key="run-1:approved")
    await runner.send_event("emit-approved", event, idempotency_key="run-1:approved")

    expected = make_event_id(event_name="document.approved", idempotency_key="run-1:approved")
    assert [sent.id for sent in step.sent] == [expected, expected]
    assert step.sent[0].name == "document.approved"
