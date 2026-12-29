"""Recover tables missed by the primary parser using PyMuPDF structure detection."""

from __future__ import annotations

import logging
from pathlib import Path

from pdf_ingestion.domain.enums.engines import ExtractionMethod, ParserName
from pdf_ingestion.domain.models.common import BoundingBox
from pdf_ingestion.domain.models.parsed import ParsedBlock, ParsedDocument

logger = logging.getLogger(__name__)

_TABLE_TYPES = {"table", "complex_table_reference"}
_MIN_ROWS = 2
_MIN_COLS = 2
_MIN_FILL_RATIO = 0.30
_MAX_MEDIAN_CELL_LEN = 80
_IOU_DEDUP_THRESHOLD = 0.45


class TableStructureEnricher:
    """
    Additive table recovery pass.

    Uses PyMuPDF find_tables() to recover digital and text-layer scanned tables
    that Docling missed or that OCR later flattened. Does not remove existing blocks.
    """

    name = "pymupdf_table_enricher"
    version = "1.0.0"

    def enrich(self, parsed: ParsedDocument, *, pdf_path: Path) -> ParsedDocument:
        try:
            fitz = self._import_fitz()
        except Exception as exc:  # noqa: BLE001
            logger.warning("Table enrichment skipped: %s", exc)
            return parsed

        try:
            doc = fitz.open(pdf_path)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Table enrichment could not open PDF: %s", exc)
            return parsed

        try:
            existing = [
                b
                for b in parsed.blocks
                if b.block_type in _TABLE_TYPES
            ]
            recovered: list[ParsedBlock] = []
            for page_index in range(doc.page_count):
                page_number = page_index + 1
                page = doc.load_page(page_index)
                try:
                    finder = page.find_tables()
                    tables = list(getattr(finder, "tables", []) or [])
                except Exception:  # noqa: BLE001
                    continue

                existing_on_page = [b for b in existing if b.page_number == page_number]
                next_seq = self._next_sequence(parsed.blocks, page_number)
                for table in tables:
                    artifact = self._table_to_block(
                        table,
                        page_number=page_number,
                        sequence=next_seq,
                    )
                    if artifact is None:
                        continue
                    if self._overlaps_existing(artifact, existing_on_page):
                        continue
                    if self._overlaps_existing(artifact, recovered):
                        continue
                    recovered.append(artifact)
                    existing_on_page.append(artifact)
                    next_seq += 1

            if not recovered:
                return parsed

            blocks = list(parsed.blocks) + recovered
            blocks.sort(key=lambda b: (b.page_number, b.sequence, b.block_type))
            # Re-number sequences per page for stable reading order.
            blocks = self._renumber(blocks)
            return parsed.model_copy(update={"blocks": blocks})
        finally:
            doc.close()

    def _table_to_block(
        self,
        table,
        *,
        page_number: int,
        sequence: int,
    ) -> ParsedBlock | None:
        try:
            raw_rows = table.extract()
        except Exception:  # noqa: BLE001
            return None
        rows = self._clean_matrix(raw_rows)
        if not self._is_quality_table(rows):
            return None

        bbox = self._bbox_from_table(table)
        pipe = self._to_pipe_markdown(rows)
        wide = len(rows) > 30 or (rows and len(rows[0]) > 12)
        block_type = "complex_table_reference" if wide else "table"
        metadata = {
            "recovered_by": self.name,
            "source": "pymupdf_find_tables",
        }
        if wide:
            metadata.update(
                {
                    "is_visual": True,
                    "asset_type": "complex_table",
                    "caption": " ".join(rows[0])[:200] if rows else None,
                    "table_markdown": pipe,
                }
            )
        return ParsedBlock(
            page_number=page_number,
            sequence=sequence,
            block_type=block_type,
            text=pipe,
            bounding_box=bbox,
            confidence=0.75,
            extraction_method=ExtractionMethod.PYMUPDF,
            parser_or_engine=ParserName.PYMUPDF.value,
            metadata=metadata,
        )

    @staticmethod
    def _clean_matrix(raw_rows) -> list[list[str]]:
        if not raw_rows:
            return []
        norm: list[list[str]] = []
        for row in raw_rows:
            cells = [("" if c is None else str(c).replace("\n", " ").strip()) for c in row]
            norm.append(cells)
        width = max((len(r) for r in norm), default=0)
        if width == 0:
            return []
        norm = [r + [""] * (width - len(r)) for r in norm]
        keep = [i for i in range(width) if any(r[i] for r in norm)]
        if not keep:
            return []
        return [[r[i] for i in keep] for r in norm]

    @staticmethod
    def _is_quality_table(rows: list[list[str]]) -> bool:
        if len(rows) < _MIN_ROWS:
            return False
        cols = len(rows[0]) if rows else 0
        if cols < _MIN_COLS:
            return False
        total = len(rows) * cols
        filled = sum(1 for r in rows for c in r if c)
        if total == 0 or (filled / total) < _MIN_FILL_RATIO:
            return False
        # Reject paragraph-like false positives (long wrapped sentences as "cells").
        lengths = sorted(len(c) for r in rows for c in r if c)
        if lengths:
            mid = lengths[len(lengths) // 2]
            if mid > _MAX_MEDIAN_CELL_LEN and cols <= 4:
                return False
        # Require at least one row with multiple non-empty cells.
        multi = sum(1 for r in rows if sum(1 for c in r if c) >= 2)
        if multi < 2:
            return False
        return True

    @staticmethod
    def _to_pipe_markdown(rows: list[list[str]]) -> str:
        if not rows:
            return ""
        width = len(rows[0])
        header = rows[0]
        sep = ["---"] * width
        lines = [
            "| " + " | ".join(header) + " |",
            "| " + " | ".join(sep) + " |",
        ]
        lines.extend("| " + " | ".join(r) + " |" for r in rows[1:])
        return "\n".join(lines)

    @staticmethod
    def _bbox_from_table(table) -> BoundingBox | None:
        bbox = getattr(table, "bbox", None)
        if bbox is None:
            return None
        try:
            if hasattr(bbox, "x0"):
                return BoundingBox(
                    x0=float(bbox.x0),
                    y0=float(bbox.y0),
                    x1=float(bbox.x1),
                    y1=float(bbox.y1),
                )
            if isinstance(bbox, (list, tuple)) and len(bbox) >= 4:
                return BoundingBox(
                    x0=float(bbox[0]),
                    y0=float(bbox[1]),
                    x1=float(bbox[2]),
                    y1=float(bbox[3]),
                )
        except Exception:  # noqa: BLE001
            return None
        return None

    @staticmethod
    def _overlaps_existing(candidate: ParsedBlock, existing: list[ParsedBlock]) -> bool:
        cb = candidate.bounding_box
        if cb is None:
            # Fall back to exact pipe-text match.
            return any((e.text or "").strip() == (candidate.text or "").strip() for e in existing)
        for other in existing:
            ob = other.bounding_box
            if ob is None:
                continue
            if TableStructureEnricher._iou(cb, ob) >= _IOU_DEDUP_THRESHOLD:
                return True
        return False

    @staticmethod
    def _iou(a: BoundingBox, b: BoundingBox) -> float:
        x0 = max(a.x0, b.x0)
        y0 = max(a.y0, b.y0)
        x1 = min(a.x1, b.x1)
        y1 = min(a.y1, b.y1)
        inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
        if inter <= 0:
            return 0.0
        union = a.area() + b.area() - inter
        return inter / union if union > 0 else 0.0

    @staticmethod
    def _next_sequence(blocks: list[ParsedBlock], page_number: int) -> int:
        seqs = [b.sequence for b in blocks if b.page_number == page_number]
        return (max(seqs) + 1) if seqs else 0

    @staticmethod
    def _renumber(blocks: list[ParsedBlock]) -> list[ParsedBlock]:
        by_page: dict[int, list[ParsedBlock]] = {}
        for b in blocks:
            by_page.setdefault(b.page_number, []).append(b)
        out: list[ParsedBlock] = []
        for page in sorted(by_page):
            page_blocks = by_page[page]

            def sort_key(blk: ParsedBlock) -> tuple:
                y = blk.bounding_box.y0 if blk.bounding_box else float(blk.sequence)
                x = blk.bounding_box.x0 if blk.bounding_box else 0.0
                return (y, x, blk.sequence, blk.block_type)

            ordered = sorted(page_blocks, key=sort_key)
            for idx, blk in enumerate(ordered):
                out.append(blk.model_copy(update={"sequence": idx}))
        return out

    @staticmethod
    def _import_fitz():
        try:
            import pymupdf as fitz
        except ImportError as exc:
            raise RuntimeError("PyMuPDF is required for table enrichment") from exc
        # Otherwise find_tables() prints an advert into the command's JSON output.
        fitz.no_recommend_layout()
        return fitz
