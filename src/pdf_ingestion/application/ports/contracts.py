"""Port protocols — adapters implement these; application depends only here."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from pdf_ingestion.domain.models.canonical import CanonicalDocument
from pdf_ingestion.domain.models.events import LifecycleEvent
from pdf_ingestion.domain.models.parsed import ParsedDocument, PdfInspectionReport
from pdf_ingestion.domain.models.request import SourceArtifact
from pdf_ingestion.domain.models.result import ProcessingResult, QuarantineRecord
from pdf_ingestion.domain.models.tables import TableCsvExportResult
from pdf_ingestion.domain.models.visual import MarkdownArtifact, VisualAsset


@runtime_checkable
class SourceAdapter(Protocol):
    def retrieve(self, source_uri: str, *, max_bytes: int, document_id: str) -> SourceArtifact:
        """Stream source to temp storage, compute SHA-256, enforce size."""
        ...

    def cleanup(self, artifact: SourceArtifact) -> None:
        ...


@runtime_checkable
class MediaDetector(Protocol):
    def detect(self, path: Path) -> str:
        """Return media type from content, not extension alone."""
        ...

    def has_pdf_signature(self, path: Path) -> bool:
        ...


@runtime_checkable
class MalwareScanner(Protocol):
    def scan(self, path: Path) -> None:
        """Raise SecurityFailure if malware detected."""
        ...


@runtime_checkable
class DocumentParser(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def version(self) -> str: ...

    def inspect(self, path: Path) -> PdfInspectionReport: ...

    def parse(self, path: Path, *, document_id: str, checksum_sha256: str) -> ParsedDocument: ...


@runtime_checkable
class PageRenderer(Protocol):
    def render_page(self, path: Path, page_number: int, *, dpi: int) -> bytes:
        """Render a 1-indexed page to PNG bytes."""
        ...

    def render_region(
        self,
        path: Path,
        page_number: int,
        *,
        dpi: int,
        bounding_box: Any | None = None,
    ) -> bytes:
        """Render a page region (or full page when bounding_box is None) to PNG bytes."""
        ...


@runtime_checkable
class OcrEngine(Protocol):
    @property
    def name(self) -> str: ...

    def ocr_image(self, image_bytes: bytes, *, page_number: int) -> tuple[str, float]:
        """Return (text, confidence 0..1)."""
        ...


@runtime_checkable
class VisualAssetStore(Protocol):
    def save(self, asset: VisualAsset, content: bytes) -> VisualAsset: ...

    def load(self, asset_id: str) -> bytes: ...


@runtime_checkable
class CanonicalDocumentStore(Protocol):
    def save(self, document: CanonicalDocument) -> str:
        """Persist and return storage location."""
        ...

    def get(self, document_id: str, *, execution_version: int | None = None) -> CanonicalDocument | None:
        ...

    def get_by_idempotency_key(self, idempotency_key: str) -> CanonicalDocument | None:
        ...


@runtime_checkable
class MarkdownArtifactStore(Protocol):
    def save(self, artifact: MarkdownArtifact) -> str: ...


@runtime_checkable
class TableCsvArtifactStore(Protocol):
    def save(self, export: TableCsvExportResult) -> TableCsvExportResult:
        """Persist CSV files + metadata index; return export with locations filled."""
        ...


@runtime_checkable
class QuarantineStore(Protocol):
    def save(self, record: QuarantineRecord) -> str: ...


@runtime_checkable
class IdempotencyRepository(Protocol):
    def get(self, idempotency_key: str) -> dict[str, Any] | None: ...

    def put(self, idempotency_key: str, record: dict[str, Any]) -> None: ...

    def next_execution_version(self, document_id: str) -> int: ...


@runtime_checkable
class AuditRepository(Protocol):
    def append(self, event_type: str, payload: dict[str, Any]) -> None: ...


@runtime_checkable
class EventPublisher(Protocol):
    def publish(self, event: LifecycleEvent) -> None: ...


@runtime_checkable
class GovernancePublisher(Protocol):
    def publish_ingestion_result(self, result: ProcessingResult) -> None:
        """Idempotent catalog/lineage sync; must not break ingestion on failure."""
        ...


@runtime_checkable
class MarkdownRenderer(Protocol):
    def render(self, document: CanonicalDocument) -> MarkdownArtifact: ...
