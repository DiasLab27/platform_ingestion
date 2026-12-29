"""PyMuPDF parser adapter — vendor types never escape this module."""

from __future__ import annotations

import logging
from pathlib import Path

from pdf_ingestion.domain.enums.engines import ExtractionMethod, ParserName
from pdf_ingestion.domain.exceptions.taxonomy import (
    ParserFailure,
    StructuralUnreadableError,
    UnsupportedEncryptionError,
)
from pdf_ingestion.domain.models.common import BoundingBox
from pdf_ingestion.domain.models.parsed import (
    ParsedBlock,
    ParsedDocument,
    ParsedPage,
    PdfInspectionReport,
)

logger = logging.getLogger(__name__)

_MIN_CHARS_USABLE = 20


class PyMuPdfParser:
    name = ParserName.PYMUPDF.value
    version = "1.0.0"

    def inspect(self, path: Path) -> PdfInspectionReport:
        fitz = self._import_fitz()
        try:
            doc = fitz.open(path)
        except Exception as exc:  # noqa: BLE001
            raise StructuralUnreadableError(str(exc)[:500]) from exc

        try:
            if doc.is_encrypted:
                # Prefer not to prompt for passwords in batch pipelines
                if not doc.authenticate(""):
                    return PdfInspectionReport(
                        page_count=doc.page_count,
                        is_structurally_readable=False,
                        is_encrypted=True,
                        encryption_supported=False,
                    )

            image_only: list[int] = []
            scanned: list[int] = []
            with_images: list[int] = []
            dims: list[tuple[float, float]] = []
            pages_with_text = 0
            densities: list[float] = []

            for i in range(doc.page_count):
                page = doc.load_page(i)
                rect = page.rect
                dims.append((float(rect.width), float(rect.height)))
                text = page.get_text("text") or ""
                char_count = len(text.strip())
                area = max(1.0, float(rect.width) * float(rect.height))
                density = char_count / area
                densities.append(density)
                images = page.get_images(full=True) or []
                if images:
                    with_images.append(i + 1)
                if char_count >= _MIN_CHARS_USABLE:
                    pages_with_text += 1
                else:
                    image_only.append(i + 1)
                    if images:
                        scanned.append(i + 1)

            avg_density = sum(densities) / len(densities) if densities else 0.0
            is_image_only = doc.page_count > 0 and pages_with_text == 0
            return PdfInspectionReport(
                page_count=doc.page_count,
                pages_with_text=pages_with_text,
                image_only_pages=image_only,
                likely_scanned_pages=scanned,
                pages_with_images=with_images,
                average_text_density=avg_density,
                is_image_only_document=is_image_only,
                is_structurally_readable=True,
                is_encrypted=bool(doc.is_encrypted),
                encryption_supported=True,
                page_dimensions=dims,
            )
        finally:
            doc.close()

    def parse(self, path: Path, *, document_id: str, checksum_sha256: str) -> ParsedDocument:
        fitz = self._import_fitz()
        try:
            doc = fitz.open(path)
        except Exception as exc:  # noqa: BLE001
            raise ParserFailure(str(exc)[:500]) from exc

        try:
            if doc.is_encrypted and not doc.authenticate(""):
                raise UnsupportedEncryptionError()

            pages: list[ParsedPage] = []
            blocks: list[ParsedBlock] = []
            total_chars = 0
            meta = doc.metadata or {}

            for i in range(doc.page_count):
                page = doc.load_page(i)
                rect = page.rect
                text = page.get_text("text") or ""
                char_count = len(text.strip())
                total_chars += char_count
                images = page.get_images(full=True) or []
                area = max(1.0, float(rect.width) * float(rect.height))
                density = char_count / area
                usable = char_count >= _MIN_CHARS_USABLE
                parsed_page = ParsedPage(
                    page_number=i + 1,
                    width=float(rect.width),
                    height=float(rect.height),
                    text=text,
                    char_count=char_count,
                    has_usable_text=usable,
                    is_image_only=not usable,
                    is_likely_scanned=not usable and bool(images),
                    has_embedded_images=bool(images),
                    text_density=density,
                    confidence=0.85 if usable else 0.2,
                )
                pages.append(parsed_page)

                page_blocks: list[ParsedBlock] = []
                for b in page.get_text("blocks") or []:
                    # b: (x0, y0, x1, y1, text, block_no, block_type)
                    if len(b) < 5:
                        continue
                    btext = (b[4] or "").strip()
                    if not btext:
                        continue
                    page_blocks.append(
                        ParsedBlock(
                            page_number=i + 1,
                            sequence=0,
                            block_type="paragraph",
                            text=btext,
                            bounding_box=BoundingBox(
                                x0=float(b[0]),
                                y0=float(b[1]),
                                x1=float(b[2]),
                                y1=float(b[3]),
                            ),
                            confidence=0.85,
                            extraction_method=ExtractionMethod.PYMUPDF,
                            parser_or_engine=self.name,
                        )
                    )

                for img in images:
                    bbox = self._image_bbox(page, img)
                    page_blocks.append(
                        ParsedBlock(
                            page_number=i + 1,
                            sequence=0,
                            block_type="image_reference",
                            text="",
                            bounding_box=bbox,
                            extraction_method=ExtractionMethod.PYMUPDF,
                            parser_or_engine=self.name,
                            metadata={"is_visual": True, "asset_type": "image"},
                        )
                    )

                page_blocks.sort(
                    key=lambda blk: (
                        blk.bounding_box.y0 if blk.bounding_box else 0.0,
                        blk.bounding_box.x0 if blk.bounding_box else 0.0,
                        blk.block_type,
                    )
                )
                for seq, blk in enumerate(page_blocks):
                    blocks.append(blk.model_copy(update={"sequence": seq}))

            inspection = self.inspect(path)
            return ParsedDocument(
                document_id=document_id,
                checksum_sha256=checksum_sha256,
                page_count=doc.page_count,
                pages=pages,
                blocks=blocks,
                parser_name=ParserName.PYMUPDF,
                parser_version=getattr(fitz, "__doc__", None) and self.version or self.version,
                confidence=0.85 if total_chars else 0.1,
                total_characters=total_chars,
                inspection=inspection,
                metadata={
                    "title": meta.get("title"),
                    "author": meta.get("author"),
                    "subject": meta.get("subject"),
                    "creator": meta.get("creator"),
                    "producer": meta.get("producer"),
                },
            )
        except (UnsupportedEncryptionError, ParserFailure):
            raise
        except Exception as exc:  # noqa: BLE001
            raise ParserFailure(str(exc)[:500]) from exc
        finally:
            doc.close()

    @staticmethod
    def _image_bbox(page, img) -> BoundingBox | None:
        try:
            xref = img[0] if img else None
            rects = []
            if xref is not None and hasattr(page, "get_image_rects"):
                rects = list(page.get_image_rects(xref) or [])
            if not rects and hasattr(page, "get_image_info"):
                for info in page.get_image_info(xrefs=True) or []:
                    if xref is not None and info.get("xref") not in {xref, None}:
                        continue
                    bbox = info.get("bbox")
                    if bbox and len(bbox) >= 4:
                        return BoundingBox(
                            x0=float(bbox[0]),
                            y0=float(bbox[1]),
                            x1=float(bbox[2]),
                            y1=float(bbox[3]),
                        )
            if not rects:
                return None
            rect = rects[0]
            return BoundingBox(
                x0=float(rect.x0),
                y0=float(rect.y0),
                x1=float(rect.x1),
                y1=float(rect.y1),
            )
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _import_fitz():
        try:
            import fitz  # type: ignore
        except ImportError as exc:
            raise ParserFailure(
                "PyMuPDF (fitz) is not installed. Install with: pip install pymupdf"
            ) from exc
        return fitz
