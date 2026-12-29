"""Parsing context shared across retrieve/parse/OCR stages."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import Field

from pdf_ingestion.domain.enums.engines import OcrPolicy
from pdf_ingestion.domain.models.common import LimitsConfig, RetryConfig, StrictModel, utc_now
from pdf_ingestion.domain.models.parsed import ParserAttempt, PdfInspectionReport
from pdf_ingestion.domain.models.request import PdfIngestionRequest, SourceArtifact


class ParsingContext(StrictModel):
    request: PdfIngestionRequest
    processing_run_id: str = Field(default_factory=lambda: str(uuid4()))
    source_artifact: SourceArtifact | None = None
    local_pdf_path: Path | None = None
    checksum_sha256: str | None = None
    idempotency_key: str | None = None
    execution_version: int = 1
    inspection: PdfInspectionReport | None = None
    attempts: list[ParserAttempt] = Field(default_factory=list)
    ocr_policy: OcrPolicy = OcrPolicy.AUTO
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    retry: RetryConfig = Field(default_factory=RetryConfig)
    started_at: datetime = Field(default_factory=utc_now)
    extras: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_request(
        cls,
        request: PdfIngestionRequest,
        *,
        limits: LimitsConfig | None = None,
        retry: RetryConfig | None = None,
    ) -> ParsingContext:
        return cls(
            request=request,
            ocr_policy=request.ocr_policy,
            limits=limits or LimitsConfig(),
            retry=retry or RetryConfig(),
        )
