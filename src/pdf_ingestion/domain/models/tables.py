"""Table CSV artifact contracts (projection of CanonicalDocument tables)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from pdf_ingestion.domain.models.common import BoundingBox, StrictModel, utc_now


class TableCsvArtifact(StrictModel):
    """One extracted table persisted as CSV plus metadata."""

    table_id: str = Field(min_length=1, max_length=256)
    document_id: str
    block_id: str
    page_number: int = Field(ge=1)
    sequence: int = Field(ge=0)
    block_type: str
    ordinal: int = Field(ge=1)
    relative_path: str
    content_location: str | None = None
    checksum_sha256: str | None = None
    csv_content: str
    row_count: int = Field(ge=0)
    column_count: int = Field(ge=0)
    headers: list[str] = Field(default_factory=list)
    bounding_box: BoundingBox | None = None
    source_asset_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=utc_now)


class TableCsvExportResult(StrictModel):
    """Bundle of CSV table artifacts for one document."""

    document_id: str
    tables: list[TableCsvArtifact] = Field(default_factory=list)
    tables_location: str | None = None
    metadata_location: str | None = None
    created_at: datetime = Field(default_factory=utc_now)

    @property
    def table_count(self) -> int:
        return len(self.tables)
