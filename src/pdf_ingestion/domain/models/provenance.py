"""First-class provenance records for blocks and visual assets."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from pdf_ingestion.domain.models.common import BoundingBox, StrictModel, utc_now


class ProvenanceRecord(StrictModel):
    """Answers: where did this content come from, and which engine produced it?"""

    provenance_id: str
    document_id: str
    source_checksum_sha256: str
    source_page: int | None = None
    bounding_box: BoundingBox | None = None
    extraction_method: str
    parser_or_engine: str
    parser_version: str | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    processing_run_id: str
    parent_asset_id: str | None = None
    related_block_id: str | None = None
    related_visual_asset_id: str | None = None
    created_at: datetime = Field(default_factory=utc_now)
    extra: dict[str, Any] = Field(default_factory=dict)
