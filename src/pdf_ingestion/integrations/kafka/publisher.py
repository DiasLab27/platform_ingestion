"""Kafka JSON lifecycle event publishers."""

from __future__ import annotations

import json
import logging
from typing import Any

from pdf_ingestion.domain.models.events import LifecycleEvent

logger = logging.getLogger(__name__)


class InMemoryEventPublisher:
    def __init__(self) -> None:
        self.events: list[LifecycleEvent] = []

    def publish(self, event: LifecycleEvent) -> None:
        self.events.append(event)


class KafkaJsonEventPublisher:
    """
    Publishes lifecycle events as JSON to a Kafka topic.

    Events contain metadata/identifiers only — never full document content.
    """

    def __init__(
        self,
        *,
        bootstrap_servers: str,
        topic: str = "document.lifecycle",
        client: Any | None = None,
    ) -> None:
        self.bootstrap_servers = bootstrap_servers
        self.topic = topic
        self._client = client

    def publish(self, event: LifecycleEvent) -> None:
        payload = event.to_json_dict()
        # Guardrail: never allow large content fields
        payload.pop("content", None)
        payload.get("attributes", {}).pop("markdown", None)
        data = json.dumps(payload, default=str).encode("utf-8")
        if self._client is not None:
            self._client.send(self.topic, value=data, key=event.document_id.encode("utf-8"))
            return
        try:
            from kafka import KafkaProducer  # type: ignore
        except ImportError:
            logger.warning("kafka-python not installed; event %s dropped", event.event_type)
            return
        producer = KafkaProducer(
            bootstrap_servers=self.bootstrap_servers,
            value_serializer=lambda v: v,
        )
        try:
            producer.send(self.topic, value=data, key=event.document_id.encode("utf-8"))
            producer.flush(timeout=10)
        finally:
            producer.close()
