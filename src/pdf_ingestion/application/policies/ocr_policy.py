"""Page-level OCR decision policy."""

from __future__ import annotations

from pdf_ingestion.domain.enums.engines import OcrPolicy
from pdf_ingestion.domain.models.common import LimitsConfig
from pdf_ingestion.domain.models.parsed import ParsedDocument, ParsedPage, PdfInspectionReport
from pdf_ingestion.domain.models.request import PdfIngestionRequest


class OcrDecisionPolicy:
    def __init__(self, limits: LimitsConfig | None = None) -> None:
        self._limits = limits or LimitsConfig()

    def pages_requiring_ocr(
        self,
        *,
        request: PdfIngestionRequest,
        parsed: ParsedDocument | None,
        inspection: PdfInspectionReport | None,
    ) -> list[int]:
        policy = request.ocr_policy
        if policy == OcrPolicy.NEVER:
            return []
        if policy == OcrPolicy.FORCE:
            if request.ocr_pages:
                return list(request.ocr_pages)
            page_count = (
                parsed.page_count
                if parsed is not None
                else (inspection.page_count if inspection else 0)
            )
            return list(range(1, page_count + 1))
        if policy == OcrPolicy.PAGES:
            return list(request.ocr_pages)

        # AUTO
        required: set[int] = set()
        if inspection and inspection.is_image_only_document:
            required.update(range(1, inspection.page_count + 1))
        if inspection:
            required.update(inspection.image_only_pages)
            required.update(inspection.likely_scanned_pages)

        if parsed is None:
            return sorted(required)

        if not parsed.has_usable_text and parsed.page_count:
            required.update(p.page_number for p in parsed.pages)

        for page in parsed.pages:
            if self._page_needs_ocr(page):
                required.add(page.page_number)

        # Never OCR pages the primary parser already extracted usable text from.
        # Doing so was wiping Docling tables (especially complex/scanned appendix tables).
        usable_pages = {
            p.page_number
            for p in parsed.pages
            if p.has_usable_text
            and p.char_count >= self._limits.min_text_chars_for_usable_page
        }
        required -= usable_pages

        return sorted(required)

    def _page_needs_ocr(self, page: ParsedPage) -> bool:
        if page.ocr_required or page.is_image_only or page.is_likely_scanned:
            return True
        if page.failed:
            return True
        if not page.has_usable_text:
            return True
        if page.char_count < self._limits.min_text_chars_for_usable_page:
            return True
        return False

    def accept_ocr_result(self, text: str, confidence: float) -> bool:
        if confidence < self._limits.min_ocr_confidence:
            return False
        if len(text.strip()) < self._limits.min_text_chars_for_usable_page:
            return False
        return True
