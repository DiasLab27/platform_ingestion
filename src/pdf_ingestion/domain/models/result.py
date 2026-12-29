"""Processing result and quarantine contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from pdf_ingestion.domain.enums.codes import ErrorCode, ProcessingStatus, QualityOutcome
from pdf_ingestion.domain.enums.engines import ParserName
from pdf_ingestion.domain.models.canonical import CanonicalDocument
from pdf_ingestion.domain.models.common import StrictModel, utc_now
from pdf_ingestion.domain.models.quality import QualityReport
from pdf_ingestion.domain.models.tables import TableCsvArtifact
from pdf_ingestion.domain.models.visual import MarkdownArtifact, VisualAsset


class QuarantineRecord(StrictModel):
    """Diagnostics stored separately from the source file."""

    quarantine_id: str
    document_id: str
    correlation_id: str
    processing_run_id: str
    error_code: ErrorCode
    sanitised_message: str
    source_uri: str
    checksum_sha256: str | None = None
    stage: str
    details: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)


class ProcessingResult(StrictModel):
    """Framework-neutral outcome of PdfIngestionProcessor.process()."""

    document_id: str
    correlation_id: str
    processing_run_id: str
    status: ProcessingStatus
    quality_outcome: QualityOutcome | None = None
    idempotency_key: str | None = None
    idempotent_replay: bool = False
    force_reprocessed: bool = False
    execution_version: int = 1
    checksum_sha256: str | None = None
    page_count: int = 0
    parser_used: ParserName = ParserName.NONE
    ocr_page_count: int = 0
    visual_asset_count: int = 0
    table_csv_count: int = 0
    contract_version: str
    parser_policy_version: str
    canonical_document: CanonicalDocument | None = None
    markdown_artifact: MarkdownArtifact | None = None
    visual_assets: list[VisualAsset] = Field(default_factory=list)
    table_csv_artifacts: list[TableCsvArtifact] = Field(default_factory=list)
    quality_report: QualityReport | None = None
    quarantine: QuarantineRecord | None = None
    canonical_document_location: str | None = None
    markdown_location: str | None = None
    visual_assets_location: str | None = None
    tables_location: str | None = None
    tables_metadata_location: str | None = None
    processing_duration_ms: int = 0
    error_code: ErrorCode | None = None
    sanitised_error_message: str | None = None
    started_at: datetime = Field(default_factory=utc_now)
    completed_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    def dagster_metadata(self) -> dict[str, Any]:
        """Compact metadata map for orchestration layers."""
        return {
            "document_id": self.document_id,
            "checksum": self.checksum_sha256,
            "page_count": self.page_count,
            "parser_used": self.parser_used.value,
            "OCR_page_count": self.ocr_page_count,
            "visual_asset_count": self.visual_asset_count,
            "table_csv_count": self.table_csv_count,
            "quality_outcome": self.quality_outcome.value if self.quality_outcome else None,
            "canonical_document_location": self.canonical_document_location,
            "markdown_location": self.markdown_location,
            "tables_location": self.tables_location,
            "processing_duration": self.processing_duration_ms,
            "contract_version": self.contract_version,
            "parser_policy_version": self.parser_policy_version,
            "status": self.status.value,
            "idempotent_replay": self.idempotent_replay,
        }
