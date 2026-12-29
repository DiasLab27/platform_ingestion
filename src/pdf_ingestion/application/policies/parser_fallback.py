"""Parser selection and fallback policy (independent of transient retries)."""

from __future__ import annotations

from pdf_ingestion.domain.enums.engines import ParserName
from pdf_ingestion.domain.exceptions.taxonomy import ParserFailure, ParserUnacceptableOutput
from pdf_ingestion.domain.models.common import LimitsConfig
from pdf_ingestion.domain.models.parsed import ParsedDocument, PdfInspectionReport


class ParserFallbackPolicy:
    def __init__(self, limits: LimitsConfig | None = None) -> None:
        self._limits = limits or LimitsConfig()

    def should_skip_to_ocr(self, inspection: PdfInspectionReport) -> bool:
        return inspection.is_image_only_document

    def is_acceptable(self, parsed: ParsedDocument) -> bool:
        if parsed.page_count <= 0:
            return False
        if parsed.total_characters < self._limits.min_doc_text_chars and not parsed.has_usable_text:
            return False
        usable_pages = sum(1 for p in parsed.pages if p.has_usable_text)
        if usable_pages == 0 and parsed.total_characters < self._limits.min_doc_text_chars:
            return False
        if parsed.confidence is not None and parsed.confidence < self._limits.min_parser_confidence:
            return False
        # Structurally unusable: pages present but no blocks and no text
        if not parsed.blocks and parsed.total_characters == 0:
            return False
        return True

    def next_parser(self, current: ParserName | None, *, inspection: PdfInspectionReport) -> ParserName | None:
        """
        Decision tree:
        1. image-only -> None (caller routes to OCR)
        2. else Docling first
        3. else PyMuPDF fallback
        """
        if inspection.is_image_only_document:
            return None
        if current is None:
            return ParserName.DOCLING
        if current == ParserName.DOCLING:
            return ParserName.PYMUPDF
        return None

    def classify_failure(self, parsed: ParsedDocument | None, error: Exception | None) -> Exception:
        if error is not None:
            if isinstance(error, (ParserFailure, ParserUnacceptableOutput)):
                return error
            return ParserFailure(str(error)[:500])
        if parsed is None:
            return ParserFailure("Parser returned no document")
        return ParserUnacceptableOutput(
            f"Parser {parsed.parser_name.value} output unacceptable "
            f"(chars={parsed.total_characters}, pages={parsed.page_count})"
        )
