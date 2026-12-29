"""In-memory repositories for unit tests and process-local audit."""

from __future__ import annotations

from typing import Any


class InMemoryIdempotencyRepository:
    def __init__(self) -> None:
        self._records: dict[tuple[str, str], dict[str, Any]] = {}
        self._versions: dict[str, int] = {}

    def get(self, document_id: str, idempotency_key: str) -> dict[str, Any] | None:
        return self._records.get((document_id, idempotency_key))

    def put(self, document_id: str, idempotency_key: str, record: dict[str, Any]) -> None:
        self._records[(document_id, idempotency_key)] = record

    def next_execution_version(self, document_id: str) -> int:
        current = self._versions.get(document_id, 0) + 1
        self._versions[document_id] = current
        return current


class InMemoryAuditRepository:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def append(self, event_type: str, payload: dict[str, Any]) -> None:
        self.events.append((event_type, payload))
