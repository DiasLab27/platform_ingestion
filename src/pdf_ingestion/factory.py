"""Composition root: wire adapters into PdfIngestionProcessor."""

from __future__ import annotations

import logging
from pathlib import Path

from pdf_ingestion.adapters.markdown.renderer import MarkdownCanonicalRenderer
from pdf_ingestion.adapters.media.detector import MagicMediaDetector
from pdf_ingestion.adapters.ocr.paddle.engine import PaddleOcrEngine
from pdf_ingestion.adapters.ocr.tesseract.engine import TesseractOcrEngine
from pdf_ingestion.adapters.parsers.docling.parser import DoclingParser
from pdf_ingestion.adapters.parsers.pymupdf.parser import PyMuPdfParser
from pdf_ingestion.adapters.rendering.pymupdf.renderer import PyMuPdfPageRenderer
from pdf_ingestion.adapters.security.malware import ClamdMalwareScanner, NoOpMalwareScanner
from pdf_ingestion.adapters.sources.fsspec.adapter import FsspecSourceAdapter
from pdf_ingestion.adapters.storage import (
    ArtifactRoot,
    FsspecCanonicalDocumentStore,
    FsspecIdempotencyRepository,
    FsspecMarkdownArtifactStore,
    FsspecQuarantineStore,
    FsspecTableCsvStore,
    FsspecVisualAssetStore,
    InMemoryAuditRepository,
)
from pdf_ingestion.application.ports.contracts import MalwareScanner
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

logger = logging.getLogger(__name__)


def build_malware_scanner(settings: IngestionSettings) -> MalwareScanner:
    if settings.malware_scanner == "clamd":
        return ClamdMalwareScanner(
            host=settings.clamd_host,
            port=settings.clamd_port,
            timeout_seconds=settings.clamd_timeout_seconds,
        )
    logger.warning("Malware scanning is off: set malware_scanner to clamd outside development")
    return NoOpMalwareScanner()


def build_processor(
    settings: IngestionSettings | None = None,
    *,
    output_dir: str | Path | None = None,
) -> PdfIngestionProcessor:
    settings = settings or load_settings()
    root = ArtifactRoot(
        output_dir or settings.output_dir, storage_options=settings.output_storage_options
    )
    canonical_store = FsspecCanonicalDocumentStore(root)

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

    return PdfIngestionProcessor(
        source_adapter=FsspecSourceAdapter(
            storage_options=settings.fsspec_storage_options,
            tmp_dir=str(settings.tmp_dir) if settings.tmp_dir else None,
        ),
        media_detector=MagicMediaDetector(),
        malware_scanner=build_malware_scanner(settings),
        docling_parser=DoclingParser(),
        pymupdf_parser=PyMuPdfParser(),
        page_renderer=PyMuPdfPageRenderer(),
        paddle_ocr=PaddleOcrEngine(),
        tesseract_ocr=TesseractOcrEngine(),
        visual_asset_store=FsspecVisualAssetStore(root),
        canonical_store=canonical_store,
        markdown_store=FsspecMarkdownArtifactStore(root),
        quarantine_store=FsspecQuarantineStore(root),
        table_csv_store=FsspecTableCsvStore(root),
        idempotency_repository=FsspecIdempotencyRepository(
            root, canonical_store=canonical_store
        ),
        markdown_renderer=MarkdownCanonicalRenderer(),
        event_publisher=events,
        governance_publisher=governance,
        audit_repository=InMemoryAuditRepository(),
        limits=settings.limits(),
        retry_config=settings.retry(),
    )
