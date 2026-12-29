"""Deterministic review and compliance policy."""

from __future__ import annotations

from agentic_layer.config import Thresholds
from agentic_layer.policy.compliance_policy import compliance_risk_score, decide_compliance
from agentic_layer.policy.review_policy import ReviewPolicy
from agentic_layer.schemas.results import (
    ClassificationResult,
    ComplianceDisposition,
    ComplianceFinding,
    ComplianceResult,
    Disposition,
    MetadataResult,
    QualityRecommendation,
    QualityResult,
    Severity,
)


def _clean_inputs() -> dict:
    return {
        "classification": ClassificationResult(
            document_type="invoice", category="finance", confidence=0.95
        ),
        "metadata": MetadataResult(title="Invoice 1", business_domain="finance", confidence=0.9),
        "quality": QualityResult(score=0.95, recommendation=QualityRecommendation.PASS),
        "compliance": ComplianceResult(),
    }


def test_clean_document_is_auto_approved() -> None:
    verdict = ReviewPolicy(Thresholds()).evaluate(**_clean_inputs())
    assert verdict.disposition is Disposition.AUTO_APPROVE
    assert verdict.requires_review is False
    assert verdict.reasons == []


def test_low_classification_confidence_triggers_review() -> None:
    inputs = _clean_inputs()
    inputs["classification"] = ClassificationResult(
        document_type="invoice", category="finance", confidence=0.4
    )
    verdict = ReviewPolicy(Thresholds()).evaluate(**inputs)
    assert verdict.requires_review is True
    assert any("classification_confidence" in reason for reason in verdict.reasons)


def test_secret_forces_quarantine() -> None:
    inputs = _clean_inputs()
    inputs["compliance"] = decide_compliance(
        [
            ComplianceFinding(
                type="aws_access_key",
                severity=Severity.CRITICAL,
                detector="secret",
                confidence=0.95,
            )
        ]
    )
    verdict = ReviewPolicy(Thresholds()).evaluate(**inputs)
    assert verdict.disposition is Disposition.QUARANTINE
    assert "secret_detected" in verdict.reasons


def test_ocr_failure_requests_reprocessing() -> None:
    inputs = _clean_inputs()
    inputs["quality"] = QualityResult(
        score=0.2, ocr_problem=True, recommendation=QualityRecommendation.REPROCESS
    )
    verdict = ReviewPolicy(Thresholds()).evaluate(**inputs)
    assert verdict.requires_reprocessing is True
    assert verdict.disposition is Disposition.REPROCESS


def test_missing_critical_metadata_triggers_review() -> None:
    inputs = _clean_inputs()
    inputs["metadata"] = MetadataResult(title=None, business_domain=None, confidence=0.9)
    verdict = ReviewPolicy(Thresholds()).evaluate(**inputs)
    assert any("critical_metadata_unresolved" in reason for reason in verdict.reasons)


def test_thresholds_are_configurable() -> None:
    inputs = _clean_inputs()
    inputs["classification"] = ClassificationResult(
        document_type="invoice", category="finance", confidence=0.6
    )
    strict = ReviewPolicy(Thresholds(classification_confidence_threshold=0.9))
    lenient = ReviewPolicy(Thresholds(classification_confidence_threshold=0.5))
    assert strict.evaluate(**inputs).requires_review is True
    assert lenient.evaluate(**inputs).disposition is Disposition.AUTO_APPROVE


def test_compliance_risk_scales_with_severity() -> None:
    low = compliance_risk_score(
        [ComplianceFinding(type="ip_address", severity=Severity.LOW, confidence=0.9)]
    )
    high = compliance_risk_score(
        [ComplianceFinding(type="ssn", severity=Severity.CRITICAL, confidence=0.9)]
    )
    assert 0.0 < low < high <= 1.0


def test_redact_disposition_for_medium_findings() -> None:
    result = decide_compliance(
        [
            ComplianceFinding(
                type="email",
                severity=Severity.MEDIUM,
                confidence=0.9,
                recommended_action="redact",
            )
        ],
        risk_threshold=0.9,
    )
    assert result.disposition is ComplianceDisposition.REDACT
    assert result.contains_pii is True
