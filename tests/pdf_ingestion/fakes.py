"""Shared fixtures and fake adapters for unit tests."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from pdf_ingestion.adapters.markdown.renderer import MarkdownCanonicalRenderer
from pdf_ingestion.adapters.media.detector import MagicMediaDetector
from pdf_ingestion.adapters.security.malware import NoOpMalwareScanner
from pdf_ingestion.adapters.storage import (
    ArtifactRoot,
    FsspecCanonicalDocumentStore,
    FsspecMarkdownArtifactStore,
    FsspecQuarantineStore,
    FsspecTableCsvStore,
    FsspecVisualAssetStore,
    InMemoryAuditRepository,
    InMemoryIdempotencyRepository,
)
from pdf_ingestion.application.services.pdf_ingestion_processor import PdfIngestionProcessor
from pdf_ingestion.domain.enums.engines import ExtractionMethod, ParserName
from pdf_ingestion.domain.exceptions.taxonomy import OcrFailure, ParserFailure
from pdf_ingestion.domain.models.common import LimitsConfig, RetryConfig
from pdf_ingestion.domain.models.parsed import (
    ParsedBlock,
    ParsedDocument,
    ParsedPage,
    PdfInspectionReport,
)
from pdf_ingestion.integrations.kafka.publisher import InMemoryEventPublisher
from pdf_ingestion.integrations.openmetadata.publisher import LoggingGovernancePublisher

PDF_HEADER = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n"


def write_fake_pdf(path: Path, *, body: bytes = b"1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n") -> Path:
    path.write_bytes(PDF_HEADER + body)
    return path


class FakeSourceAdapter:
    def __init__(self, mapping: dict[str, Path] | None = None) -> None:
        self.mapping = mapping or {}
        self.cleaned: list[Path] = []

    def retrieve(self, source_uri: str, *, max_bytes: int, document_id: str) -> Any:
        from pdf_ingestion.domain.exceptions.taxonomy import FileSizeViolationError
        from pdf_ingestion.domain.models.request import SourceArtifact

        src = Path(source_uri)
        if source_uri in self.mapping:
            src = self.mapping[source_uri]
        data = src.read_bytes()
        if len(data) > max_bytes:
            raise FileSizeViolationError()
        tmp = src.parent / f"tmp-{document_id}.pdf"
        tmp.write_bytes(data)
        return SourceArtifact(
            document_id=document_id,
            source_uri=source_uri,
            local_path=tmp,
            checksum_sha256=hashlib.sha256(data).hexdigest(),
            size_bytes=len(data),
        )

    def cleanup(self, artifact: Any) -> None:
        self.cleaned.append(artifact.local_path)
        artifact.local_path.unlink(missing_ok=True)


class FakeParser:
    def __init__(
        self,
        name: str,
        *,
        fail_times: int = 0,
        unacceptable: bool = False,
        image_only: bool = False,
        pages: list[ParsedPage] | None = None,
        blocks: list[ParsedBlock] | None = None,
        inspection: PdfInspectionReport | None = None,
    ) -> None:
        self.name = name
        self.version = "test"
        self.fail_times = fail_times
        self._failures = 0
        self.unacceptable = unacceptable
        self.image_only = image_only
        self._pages = pages
        self._blocks = blocks
        self._inspection = inspection
        self.calls = 0

    def inspect(self, path: Path) -> PdfInspectionReport:
        if self._inspection:
            return self._inspection
        if self.image_only:
            return PdfInspectionReport(
                page_count=2,
                pages_with_text=0,
                image_only_pages=[1, 2],
                likely_scanned_pages=[1, 2],
                is_image_only_document=True,
                page_dimensions=[(612.0, 792.0), (612.0, 792.0)],
            )
        return PdfInspectionReport(
            page_count=2,
            pages_with_text=2,
            is_image_only_document=False,
            page_dimensions=[(612.0, 792.0), (612.0, 792.0)],
        )

    def parse(self, path: Path, *, document_id: str, checksum_sha256: str) -> ParsedDocument:
        self.calls += 1
        if self._failures < self.fail_times:
            self._failures += 1
            raise ParserFailure(f"{self.name} transient failure #{self._failures}")
        if self.unacceptable:
            return ParsedDocument(
                document_id=document_id,
                checksum_sha256=checksum_sha256,
                page_count=1,
                pages=[ParsedPage(page_number=1, text="", char_count=0, has_usable_text=False)],
                parser_name=ParserName(self.name) if self.name in ParserName._value2member_map_ else ParserName.NONE,
                total_characters=0,
                confidence=0.0,
            )
        pages = self._pages or [
            ParsedPage(
                page_number=1,
                text="Hello from page 1. " * 5,
                char_count=100,
                has_usable_text=True,
                confidence=0.9,
            ),
            ParsedPage(
                page_number=2,
                text="Hello from page 2. " * 5,
                char_count=100,
                has_usable_text=True,
                confidence=0.9,
            ),
        ]
        blocks = self._blocks or [
            ParsedBlock(
                page_number=p.page_number,
                sequence=0,
                block_type="paragraph",
                text=p.text,
                confidence=0.9,
                extraction_method=ExtractionMethod.DOCLING
                if self.name == "docling"
                else ExtractionMethod.PYMUPDF,
                parser_or_engine=self.name,
            )
            for p in pages
        ]
        return ParsedDocument(
            document_id=document_id,
            checksum_sha256=checksum_sha256,
            page_count=len(pages),
            pages=pages,
            blocks=blocks,
            parser_name=ParserName(self.name) if self.name in ParserName._value2member_map_ else ParserName.NONE,
            parser_version=self.version,
            total_characters=sum(p.char_count for p in pages),
            confidence=0.9,
            inspection=self.inspect(path),
        )


class FakeOcr:
    def __init__(self, name: str, *, fail: bool = False, text: str = "OCR TEXT RESULT " * 3, conf: float = 0.8) -> None:
        self.name = name
        self.fail = fail
        self.text = text
        self.conf = conf
        self.calls: list[int] = []

    def ocr_image(self, image_bytes: bytes, *, page_number: int) -> tuple[str, float]:
        self.calls.append(page_number)
        if self.fail:
            raise OcrFailure(f"{self.name} failed")
        return self.text, self.conf


class FakeRenderer:
    def render_page(self, path: Path, page_number: int, *, dpi: int) -> bytes:
        return self.render_region(path, page_number, dpi=dpi, bounding_box=None)

    def render_region(
        self,
        path: Path,
        page_number: int,
        *,
        dpi: int,
        bounding_box: Any | None = None,
    ) -> bytes:
        suffix = b""
        if bounding_box is not None:
            suffix = f"-crop-{bounding_box.x0}-{bounding_box.y0}".encode()
        return b"\x89PNG\r\n\x1a\n" + f"page-{page_number}".encode() + suffix


@pytest.fixture
def tmp_output(tmp_path: Path) -> Path:
    out = tmp_path / "output"
    out.mkdir()
    return out


@pytest.fixture
def processor_factory(tmp_output: Path):
    def _factory(
        *,
        docling: FakeParser | None = None,
        pymupdf: FakeParser | None = None,
        paddle: FakeOcr | None = None,
        tesseract: FakeOcr | None = None,
        source: FakeSourceAdapter | None = None,
        malware: Any = None,
        governance: Any = None,
        limits: LimitsConfig | None = None,
        retry: RetryConfig | None = None,
        output: ArtifactRoot | None = None,
        idempotency: Any = None,
    ) -> tuple[PdfIngestionProcessor, dict[str, Any]]:
        docling = docling or FakeParser("docling")
        pymupdf = pymupdf or FakeParser("pymupdf")
        paddle = paddle or FakeOcr("paddleocr")
        tesseract = tesseract or FakeOcr("tesseract")
        source = source or FakeSourceAdapter()
        root = output or ArtifactRoot(tmp_output)
        events = InMemoryEventPublisher()
        gov = governance if governance is not None else LoggingGovernancePublisher()
        proc = PdfIngestionProcessor(
            source_adapter=source,
            media_detector=MagicMediaDetector(),
            malware_scanner=malware or NoOpMalwareScanner(),
            docling_parser=docling,
            pymupdf_parser=pymupdf,
            page_renderer=FakeRenderer(),
            paddle_ocr=paddle,
            tesseract_ocr=tesseract,
            visual_asset_store=FsspecVisualAssetStore(root),
            canonical_store=FsspecCanonicalDocumentStore(root),
            markdown_store=FsspecMarkdownArtifactStore(root),
            quarantine_store=FsspecQuarantineStore(root),
            table_csv_store=FsspecTableCsvStore(root),
            idempotency_repository=idempotency or InMemoryIdempotencyRepository(),
            markdown_renderer=MarkdownCanonicalRenderer(),
            event_publisher=events,
            governance_publisher=gov,
            audit_repository=InMemoryAuditRepository(),
            limits=limits or LimitsConfig(min_doc_text_chars=20, min_text_chars_for_usable_page=10),
            retry_config=retry or RetryConfig(max_attempts=3, initial_delay_seconds=0.0, jitter=0.0),
        )
        return proc, {
            "docling": docling,
            "pymupdf": pymupdf,
            "paddle": paddle,
            "tesseract": tesseract,
            "source": source,
            "events": events,
            "governance": gov,
        }

    return _factory
