"""Configurable quality rule engine (separate from Pydantic validation)."""

from __future__ import annotations

from pdf_ingestion.domain.enums.codes import QualityOutcome, Severity
from pdf_ingestion.domain.models.canonical import CanonicalDocument
from pdf_ingestion.domain.models.common import LimitsConfig
from pdf_ingestion.domain.models.quality import QualityCheckResult, QualityReport


class QualityRuleEngine:
    def __init__(self, limits: LimitsConfig | None = None) -> None:
        self._limits = limits or LimitsConfig()

    def evaluate(self, document: CanonicalDocument) -> QualityReport:
        checks: list[QualityCheckResult] = []
        page_count = document.page_count
        total_chars = document.total_characters
        block_count = len(document.blocks)
        empty_pages = sum(1 for p in document.pages if p.char_count == 0 and not p.ocr_applied)
        failed_pages = sum(1 for p in document.pages if p.failed)
        empty_ratio = (empty_pages / page_count) if page_count else 1.0
        failed_ratio = (failed_pages / page_count) if page_count else 1.0
        missing_pages = page_count == 0

        checks.append(
            self._check(
                "page_count_present",
                Severity.ERROR,
                page_count,
                1,
                page_count >= 1,
                "Document must contain at least one page",
            )
        )
        checks.append(
            self._check(
                "page_count_bound",
                Severity.ERROR,
                page_count,
                self._limits.max_pages,
                page_count <= self._limits.max_pages,
                "Page count exceeds configured maximum",
            )
        )
        checks.append(
            self._check(
                "extracted_text_volume",
                Severity.ERROR,
                total_chars,
                self._limits.min_doc_text_chars,
                total_chars >= self._limits.min_doc_text_chars,
                "Extracted text volume below minimum threshold",
            )
        )
        checks.append(
            self._check(
                "empty_page_ratio",
                Severity.WARNING,
                round(empty_ratio, 4),
                self._limits.max_empty_page_ratio,
                empty_ratio <= self._limits.max_empty_page_ratio,
                "Empty-page ratio exceeds threshold",
            )
        )
        checks.append(
            self._check(
                "block_count_present",
                Severity.WARNING,
                block_count,
                1,
                block_count >= 1,
                "No document blocks extracted",
            )
        )
        checks.append(
            self._check(
                "block_count_bound",
                Severity.ERROR,
                block_count,
                self._limits.max_blocks,
                block_count <= self._limits.max_blocks,
                "Block count exceeds configured maximum",
            )
        )
        checks.append(
            self._check(
                "required_fields",
                Severity.ERROR,
                bool(document.document_id and document.source_checksum_sha256),
                True,
                bool(document.document_id and document.source_checksum_sha256),
                "Required identity fields missing",
            )
        )
        avg_conf = self._avg_confidence(document)
        checks.append(
            self._check(
                "parser_confidence",
                Severity.WARNING,
                avg_conf,
                self._limits.min_parser_confidence,
                avg_conf is None or avg_conf >= self._limits.min_parser_confidence,
                "Average parser confidence below threshold",
            )
        )
        ocr_conf = self._avg_ocr_confidence(document)
        checks.append(
            self._check(
                "ocr_confidence",
                Severity.WARNING,
                ocr_conf,
                self._limits.min_ocr_confidence,
                ocr_conf is None or ocr_conf >= self._limits.min_ocr_confidence,
                "Average OCR confidence below threshold",
            )
        )
        checks.append(
            self._check(
                "failed_page_ratio",
                Severity.ERROR,
                round(failed_ratio, 4),
                self._limits.max_failed_page_ratio,
                failed_ratio <= self._limits.max_failed_page_ratio,
                "Failed-page ratio exceeds threshold",
            )
        )
        checks.append(
            self._check(
                "missing_page_output",
                Severity.ERROR,
                missing_pages,
                False,
                not missing_pages,
                "Missing page output after parsing",
            )
        )
        density = (total_chars / page_count) if page_count else 0.0
        suspicious = page_count > 0 and density < 1.0 and total_chars < self._limits.min_doc_text_chars
        checks.append(
            self._check(
                "suspicious_text_density",
                Severity.WARNING,
                round(density, 4),
                1.0,
                not suspicious,
                "Suspicious text density across pages",
            )
        )
        asset_failures = sum(1 for a in document.visual_assets if not a.content_location)
        checks.append(
            self._check(
                "visual_asset_extraction",
                Severity.WARNING,
                asset_failures,
                0,
                asset_failures == 0,
                "One or more visual assets missing content location",
            )
        )

        outcome = self._outcome(checks)
        summary = (
            f"outcome={outcome.value}; errors={sum(1 for c in checks if not c.passed and c.severity in {Severity.ERROR, Severity.CRITICAL})}; "
            f"warnings={sum(1 for c in checks if not c.passed and c.severity == Severity.WARNING)}"
        )
        return QualityReport(outcome=outcome, checks=checks, summary=summary)

    @staticmethod
    def _check(
        rule_id: str,
        severity: Severity,
        measured: object,
        threshold: object,
        passed: bool,
        message: str,
    ) -> QualityCheckResult:
        return QualityCheckResult(
            rule_id=rule_id,
            severity=severity,
            measured_value=measured,
            threshold=threshold,
            passed=passed,
            diagnostic_message=message if not passed else f"{rule_id} ok",
        )

    @staticmethod
    def _outcome(checks: list[QualityCheckResult]) -> QualityOutcome:
        has_error = any(
            not c.passed and c.severity in {Severity.ERROR, Severity.CRITICAL} for c in checks
        )
        if has_error:
            return QualityOutcome.REJECTED
        has_warning = any(not c.passed and c.severity == Severity.WARNING for c in checks)
        if has_warning:
            return QualityOutcome.ACCEPTED_WITH_WARNINGS
        return QualityOutcome.ACCEPTED

    @staticmethod
    def _avg_confidence(document: CanonicalDocument) -> float | None:
        values = [b.confidence for b in document.blocks if b.confidence is not None]
        if not values:
            return None
        return round(sum(values) / len(values), 4)

    @staticmethod
    def _avg_ocr_confidence(document: CanonicalDocument) -> float | None:
        values = [
            p.confidence
            for p in document.pages
            if p.ocr_applied and p.confidence is not None
        ]
        if not values:
            return None
        return round(sum(values) / len(values), 4)
