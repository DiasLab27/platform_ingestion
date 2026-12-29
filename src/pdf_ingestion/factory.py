"""Composition root: wire adapters into PdfIngestionProcessor."""

from __future__ import annotations

from pathlib import Path

from pdf_ingestion.adapters.markdown.renderer import MarkdownCanonicalRenderer
from pdf_ingestion.adapters.media.detector import MagicMediaDetector
from pdf_ingestion.adapters.ocr.paddle.engine import PaddleOcrEngine
from pdf_ingestion.adapters.ocr.tesseract.engine import TesseractOcrEngine
from pdf_ingestion.adapters.parsers.docling.parser import DoclingParser
from pdf_ingestion.adapters.parsers.pymupdf.parser import PyMuPdfParser
from pdf_ingestion.adapters.rendering.pymupdf.renderer import PyMuPdfPageRenderer
from pdf_ingestion.adapters.security.malware import NoOpMalwareScanner, PatternMalwareScanner
from pdf_ingestion.adapters.sources.fsspec.adapter import FsspecSourceAdapter
from pdf_ingestion.adapters.storage.local import (
    InMemoryAuditRepository,
    InMemoryIdempotencyRepository,
    LocalCanonicalDocumentStore,
    LocalMarkdownArtifactStore,
    LocalQuarantineStore,
    LocalTableCsvStore,
    LocalVisualAssetStore,
)
from pdf_ingestion.application.services.pdf_ingestion_processor import PdfIngestionProcessor
from pdf_ingestion.config.settings import IngestionSettings, load_settings
from pdf_ingestion.integrations.kafka.publisher import (
    InMemoryEventPublisher,
    KafkaJsonEventPublisher,
)
from pdf_ingestion.integrations.openmetadata.publisher import (
    LoggingGovernancePublisher,
    OpenMetadataPublisher,
)


def build_processor(
    settings: IngestionSettings | None = None,
    *,
    output_dir: Path | None = None,
    enable_malware_pattern_scanner: bool = False,
) -> PdfIngestionProcessor:
    settings = settings or load_settings()
    root = output_dir or settings.output_dir
    root.mkdir(parents=True, exist_ok=True)

    events = InMemoryEventPublisher()
    if settings.kafka_bootstrap_servers:
        events = KafkaJsonEventPublisher(
            bootstrap_servers=settings.kafka_bootstrap_servers,
            topic=settings.kafka_topic,
        )

    governance: LoggingGovernancePublisher | OpenMetadataPublisher
    if settings.openmetadata_host:
        governance = OpenMetadataPublisher(
            host=settings.openmetadata_host,
            jwt_token=settings.openmetadata_jwt,
        )
    else:
        governance = LoggingGovernancePublisher()

    malware = PatternMalwareScanner() if enable_malware_pattern_scanner else NoOpMalwareScanner()

    return PdfIngestionProcessor(
        source_adapter=FsspecSourceAdapter(
            storage_options=settings.fsspec_storage_options,
            tmp_dir=str(settings.tmp_dir) if settings.tmp_dir else None,
        ),
        media_detector=MagicMediaDetector(),
        malware_scanner=malware,
        docling_parser=DoclingParser(),
        pymupdf_parser=PyMuPdfParser(),
        page_renderer=PyMuPdfPageRenderer(),
        paddle_ocr=PaddleOcrEngine(),
        tesseract_ocr=TesseractOcrEngine(),
        visual_asset_store=LocalVisualAssetStore(root),
        canonical_store=LocalCanonicalDocumentStore(root / "canonical"),
        markdown_store=LocalMarkdownArtifactStore(root / "markdown"),
        quarantine_store=LocalQuarantineStore(root / "quarantine"),
        table_csv_store=LocalTableCsvStore(root / "tables"),
        idempotency_repository=InMemoryIdempotencyRepository(),
        markdown_renderer=MarkdownCanonicalRenderer(),
        event_publisher=events,
        governance_publisher=governance,
        audit_repository=InMemoryAuditRepository(),
        limits=settings.limits(),
        retry_config=settings.retry(),
    )
