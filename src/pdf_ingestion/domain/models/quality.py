"""Quality report contracts (separate from Pydantic structural validation)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import Field

from pdf_ingestion.domain.enums.codes import QualityOutcome, Severity
from pdf_ingestion.domain.models.common import StrictModel, utc_now


class QualityCheckResult(StrictModel):
    rule_id: str
    severity: Severity
    measured_value: Any
    threshold: Any
    passed: bool
    diagnostic_message: str


class QualityReport(StrictModel):
    outcome: QualityOutcome
    checks: list[QualityCheckResult] = Field(default_factory=list)
    evaluated_at: datetime = Field(default_factory=utc_now)
    summary: str = ""

    @property
    def warning_count(self) -> int:
        return sum(1 for c in self.checks if not c.passed and c.severity == Severity.WARNING)

    @property
    def error_count(self) -> int:
        return sum(
            1
            for c in self.checks
            if not c.passed and c.severity in {Severity.ERROR, Severity.CRITICAL}
        )
