"""Deterministic identifiers.

The same document + checksum + pipeline version must always produce the same
event id and run id, so replays collapse instead of duplicating work.
"""

from __future__ import annotations

import hashlib


def make_idempotency_key(
    *,
    document_id: str,
    checksum_sha256: str,
    pipeline_version: str,
) -> str:
    """Stable key for `document.canonicalized` emission and processing runs."""
    material = f"{document_id}|{checksum_sha256}|{pipeline_version}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def make_event_id(*, event_name: str, idempotency_key: str) -> str:
    """Event id Inngest uses to deduplicate deliveries."""
    digest = hashlib.sha256(f"{event_name}|{idempotency_key}".encode()).hexdigest()[:32]
    return f"evt-{digest}"


def make_run_id(*, idempotency_key: str) -> str:
    """Processing run id. Doubles as the LangGraph `thread_id`."""
    return f"run-{idempotency_key[:24]}"


def make_review_id(*, run_id: str) -> str:
    """One open review per run; deterministic so retries reuse the same task."""
    digest = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:20]
    return f"rev-{digest}"


def content_hash(payload: str) -> str:
    """Input hash recorded on agent results for cache/eval comparisons."""
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


__all__ = [
    "content_hash",
    "make_event_id",
    "make_idempotency_key",
    "make_review_id",
    "make_run_id",
]
