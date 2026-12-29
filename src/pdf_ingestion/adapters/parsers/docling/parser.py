"""Docling parser adapter — SDK objects stay inside this module."""

from __future__ import annotations

import logging
from collections import defaultdict
from pathlib import Path
from typing import Any

from pdf_ingestion.domain.enums.engines import ExtractionMethod, ParserName
from pdf_ingestion.domain.exceptions.taxonomy import ParserFailure
from pdf_ingestion.domain.models.common import BoundingBox
from pdf_ingestion.domain.models.parsed import (
    ParsedBlock,
    ParsedDocument,
    ParsedPage,
    PdfInspectionReport,
)

logger = logging.getLogger(__name__)

_COMPLEX_TABLE_ROW_THRESHOLD = 30
_COMPLEX_TABLE_COL_THRESHOLD = 12


class DoclingParser:
    name = ParserName.DOCLING.value
    version = "1.0.0"

    def __init__(self, *, timeout_seconds: float = 120.0) -> None:
        self._timeout_seconds = timeout_seconds

    def inspect(self, path: Path) -> PdfInspectionReport:
        # Lightweight inspection is delegated to PyMuPDF in the processor.
        # Keep a minimal stub for protocol completeness.
        return PdfInspectionReport(is_structurally_readable=True)

    def parse(self, path: Path, *, document_id: str, checksum_sha256: str) -> ParsedDocument:
        converter = self._build_converter()
        try:
            result = converter.convert(str(path))
        except Exception as exc:  # noqa: BLE001
            raise ParserFailure(f"Docling conversion failed: {exc}") from exc

        try:
            document = result.document
            page_heights = self._page_heights(document)
            page_widths = self._page_widths(document)
            page_count = len(page_heights) or len(getattr(document, "pages", {}) or {}) or 1

            blocks: list[ParsedBlock] = []
            page_texts: dict[int, list[str]] = defaultdict(list)
            pages_with_images: set[int] = set()
            sequence_by_page: dict[int, int] = defaultdict(int)

            items = self._iter_document_items(document)
            if items:
                for item in items:
                    page_no, bbox = self._provenance(item, page_heights)
                    if page_no is None:
                        page_no = 1
                    label = str(getattr(item, "label", "") or "").lower()
                    block_type, text, metadata = self._item_to_block(
                        item, document=document, label=label
                    )
                    if block_type is None:
                        continue
                    if not text.strip() and not metadata.get("is_visual"):
                        continue

                    seq = sequence_by_page[page_no]
                    sequence_by_page[page_no] = seq + 1
                    if metadata.get("is_visual"):
                        pages_with_images.add(page_no)
                    # Count table text toward page usability even when also marked visual
                    # (complex tables). Otherwise OCR replaces the page and wipes tables.
                    if text.strip() and (
                        not metadata.get("is_visual")
                        or block_type in {"table", "complex_table_reference"}
                    ):
                        page_texts[page_no].append(text.strip())

                    blocks.append(
                        ParsedBlock(
                            page_number=page_no,
                            sequence=seq,
                            block_type=block_type,
                            text=text,
                            bounding_box=bbox,
                            confidence=0.9,
                            extraction_method=ExtractionMethod.DOCLING,
                            parser_or_engine=self.name,
                            metadata=metadata,
                        )
                    )
            else:
                # Last-resort: split markdown export into reading-order chunks.
                blocks, page_texts, page_count = self._blocks_from_markdown_export(
                    document, page_count=page_count
                )

            pages = self._build_pages(
                page_count=page_count,
                page_texts=page_texts,
                page_widths=page_widths,
                page_heights=page_heights,
                pages_with_images=pages_with_images,
                blocks=blocks,
            )
            total_chars = sum(p.char_count for p in pages)
            return ParsedDocument(
                document_id=document_id,
                checksum_sha256=checksum_sha256,
                page_count=len(pages) or page_count,
                pages=pages,
                blocks=blocks,
                parser_name=ParserName.DOCLING,
                parser_version=self.version,
                confidence=0.9 if total_chars else 0.1,
                total_characters=total_chars,
                metadata={"title": getattr(document, "name", None)},
            )
        except ParserFailure:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ParserFailure(f"Docling normalization failed: {exc}") from exc

    def _item_to_block(
        self, item: Any, *, document: Any, label: str
    ) -> tuple[str | None, str, dict[str, Any]]:
        type_name = type(item).__name__
        text = (getattr(item, "text", None) or "").strip()

        if type_name == "TableItem" or label == "table":
            table_md = self._table_markdown(item, document)
            rows = [r for r in table_md.splitlines() if r.strip().startswith("|")]
            wide = any(r.count("|") > _COMPLEX_TABLE_COL_THRESHOLD for r in rows)
            if len(rows) > _COMPLEX_TABLE_ROW_THRESHOLD or wide:
                caption = self._safe_caption(item, document) or (rows[0][:200] if rows else "")
                return (
                    "complex_table_reference",
                    table_md or caption,
                    {
                        "is_visual": True,
                        "asset_type": "complex_table",
                        "caption": caption or None,
                        "table_markdown": table_md or None,
                    },
                )
            return "table", table_md or text, {}

        if type_name == "PictureItem" or label in {"picture", "chart"}:
            # Captions are usually separate Docling items in reading order; avoid
            # duplicating them on the visual placeholder when that happens.
            asset_type = "chart" if label == "chart" else "image"
            block_type = "chart_reference" if asset_type == "chart" else "image_reference"
            return (
                block_type,
                "",
                {
                    "is_visual": True,
                    "asset_type": asset_type,
                },
            )

        if type_name == "CodeItem" or label == "code":
            return "code", text, {}

        if type_name == "ListItem" or label == "list_item":
            return "list", text, {}

        if type_name in {"TitleItem", "SectionHeaderItem"} or label in {"title", "section_header"}:
            if label == "title" or type_name == "TitleItem":
                return "title", text, {}
            return "heading", text, {}

        if label == "caption":
            return "caption", text, {}

        if label in {"page_header", "page_footer", "footnote"}:
            # Keep footnotes; drop repeating headers/footers from body flow.
            if label == "footnote" and text:
                return "paragraph", text, {}
            return None, "", {}

        if text:
            return "paragraph", text, {}
        return None, "", {}

    @staticmethod
    def _iter_document_items(document: Any) -> list[Any]:
        if not hasattr(document, "iterate_items"):
            return []
        items: list[Any] = []
        try:
            for item, _level in document.iterate_items():
                items.append(item)
        except Exception:  # noqa: BLE001
            logger.warning("Docling iterate_items failed; falling back to markdown export")
            return []
        return items

    def _blocks_from_markdown_export(
        self, document: Any, *, page_count: int
    ) -> tuple[list[ParsedBlock], dict[int, list[str]], int]:
        text = ""
        if hasattr(document, "export_to_markdown"):
            try:
                text = document.export_to_markdown(
                    page_break_placeholder="<!-- page-break -->"
                ) or ""
            except TypeError:
                text = document.export_to_markdown() or ""
        elif hasattr(document, "export_to_text"):
            text = document.export_to_text() or ""

        chunks_by_page: list[list[str]]
        if "<!-- page-break -->" in text:
            raw_pages = text.split("<!-- page-break -->")
            chunks_by_page = [[c.strip() for c in p.split("\n\n") if c.strip()] for p in raw_pages]
        else:
            chunks = [c.strip() for c in text.split("\n\n") if c.strip()]
            # Keep reading order; approximate pages only when Docling omitted page markers.
            if page_count > 1 and chunks:
                size = max(1, (len(chunks) + page_count - 1) // page_count)
                chunks_by_page = [chunks[i : i + size] for i in range(0, len(chunks), size)]
            else:
                chunks_by_page = [chunks]

        blocks: list[ParsedBlock] = []
        page_texts: dict[int, list[str]] = defaultdict(list)
        for page_idx, chunks in enumerate(chunks_by_page, start=1):
            for seq, chunk in enumerate(chunks):
                btype = self._guess_block_type(chunk)
                meta: dict[str, Any] = {}
                if btype == "table":
                    rows = [r for r in chunk.splitlines() if r.strip().startswith("|")]
                    if len(rows) > _COMPLEX_TABLE_ROW_THRESHOLD or any(
                        r.count("|") > _COMPLEX_TABLE_COL_THRESHOLD for r in rows
                    ):
                        btype = "complex_table_reference"
                        meta = {
                            "is_visual": True,
                            "asset_type": "complex_table",
                            "caption": rows[0][:200] if rows else None,
                            "table_markdown": chunk,
                        }
                elif "![" in chunk or chunk.strip() == "<!-- image -->":
                    btype = "image_reference"
                    meta = {"is_visual": True, "asset_type": "image"}
                blocks.append(
                    ParsedBlock(
                        page_number=page_idx,
                        sequence=seq,
                        block_type=btype,
                        text=chunk,
                        confidence=0.85,
                        extraction_method=ExtractionMethod.DOCLING,
                        parser_or_engine=self.name,
                        metadata=meta,
                    )
                )
                if not meta.get("is_visual"):
                    page_texts[page_idx].append(chunk)
        return blocks, page_texts, max(page_count, len(chunks_by_page), 1)

    def _build_pages(
        self,
        *,
        page_count: int,
        page_texts: dict[int, list[str]],
        page_widths: dict[int, float],
        page_heights: dict[int, float],
        pages_with_images: set[int],
        blocks: list[ParsedBlock],
    ) -> list[ParsedPage]:
        max_page = max([page_count, *page_texts.keys(), *page_heights.keys(), 0] + [b.page_number for b in blocks])
        pages: list[ParsedPage] = []
        for pno in range(1, max_page + 1):
            ptext = "\n\n".join(page_texts.get(pno, []))
            char_count = len(ptext.strip())
            pages.append(
                ParsedPage(
                    page_number=pno,
                    width=page_widths.get(pno),
                    height=page_heights.get(pno),
                    text=ptext,
                    char_count=char_count,
                    has_usable_text=char_count >= 20,
                    is_image_only=char_count < 20 and pno in pages_with_images,
                    has_embedded_images=pno in pages_with_images,
                    confidence=0.9 if char_count >= 20 else 0.2,
                )
            )
        return pages

    @staticmethod
    def _page_heights(document: Any) -> dict[int, float]:
        pages = getattr(document, "pages", None) or {}
        heights: dict[int, float] = {}
        if isinstance(pages, dict):
            for key, page in pages.items():
                try:
                    pno = int(getattr(page, "page_no", key))
                except (TypeError, ValueError):
                    continue
                size = getattr(page, "size", None)
                height = float(getattr(size, "height", 0) or 0)
                if height > 0:
                    heights[pno] = height
        return heights

    @staticmethod
    def _page_widths(document: Any) -> dict[int, float]:
        pages = getattr(document, "pages", None) or {}
        widths: dict[int, float] = {}
        if isinstance(pages, dict):
            for key, page in pages.items():
                try:
                    pno = int(getattr(page, "page_no", key))
                except (TypeError, ValueError):
                    continue
                size = getattr(page, "size", None)
                width = float(getattr(size, "width", 0) or 0)
                if width > 0:
                    widths[pno] = width
        return widths

    def _provenance(
        self, item: Any, page_heights: dict[int, float]
    ) -> tuple[int | None, BoundingBox | None]:
        prov = getattr(item, "prov", None) or []
        if not prov:
            return None, None
        first = prov[0]
        page_no = getattr(first, "page_no", None)
        try:
            page_no_int = int(page_no) if page_no is not None else None
        except (TypeError, ValueError):
            page_no_int = None
        bbox = self._to_bbox(getattr(first, "bbox", None), page_heights.get(page_no_int or 0))
        return page_no_int, bbox

    @staticmethod
    def _to_bbox(raw: Any, page_height: float | None) -> BoundingBox | None:
        if raw is None:
            return None
        try:
            origin = str(getattr(raw, "coord_origin", "") or "")
            left = float(raw.l)
            right = float(raw.r)
            top = float(raw.t)
            bottom = float(raw.b)
            # Normalize to top-left PDF coordinates used by PyMuPDF crops.
            if "BOTTOMLEFT" in origin.upper() and page_height:
                top_tl = page_height - top
                bottom_tl = page_height - bottom
                y0, y1 = sorted((top_tl, bottom_tl))
            else:
                y0, y1 = sorted((top, bottom))
            x0, x1 = sorted((left, right))
            if x1 <= x0 or y1 <= y0:
                return None
            return BoundingBox(x0=x0, y0=y0, x1=x1, y1=y1)
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _table_markdown(item: Any, document: Any) -> str:
        if hasattr(item, "export_to_markdown"):
            try:
                return (item.export_to_markdown(doc=document) or "").strip()
            except TypeError:
                try:
                    return (item.export_to_markdown() or "").strip()
                except Exception:  # noqa: BLE001
                    return ""
            except Exception:  # noqa: BLE001
                return ""
        return (getattr(item, "text", None) or "").strip()

    @staticmethod
    def _safe_caption(item: Any, document: Any) -> str:
        if hasattr(item, "caption_text"):
            try:
                return (item.caption_text(document) or "").strip()
            except Exception:  # noqa: BLE001
                pass
        captions = getattr(item, "captions", None) or []
        parts: list[str] = []
        for cap in captions:
            text = getattr(cap, "text", None)
            if text:
                parts.append(str(text).strip())
        return " ".join(parts).strip()

    @staticmethod
    def _guess_block_type(text: str) -> str:
        stripped = text.lstrip()
        if stripped.startswith("# "):
            return "title"
        if stripped.startswith("##"):
            return "heading"
        if stripped.startswith(("- ", "* ", "1. ")):
            return "list"
        if stripped.startswith("```"):
            return "code"
        if stripped.startswith("|"):
            return "table"
        return "paragraph"

    def _build_converter(self):
        try:
            from docling.document_converter import DocumentConverter  # type: ignore
        except ImportError as exc:
            raise ParserFailure(
                "Docling is not installed. Install with: pip install docling"
            ) from exc
        return DocumentConverter()
