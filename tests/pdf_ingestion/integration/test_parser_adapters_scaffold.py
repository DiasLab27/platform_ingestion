"""
Integration-test scaffolding for real parser adapters.

These tests are skipped unless RUN_PARSER_INTEGRATION=1 and optional deps exist.
They exercise Docling/PyMuPDF against a tiny real PDF when available.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_PARSER_INTEGRATION") != "1",
    reason="Set RUN_PARSER_INTEGRATION=1 to run real parser adapter tests",
)


def _minimal_pdf(path: Path) -> Path:
    """Write a minimal valid-enough PDF for PyMuPDF when reportlab is unavailable."""
    # Prefer reportlab if present for a cleaner text PDF
    try:
        from reportlab.pdfgen import canvas  # type: ignore

        c = canvas.Canvas(str(path))
        c.drawString(72, 720, "Integration test hello world")
        c.showPage()
        c.save()
        return path
    except ImportError:
        # Fallback: still useful for signature/open tests
        path.write_bytes(
            b"%PDF-1.4\n1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n"
            b"2 0 obj<< /Type /Pages /Kids [3 0 R] /Count 1 >>endobj\n"
            b"3 0 obj<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>endobj\n"
            b"xref\n0 4\n0000000000 65535 f \n0000000010 00000 n \n"
            b"0000000060 00000 n \n0000000115 00000 n \n"
            b"trailer<< /Size 4 /Root 1 0 R >>\nstartxref\n190\n%%EOF\n"
        )
        return path


def test_pymupdf_parser_real(tmp_path: Path):
    fitz = pytest.importorskip("pymupdf")
    from pdf_ingestion.adapters.parsers.pymupdf.parser import PyMuPdfParser

    pdf = _minimal_pdf(tmp_path / "real.pdf")
    parser = PyMuPdfParser()
    inspection = parser.inspect(pdf)
    assert inspection.page_count >= 1
    parsed = parser.parse(pdf, document_id="int-1", checksum_sha256="b" * 64)
    assert parsed.page_count >= 1
    assert parsed.parser_name.value == "pymupdf"
    assert fitz is not None


def test_docling_parser_real(tmp_path: Path):
    pytest.importorskip("docling")
    from pdf_ingestion.adapters.parsers.docling.parser import DoclingParser

    pdf = _minimal_pdf(tmp_path / "real.pdf")
    parser = DoclingParser()
    parsed = parser.parse(pdf, document_id="int-2", checksum_sha256="c" * 64)
    assert parsed.document_id == "int-2"
