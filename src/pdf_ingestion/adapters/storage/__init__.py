"""Artifact stores (local disk or object storage) and in-memory repositories."""

from pdf_ingestion.adapters.storage.artifact_root import ArtifactRoot
from pdf_ingestion.adapters.storage.fsspec_stores import (
    FsspecCanonicalDocumentStore,
    FsspecIdempotencyRepository,
    FsspecMarkdownArtifactStore,
    FsspecQuarantineStore,
    FsspecTableCsvStore,
    FsspecVisualAssetStore,
)
from pdf_ingestion.adapters.storage.memory import (
    InMemoryAuditRepository,
    InMemoryIdempotencyRepository,
)

__all__ = [
    "ArtifactRoot",
    "FsspecCanonicalDocumentStore",
    "FsspecIdempotencyRepository",
    "FsspecMarkdownArtifactStore",
    "FsspecQuarantineStore",
    "FsspecTableCsvStore",
    "FsspecVisualAssetStore",
    "InMemoryAuditRepository",
    "InMemoryIdempotencyRepository",
]
