"""Persistence adapters (local + Delta contracts)."""

from pdf_ingestion.adapters.storage.local import (
    InMemoryIdempotencyRepository,
    LocalCanonicalDocumentStore,
    LocalMarkdownArtifactStore,
    LocalQuarantineStore,
    LocalTableCsvStore,
    LocalVisualAssetStore,
)

__all__ = [
    "InMemoryIdempotencyRepository",
    "LocalCanonicalDocumentStore",
    "LocalMarkdownArtifactStore",
    "LocalQuarantineStore",
    "LocalTableCsvStore",
    "LocalVisualAssetStore",
]
