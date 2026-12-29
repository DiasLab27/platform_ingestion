"""Kafka-ready lifecycle event contracts (identifiers/metadata only)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import uuid4

from pydantic import Field

from pdf_ingestion.domain.models.common import StrictModel, utc_now


class LifecycleEvent(StrictModel):
    event_id: str = Field(default_factory=lambda: str(uuid4()))
    event_type: str
    document_id: str
    correlation_id: str
    processing_run_id: str
    timestamp: datetime = Field(default_factory=utc_now)
    contract_version: str | None = None
    parser_policy_version: str | None = None
    checksum_sha256: str | None = None
    orchestration_run_id: str | None = None
    attributes: dict[str, Any] = Field(default_factory=dict)

    def to_json_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


# Well-known event type constants
DOCUMENT_RECEIVED = "document.received"
DOCUMENT_RETRIEVED = "document.retrieved"
DOCUMENT_VALIDATED = "document.validated"
DOCUMENT_PARSE_STARTED = "document.parse_started"
DOCUMENT_PARSED = "document.parsed"
DOCUMENT_OCR_STARTED = "document.ocr_started"
DOCUMENT_OCR_COMPLETED = "document.ocr_completed"
DOCUMENT_VISUAL_ASSETS_EXTRACTED = "document.visual_assets_extracted"
DOCUMENT_CANONICALIZED = "document.canonicalized"
DOCUMENT_MARKDOWN_RENDERED = "document.markdown_rendered"
DOCUMENT_TABLES_EXPORTED = "document.tables_exported"
DOCUMENT_QA_PASSED = "document.qa_passed"
DOCUMENT_QA_WARNING = "document.qa_warning"
DOCUMENT_REJECTED = "document.rejected"
