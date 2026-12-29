"""Visual assets and markdown artifact contracts."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from pdf_ingestion.domain.enums.engines import ExtractionMethod, VisualAssetType
from pdf_ingestion.domain.models.common import BoundingBox, StrictModel, utc_now
from pdf_ingestion.domain.models.provenance import ProvenanceRecord


class VisualAsset(StrictModel):
    """Extracted visual content preserved independently of Markdown."""

    asset_id: str = Field(min_length=1, max_length=256)
    document_id: str
    page_number: int = Field(ge=1)
    asset_type: VisualAssetType = VisualAssetType.UNKNOWN_VISUAL
    bounding_box: BoundingBox | None = None
    width: int | None = Field(default=None, ge=0)
    height: int | None = Field(default=None, ge=0)
    content_location: str
    checksum_sha256: str | None = None
    extraction_method: ExtractionMethod = ExtractionMethod.RENDERED_CROP
    source_parser: str | None = None
    caption: str | None = None
    surrounding_text: str | None = None
    related_block_ids: list[str] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    type_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    provenance: ProvenanceRecord | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)


class MarkdownArtifact(StrictModel):
    """Deterministic projection of CanonicalDocument — not the source of truth."""

    document_id: str
    content: str
    relative_path: str = "document.md"
    content_location: str | None = None
    checksum_sha256: str | None = None
    visual_asset_ids: list[str] = Field(default_factory=list)
    contract_version: str
    renderer_name: str = "markdown_canonical_renderer"
    renderer_version: str = "1.0.0"
    created_at: datetime = Field(default_factory=utc_now)
