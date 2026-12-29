"""Outbound ports (protocols). Domain/application depend only on these."""

from pdf_ingestion.application.ports.contracts import (
    AuditRepository,
    CanonicalDocumentStore,
    DocumentParser,
    EventPublisher,
    GovernancePublisher,
    IdempotencyRepository,
    MalwareScanner,
    MarkdownArtifactStore,
    MarkdownRenderer,
    MediaDetector,
    OcrEngine,
    PageRenderer,
    QuarantineStore,
    SourceAdapter,
    TableCsvArtifactStore,
    VisualAssetStore,
)

__all__ = [
    "AuditRepository",
    "CanonicalDocumentStore",
    "DocumentParser",
    "EventPublisher",
    "GovernancePublisher",
    "IdempotencyRepository",
    "MalwareScanner",
    "MarkdownArtifactStore",
    "MarkdownRenderer",
    "MediaDetector",
    "OcrEngine",
    "PageRenderer",
    "QuarantineStore",
    "SourceAdapter",
    "TableCsvArtifactStore",
    "VisualAssetStore",
]
