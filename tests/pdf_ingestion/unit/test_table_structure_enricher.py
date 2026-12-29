"""Tests for PyMuPDF table structure recovery."""

from __future__ import annotations

from pathlib import Path

import pytest

from pdf_ingestion.application.services.table_structure_enricher import TableStructureEnricher
from pdf_ingestion.domain.enums.engines import ExtractionMethod, ParserName
from pdf_ingestion.domain.models.common import BoundingBox
from pdf_ingestion.domain.models.parsed import ParsedBlock, ParsedDocument, ParsedPage


def test_enricher_recovers_tables_from_ice_report():
    pytest.importorskip("pymupdf")
    pdf = Path(__file__).resolve().parents[3] / "examples" / "iceAnnualReportFY2024.pdf"
    if not pdf.exists():
        pytest.skip("optional local fixture: examples/iceAnnualReportFY2024.pdf")

    parsed = ParsedDocument(
        document_id="ice",
        checksum_sha256="b" * 64,
        page_count=103,
        pages=[
            ParsedPage(page_number=p, text="x" * 40, char_count=40, has_usable_text=True)
            for p in range(1, 104)
        ],
        blocks=[
            ParsedBlock(
                page_number=96,
                sequence=0,
                block_type="table",
                text="| A | B |\n| --- | --- |\n| 1 | 2 |",
                bounding_box=BoundingBox(x0=50, y0=50, x1=500, y1=700),
                extraction_method=ExtractionMethod.DOCLING,
                parser_or_engine=ParserName.DOCLING.value,
            )
        ],
        parser_name=ParserName.DOCLING,
        total_characters=4000,
        confidence=0.9,
    )
    enriched = TableStructureEnricher().enrich(parsed, pdf_path=pdf)
    recovered = [
        b
        for b in enriched.blocks
        if b.metadata.get("recovered_by") == "pymupdf_table_enricher"
    ]
    assert len(recovered) >= 8
    # Scanned/appendix-style tables on late pages should be recovered.
    recovered_pages = {b.page_number for b in recovered}
    assert recovered_pages.intersection({93, 94, 95, 98, 99, 100, 101, 102})
    # Existing Docling table remains.
    assert any(
        b.page_number == 96 and b.parser_or_engine == ParserName.DOCLING.value
        for b in enriched.blocks
        if b.block_type == "table"
    )


def test_ocr_policy_skips_usable_pages():
    from pdf_ingestion.application.policies.ocr_policy import OcrDecisionPolicy
    from pdf_ingestion.domain.enums.engines import OcrPolicy
    from pdf_ingestion.domain.models.parsed import PdfInspectionReport
    from pdf_ingestion.domain.models.request import PdfIngestionRequest

    parsed = ParsedDocument(
        document_id="d",
        checksum_sha256="c" * 64,
        page_count=2,
        pages=[
            ParsedPage(page_number=1, text="hello " * 20, char_count=120, has_usable_text=True),
            ParsedPage(page_number=2, text="", char_count=0, has_usable_text=False, is_image_only=True),
        ],
        blocks=[],
        parser_name=ParserName.DOCLING,
        total_characters=120,
    )
    inspection = PdfInspectionReport(
        page_count=2,
        image_only_pages=[2],
        likely_scanned_pages=[1, 2],  # page 1 wrongly flagged
    )
    req = PdfIngestionRequest(
        document_id="d",
        source_uri="x.pdf",
        contract_version="1.0.0",
        parser_policy_version="1.0.0",
        ocr_policy=OcrPolicy.AUTO,
    )
    pages = OcrDecisionPolicy().pages_requiring_ocr(
        request=req, parsed=parsed, inspection=inspection
    )
    assert pages == [2]
