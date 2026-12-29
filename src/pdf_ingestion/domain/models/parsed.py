"""Neutral parser/OCR intermediate contracts (no vendor SDK types)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from pdf_ingestion.domain.enums.codes import AttemptStatus, ErrorCode
from pdf_ingestion.domain.enums.engines import ExtractionMethod, OcrEngineName, ParserName
from pdf_ingestion.domain.models.common import BoundingBox, StrictModel, utc_now


class ParserAttempt(StrictModel):
    """Telemetry for a single parser or OCR attempt."""

    parser_or_engine_name: str
    attempt_number: int = Field(ge=1)
    page_number: int | None = None
    start_time: datetime = Field(default_factory=utc_now)
    completion_time: datetime | None = None
    duration_ms: int | None = None
    status: AttemptStatus = AttemptStatus.STARTED
    retryable: bool = False
    extracted_page_count: int = 0
    extracted_character_count: int = 0
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    error_code: ErrorCode | None = None
    sanitised_error_message: str | None = None

    def complete(
        self,
        *,
        status: AttemptStatus,
        retryable: bool = False,
        extracted_page_count: int = 0,
        extracted_character_count: int = 0,
        confidence: float | None = None,
        error_code: ErrorCode | None = None,
        sanitised_error_message: str | None = None,
    ) -> ParserAttempt:
        end = utc_now()
        duration = int((end - self.start_time).total_seconds() * 1000)
        return self.model_copy(
            update={
                "completion_time": end,
                "duration_ms": duration,
                "status": status,
                "retryable": retryable,
                "extracted_page_count": extracted_page_count,
                "extracted_character_count": extracted_character_count,
                "confidence": confidence,
                "error_code": error_code,
                "sanitised_error_message": sanitised_error_message,
            }
        )


class ParsedBlock(StrictModel):
    page_number: int = Field(ge=1)
    sequence: int = Field(ge=0)
    block_type: str = "paragraph"
    text: str = ""
    bounding_box: BoundingBox | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    extraction_method: ExtractionMethod = ExtractionMethod.NATIVE_TEXT
    parser_or_engine: str = ParserName.NONE.value
    metadata: dict[str, Any] = Field(default_factory=dict)


class ParsedPage(StrictModel):
    page_number: int = Field(ge=1)
    width: float | None = None
    height: float | None = None
    text: str = ""
    char_count: int = 0
    has_usable_text: bool = False
    is_image_only: bool = False
    is_likely_scanned: bool = False
    has_embedded_images: bool = False
    text_density: float = Field(default=0.0, ge=0.0)
    blocks: list[ParsedBlock] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    ocr_engine: OcrEngineName | None = None
    ocr_required: bool = False
    failed: bool = False
    failure_message: str | None = None


class PdfInspectionReport(StrictModel):
    """Lightweight deterministic inspection before/around parsing."""

    page_count: int = 0
    pages_with_text: int = 0
    image_only_pages: list[int] = Field(default_factory=list)
    likely_scanned_pages: list[int] = Field(default_factory=list)
    pages_with_images: list[int] = Field(default_factory=list)
    average_text_density: float = 0.0
    is_image_only_document: bool = False
    is_structurally_readable: bool = True
    is_encrypted: bool = False
    encryption_supported: bool = True
    page_dimensions: list[tuple[float, float]] = Field(default_factory=list)


class ParsedDocument(StrictModel):
    """Neutral parse result shared by Docling and PyMuPDF adapters."""

    document_id: str
    checksum_sha256: str
    page_count: int = 0
    pages: list[ParsedPage] = Field(default_factory=list)
    blocks: list[ParsedBlock] = Field(default_factory=list)
    parser_name: ParserName = ParserName.NONE
    parser_version: str | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    total_characters: int = 0
    inspection: PdfInspectionReport | None = None
    attempts: list[ParserAttempt] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @property
    def has_usable_text(self) -> bool:
        return self.total_characters > 0 and any(p.has_usable_text for p in self.pages)
