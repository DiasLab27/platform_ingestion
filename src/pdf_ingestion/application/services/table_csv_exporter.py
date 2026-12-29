"""Project CanonicalDocument table blocks into CSV artifacts."""

from __future__ import annotations

import csv
import hashlib
import io
import re

from pdf_ingestion.domain.enums.engines import BlockType
from pdf_ingestion.domain.models.canonical import CanonicalDocument, DocumentBlock
from pdf_ingestion.domain.models.tables import TableCsvArtifact, TableCsvExportResult

_TABLE_BLOCK_TYPES = {
    BlockType.TABLE,
    BlockType.COMPLEX_TABLE_REFERENCE,
}

_SEPARATOR_RE = re.compile(r"^:?-{1,}:?$")


class TableCsvExporter:
    """Deterministic table → CSV projection (does not mutate CanonicalDocument)."""

    name = "table_csv_exporter"
    version = "1.0.0"

    def export(self, document: CanonicalDocument) -> TableCsvExportResult:
        artifacts: list[TableCsvArtifact] = []
        ordinal = 0
        for block in document.blocks:
            if block.block_type not in _TABLE_BLOCK_TYPES:
                continue
            rows = self._rows_from_block(block)
            if not rows:
                continue
            ordinal += 1
            headers = rows[0]
            body = rows[1:]
            csv_content = self._to_csv(rows)
            checksum = hashlib.sha256(csv_content.encode("utf-8")).hexdigest()
            table_id = (
                f"{document.document_id}-p{block.page_number:03d}-table-{ordinal:03d}"
            )
            relative_path = f"{document.document_id}/{table_id}.csv"
            artifacts.append(
                TableCsvArtifact(
                    table_id=table_id,
                    document_id=document.document_id,
                    block_id=block.block_id,
                    page_number=block.page_number,
                    sequence=block.sequence,
                    block_type=block.block_type.value,
                    ordinal=ordinal,
                    relative_path=relative_path,
                    checksum_sha256=checksum,
                    csv_content=csv_content,
                    row_count=len(body),
                    column_count=len(headers),
                    headers=headers,
                    bounding_box=block.bounding_box,
                    source_asset_id=block.source_asset_id,
                    metadata={
                        "exporter_name": self.name,
                        "exporter_version": self.version,
                        "has_header_row": True,
                        "total_rows_including_header": len(rows),
                    },
                )
            )
        return TableCsvExportResult(document_id=document.document_id, tables=artifacts)

    def _rows_from_block(self, block: DocumentBlock) -> list[list[str]]:
        text = (block.text or "").strip()
        if not text:
            return []
        if self._looks_like_pipe_table(text):
            return self._parse_pipe_table(text)
        return self._parse_plain_table(text)

    @staticmethod
    def _looks_like_pipe_table(text: str) -> bool:
        rows = [ln.strip() for ln in text.splitlines() if ln.strip()]
        pipe_rows = [r for r in rows if r.startswith("|") and r.count("|") >= 2]
        return len(pipe_rows) >= 2

    @classmethod
    def _parse_pipe_table(cls, text: str) -> list[list[str]]:
        rows: list[list[str]] = []
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped or not stripped.startswith("|"):
                continue
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if not cells:
                continue
            if cls._is_separator_row(cells):
                continue
            rows.append(cells)
        return cls._normalize_width(rows)

    @classmethod
    def _parse_plain_table(cls, text: str) -> list[list[str]]:
        rows: list[list[str]] = []
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            rows.append(cls._split_plain_row(stripped))
        return cls._normalize_width(rows)

    @staticmethod
    def _split_plain_row(row: str) -> list[str]:
        if "|" in row:
            cells = [c.strip() for c in row.strip().strip("|").split("|")]
            return cells or [row]
        if "\t" in row:
            cells = [c.strip() for c in row.split("\t")]
            if len(cells) > 1:
                return cells
        cells = [c.strip() for c in re.split(r"\s{2,}", row) if c.strip()]
        return cells or [row]

    @staticmethod
    def _is_separator_row(cells: list[str]) -> bool:
        if not cells:
            return False
        return all(_SEPARATOR_RE.match(c.replace(" ", "")) for c in cells if c is not None)

    @staticmethod
    def _normalize_width(rows: list[list[str]]) -> list[list[str]]:
        if not rows:
            return []
        width = max(len(r) for r in rows)
        if width <= 0:
            return []
        return [r + [""] * (width - len(r)) for r in rows]

    @staticmethod
    def _to_csv(rows: list[list[str]]) -> str:
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerows(rows)
        return buf.getvalue()
