"""Ingestion request and retrieved source artifact contracts."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import Field, field_validator

from pdf_ingestion.domain.enums.engines import OcrPolicy
from pdf_ingestion.domain.models.common import StrictModel, utc_now


class PdfIngestionRequest(StrictModel):
    """Framework-neutral ingestion request (not Dagster-specific)."""

    document_id: str = Field(min_length=1, max_length=256)
    source_uri: str = Field(min_length=1, max_length=4096)
    contract_version: str = Field(default="1.0.0", min_length=1, max_length=64)
    parser_policy_version: str = Field(default="1.0.0", min_length=1, max_length=64)
    force_reprocess: bool = False
    ocr_policy: OcrPolicy = OcrPolicy.AUTO
    ocr_pages: list[int] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    correlation_id: str = Field(default_factory=lambda: str(uuid4()))
    orchestration_run_id: str | None = None
    requested_at: datetime = Field(default_factory=utc_now)

    @field_validator("document_id")
    @classmethod
    def _safe_in_storage_keys(cls, value: str) -> str:
        if value in {".", ".."} or "/" in value or "\\" in value:
            raise ValueError("document_id names stored files, so it cannot be a path")
        return value

    @field_validator("ocr_pages")
    @classmethod
    def _positive_pages(cls, value: list[int]) -> list[int]:
        if any(p < 1 for p in value):
            raise ValueError("ocr_pages must be 1-indexed page numbers >= 1")
        return sorted(set(value))


class SourceArtifact(StrictModel):
    """Local temporary representation of a retrieved PDF."""

    document_id: str
    source_uri: str
    local_path: Path
    checksum_sha256: str = Field(min_length=64, max_length=64)
    size_bytes: int = Field(ge=0)
    media_type: str = "application/pdf"
    retrieved_at: datetime = Field(default_factory=utc_now)
    source_metadata: dict[str, Any] = Field(default_factory=dict)
    is_encrypted: bool = False
    encryption_supported: bool = True

    @property
    def idempotency_key(self) -> str:
        raise NotImplementedError("Use IdempotencyKey.compute instead")


class IdempotencyKey(StrictModel):
    checksum_sha256: str
    contract_version: str
    parser_policy_version: str

    @property
    def value(self) -> str:
        return f"{self.checksum_sha256}:{self.contract_version}:{self.parser_policy_version}"

    @classmethod
    def compute(
        cls,
        *,
        checksum_sha256: str,
        contract_version: str,
        parser_policy_version: str,
    ) -> IdempotencyKey:
        return cls(
            checksum_sha256=checksum_sha256,
            contract_version=contract_version,
            parser_policy_version=parser_policy_version,
        )
