"""Event transports.

`IdempotentEventPublisher` is the only publisher application code should use: it
consults a durable outbox so a replayed Dagster run or an Inngest retry cannot
emit the same logical event twice.
"""

from __future__ import annotations

import logging
from typing import Protocol

import httpx

from agentic_layer.events.keys import make_event_id
from agentic_layer.events.schemas import EventBase

logger = logging.getLogger(__name__)


class EventPublisher(Protocol):
    """Transport-level publish. Implementations must not add business logic."""

    async def publish(self, event: EventBase, *, event_id: str) -> None: ...


class InMemoryEventPublisher:
    """Captures events for tests, the local demo and dry-run mode."""

    def __init__(self) -> None:
        self.events: list[tuple[str, EventBase]] = []

    async def publish(self, event: EventBase, *, event_id: str) -> None:
        self.events.append((event_id, event))
        logger.info("event.published name=%s id=%s", event.name, event_id)

    def names(self) -> list[str]:
        return [event.name for _, event in self.events]

    def of(self, name: str) -> list[EventBase]:
        return [event for _, event in self.events if event.name == name]


class EventDeliveryError(RuntimeError):
    """Inngest did not accept an event. Never includes the URL, which holds the event key."""


class InngestEventPublisher:
    """Posts to the Inngest event API (dev server or cloud)."""

    def __init__(
        self,
        *,
        base_url: str = "http://localhost:8288",
        event_key: str = "",
        timeout: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._event_key = event_key or "dev"
        self._timeout = timeout
        self._client = client
        if event_key:
            # httpx logs every URL at INFO, and the Inngest event key is part of the URL.
            logging.getLogger("httpx").setLevel(logging.WARNING)

    async def publish(self, event: EventBase, *, event_id: str) -> None:
        payload = {
            "id": event_id,  # Inngest deduplicates on this id
            "name": event.name,
            "data": event.model_dump(mode="json"),
            "ts": int(event.occurred_at.timestamp() * 1000),
        }
        url = f"{self._base_url}/e/{self._event_key}"
        try:
            if self._client is not None:
                response = await self._client.post(url, json=payload, timeout=self._timeout)
            else:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    response = await client.post(url, json=payload)
        except httpx.HTTPError as exc:
            raise EventDeliveryError(
                f"Could not send {event.name} to Inngest: {type(exc).__name__}"
            ) from None
        if not response.is_success:
            raise EventDeliveryError(
                f"Inngest refused {event.name}: HTTP {response.status_code}"
            )


class EmittedEventStore(Protocol):
    """Durable dedupe store; implemented by the Postgres repository layer."""

    async def already_emitted(self, event_id: str) -> bool: ...

    async def mark_emitted(self, *, event_id: str, event_name: str, run_id: str) -> None: ...


class InMemoryEmittedEventStore:
    def __init__(self) -> None:
        self._seen: set[str] = set()

    async def already_emitted(self, event_id: str) -> bool:
        return event_id in self._seen

    async def mark_emitted(self, *, event_id: str, event_name: str, run_id: str) -> None:
        self._seen.add(event_id)


class IdempotentEventPublisher:
    """Wraps a transport with a claim-before-send outbox check."""

    def __init__(self, *, transport: EventPublisher, store: EmittedEventStore) -> None:
        self._transport = transport
        self._store = store

    async def publish(
        self,
        event: EventBase,
        *,
        idempotency_key: str | None = None,
    ) -> bool:
        """Return True when the event was actually sent, False when deduplicated."""
        key = idempotency_key or f"{event.run_id}:{event.document_id}"
        event_id = make_event_id(event_name=event.name, idempotency_key=key)
        if await self._store.already_emitted(event_id):
            logger.info("event.deduplicated name=%s id=%s", event.name, event_id)
            return False
        await self._transport.publish(event, event_id=event_id)
        await self._store.mark_emitted(
            event_id=event_id, event_name=event.name, run_id=event.run_id
        )
        return True


__all__ = [
    "EmittedEventStore",
    "EventDeliveryError",
    "EventPublisher",
    "IdempotentEventPublisher",
    "InMemoryEmittedEventStore",
    "InMemoryEventPublisher",
    "InngestEventPublisher",
]
