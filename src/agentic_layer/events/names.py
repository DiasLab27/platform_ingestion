"""Canonical event names. Strings are part of the public cross-service contract."""

from __future__ import annotations

from enum import StrEnum


class EventName(StrEnum):
    DOCUMENT_CANONICALIZED = "document.canonicalized"
    AGENTIC_COMPLETED = "document.agentic.completed"
    REVIEW_REQUESTED = "document.review.requested"
    REVIEW_COMPLETED = "document.review.completed"
    REPROCESS_REQUESTED = "document.reprocess.requested"
    APPROVED = "document.approved"
    REJECTED = "document.rejected"
    INDEXING_REQUESTED = "document.indexing.requested"
    CATALOG_SYNC_REQUESTED = "document.catalog_sync.requested"


__all__ = ["EventName"]
