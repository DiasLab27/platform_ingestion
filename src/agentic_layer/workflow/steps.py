"""Durable-step abstraction.

The workflow logic is written against this protocol instead of the Inngest SDK,
so it can be executed in tests and in the local demo without a dev server, while
production runs get real durability, retries and waits.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any, Protocol, TypeVar

from agentic_layer.events.keys import make_event_id
from agentic_layer.events.publisher import EventPublisher
from agentic_layer.events.schemas import EventBase

logger = logging.getLogger(__name__)

T = TypeVar("T")


class StepRunner(Protocol):
    """Owns durability: memoized steps, waits and event sends."""

    async def run(self, step_id: str, handler: Callable[[], Awaitable[T]]) -> T: ...

    async def wait_for_event(
        self,
        step_id: str,
        *,
        event_name: str,
        timeout: timedelta,
        match_field: str,
        match_value: str,
    ) -> dict[str, Any] | None: ...

    async def send_event(self, step_id: str, event: EventBase, *, idempotency_key: str) -> None: ...


class LocalStepRunner:
    """Executes steps inline. No durability — for demos, tests and dry runs.

    Waits are satisfied from `inbox`, which the caller can pre-seed (simulating a
    reviewer decision) or leave empty (simulating a timeout).
    """

    def __init__(
        self,
        *,
        publisher: EventPublisher,
        inbox: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._publisher = publisher
        self.inbox = inbox or {}
        self.executed_steps: list[str] = []

    async def run(self, step_id: str, handler: Callable[[], Awaitable[T]]) -> T:
        self.executed_steps.append(step_id)
        return await handler()

    async def wait_for_event(
        self,
        step_id: str,
        *,
        event_name: str,
        timeout: timedelta,
        match_field: str,
        match_value: str,
    ) -> dict[str, Any] | None:
        self.executed_steps.append(step_id)
        payload = self.inbox.get(f"{event_name}:{match_value}")
        if payload is None:
            logger.info("local wait timed out step=%s event=%s", step_id, event_name)
        return payload

    async def send_event(self, step_id: str, event: EventBase, *, idempotency_key: str) -> None:
        self.executed_steps.append(step_id)
        await self._publisher.publish(
            event, event_id=make_event_id(event_name=event.name, idempotency_key=idempotency_key)
        )


class InngestStepRunner:
    """Adapts an Inngest step context to `StepRunner`."""

    def __init__(self, step: Any) -> None:
        self._step = step

    async def run(self, step_id: str, handler: Callable[[], Awaitable[T]]) -> T:
        return await self._step.run(step_id, handler)

    async def wait_for_event(
        self,
        step_id: str,
        *,
        event_name: str,
        timeout: timedelta,
        match_field: str,
        match_value: str,
    ) -> dict[str, Any] | None:
        received = await self._step.wait_for_event(
            step_id,
            event=event_name,
            timeout=timeout,
            if_exp=f"async.data.{match_field} == '{match_value}'",
        )
        if received is None:
            return None
        data = getattr(received, "data", None)
        if isinstance(data, dict):
            return data
        return dict(received) if isinstance(received, dict) else None

    async def send_event(self, step_id: str, event: EventBase, *, idempotency_key: str) -> None:
        import inngest

        await self._step.send_event(
            step_id,
            inngest.Event(
                id=make_event_id(event_name=event.name, idempotency_key=idempotency_key),
                name=event.name,
                data=event.model_dump(mode="json"),
            ),
        )


async def gather_limited(
    coroutines: list[Awaitable[Any]], *, limit: int = 4
) -> list[Any]:
    """Bounded fan-out helper for downstream consumers."""
    semaphore = asyncio.Semaphore(limit)

    async def _guarded(coro: Awaitable[Any]) -> Any:
        async with semaphore:
            return await coro

    return await asyncio.gather(*[_guarded(coro) for coro in coroutines])


__all__ = ["InngestStepRunner", "LocalStepRunner", "StepRunner", "gather_limited"]
