"""Policy unit tests: retry, parser fallback, OCR decisions."""

from __future__ import annotations

from pdf_ingestion.application.policies.ocr_policy import OcrDecisionPolicy
from pdf_ingestion.application.policies.parser_fallback import ParserFallbackPolicy
from pdf_ingestion.application.policies.retry import RetryPolicy
from pdf_ingestion.domain.enums.engines import OcrPolicy as OcrPolicyEnum
from pdf_ingestion.domain.enums.engines import ParserName
from pdf_ingestion.domain.exceptions.taxonomy import (
    PermanentValidationError,
    TransientInfrastructureError,
)
from pdf_ingestion.domain.models.common import LimitsConfig, RetryConfig
from pdf_ingestion.domain.models.parsed import ParsedDocument, ParsedPage, PdfInspectionReport
from pdf_ingestion.domain.models.request import PdfIngestionRequest


def test_retry_retries_transient_only():
    calls = {"n": 0}

    def op():
        calls["n"] += 1
        if calls["n"] < 3:
            raise TransientInfrastructureError("temp")
        return "ok"

    policy = RetryPolicy(RetryConfig(max_attempts=3, initial_delay_seconds=0.0, jitter=0.0))
    assert policy.run(op) == "ok"
    assert calls["n"] == 3


def test_retry_does_not_retry_permanent():
    policy = RetryPolicy(RetryConfig(max_attempts=5, initial_delay_seconds=0.0, jitter=0.0))
    try:
        policy.run(lambda: (_ for _ in ()).throw(PermanentValidationError("nope")))
        raise AssertionError("expected failure")
    except PermanentValidationError:
        pass


def test_parser_fallback_image_only_skips_parsers():
    policy = ParserFallbackPolicy()
    inspection = PdfInspectionReport(is_image_only_document=True, page_count=2)
    assert policy.should_skip_to_ocr(inspection) is True
    assert policy.next_parser(None, inspection=inspection) is None


def test_parser_fallback_sequence():
    policy = ParserFallbackPolicy()
    inspection = PdfInspectionReport(is_image_only_document=False, page_count=1)
    assert policy.next_parser(None, inspection=inspection) == ParserName.DOCLING
    assert policy.next_parser(ParserName.DOCLING, inspection=inspection) == ParserName.PYMUPDF
    assert policy.next_parser(ParserName.PYMUPDF, inspection=inspection) is None


def test_ocr_auto_selects_only_bad_pages():
    policy = OcrDecisionPolicy(LimitsConfig(min_text_chars_for_usable_page=20))
    request = PdfIngestionRequest(
        document_id="d",
        source_uri="file:///x.pdf",
        ocr_policy=OcrPolicyEnum.AUTO,
    )
    parsed = ParsedDocument(
        document_id="d",
        checksum_sha256="a" * 64,
        page_count=3,
        pages=[
            ParsedPage(page_number=1, text="good " * 20, char_count=100, has_usable_text=True),
            ParsedPage(page_number=2, text="", char_count=0, has_usable_text=False, is_image_only=True),
            ParsedPage(page_number=3, text="ok " * 20, char_count=60, has_usable_text=True),
        ],
        total_characters=160,
    )
    pages = policy.pages_requiring_ocr(request=request, parsed=parsed, inspection=None)
    assert pages == [2]
