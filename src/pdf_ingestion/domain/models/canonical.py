"""CanonicalDocument — durable neutral representation of a parsed PDF."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field, field_validator, model_validator

from pdf_ingestion.domain.enums.engines import BlockType, ExtractionMethod, ParserName
from pdf_ingestion.domain.models.common import BoundingBox, StrictModel, utc_now
from pdf_ingestion.domain.models.parsed import ParserAttempt
from pdf_ingestion.domain.models.provenance import ProvenanceRecord
from pdf_ingestion.domain.models.quality import QualityReport
from pdf_ingestion.domain.models.visual import VisualAsset


def _block_sort_key(block: Any) -> tuple[int, int, str]:
    if isinstance(block, dict):
        return (
            int(block.get("page_number", 0)),
            int(block.get("sequence", 0)),
            str(block.get("block_id", "")),
        )
    return (block.page_number, block.sequence, block.block_id)


def _page_sort_key(page: Any) -> int:
    if isinstance(page, dict):
        return int(page.get("page_number", 0))
    return page.page_number



class CanonicalMetadata(StrictModel):
    title: str | None = None
    author: str | None = None
    subject: str | None = None
    creator: str | None = None
    producer: str | None = None
    creation_date: datetime | None = None
    modification_date: datetime | None = None
    language: str | None = None
    page_count: int = Field(default=0, ge=0)
    source_uri: str | None = None
    media_type: str = "application/pdf"
    extra: dict[str, Any] = Field(default_factory=dict)


class DocumentPage(StrictModel):
    page_number: int = Field(ge=1)
    width: float | None = None
    height: float | None = None
    char_count: int = 0
    has_usable_text: bool = False
    is_image_only: bool = False
    is_likely_scanned: bool = False
    ocr_applied: bool = False
    ocr_engine: str | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    failed: bool = False


class DocumentBlock(StrictModel):
    block_id: str = Field(min_length=1, max_length=256)
    page_number: int = Field(ge=1)
    sequence: int = Field(ge=0)
    block_type: BlockType = BlockType.PARAGRAPH
    text: str = ""
    bounding_box: BoundingBox | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    extraction_method: ExtractionMethod = ExtractionMethod.NATIVE_TEXT
    parser_or_engine: str = ParserName.NONE.value
    source_asset_id: str | None = None
    parent_block_id: str | None = None
    section_path: list[str] = Field(default_factory=list)
    provenance: ProvenanceRecord | None = None

    @field_validator("text")
    @classmethod
    def _bound_text(cls, value: str) -> str:
        # Hard safety bound; policy may truncate earlier.
        return value[:200_000]


class CanonicalDocument(StrictModel):
    """Parser-independent source of truth for a processed PDF."""

    document_id: str = Field(min_length=1, max_length=256)
    source_checksum_sha256: str = Field(min_length=64, max_length=64)
    contract_version: str
    parser_policy_version: str
    processing_run_id: str
    correlation_id: str
    created_at: datetime = Field(default_factory=utc_now)
    metadata: CanonicalMetadata = Field(default_factory=CanonicalMetadata)
    pages: list[DocumentPage] = Field(default_factory=list)
    blocks: list[DocumentBlock] = Field(default_factory=list)
    visual_assets: list[VisualAsset] = Field(default_factory=list)
    parser_provenance: list[ProvenanceRecord] = Field(default_factory=list)
    ocr_provenance: list[ProvenanceRecord] = Field(default_factory=list)
    processing_attempts: list[ParserAttempt] = Field(default_factory=list)
    quality_report: QualityReport | None = None
    primary_parser: ParserName = ParserName.NONE
    ocr_page_numbers: list[int] = Field(default_factory=list)
    idempotency_key: str = ""
    execution_version: int = Field(default=1, ge=1)

    @model_validator(mode="before")
    @classmethod
    def _reading_order(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        if data.get("blocks") is not None:
            data["blocks"] = sorted(list(data["blocks"]), key=_block_sort_key)
        if data.get("pages") is not None:
            data["pages"] = sorted(list(data["pages"]), key=_page_sort_key)
        return data

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def visual_asset_count(self) -> int:
        return len(self.visual_assets)

    @property
    def total_characters(self) -> int:
        return sum(len(b.text) for b in self.blocks if b.text)
