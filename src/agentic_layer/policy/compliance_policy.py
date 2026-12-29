"""Compliance disposition.

The model contributes findings; this function alone decides whether a document is
allowed, redacted, reviewed or quarantined.
"""

from __future__ import annotations

from agentic_layer.schemas.results import (
    ComplianceDisposition,
    ComplianceFinding,
    ComplianceResult,
    Severity,
)
from agentic_layer.versions import POLICY_VERSION

_SEVERITY_WEIGHT: dict[Severity, float] = {
    Severity.LOW: 0.1,
    Severity.MEDIUM: 0.3,
    Severity.HIGH: 0.6,
    Severity.CRITICAL: 1.0,
}


def compliance_risk_score(findings: list[ComplianceFinding]) -> float:
    """Confidence-weighted max severity, nudged upwards by finding volume."""
    if not findings:
        return 0.0
    weighted = [
        _SEVERITY_WEIGHT[finding.severity] * max(0.2, finding.confidence) for finding in findings
    ]
    peak = max(weighted)
    volume_bonus = min(0.15, 0.02 * (len(findings) - 1))
    return round(min(1.0, peak + volume_bonus), 4)


def decide_compliance(
    findings: list[ComplianceFinding],
    *,
    risk_threshold: float = 0.5,
) -> ComplianceResult:
    """Fold findings into a typed, policy-stamped compliance result."""
    risk = compliance_risk_score(findings)
    has_secrets = any(finding.detector == "secret" for finding in findings)
    has_pii = any(finding.detector in {"regex", "ner", "llm"} for finding in findings)
    critical = any(finding.severity == Severity.CRITICAL for finding in findings)

    if has_secrets or critical:
        disposition = ComplianceDisposition.QUARANTINE
    elif risk >= risk_threshold:
        disposition = ComplianceDisposition.REVIEW
    elif any(finding.recommended_action == "redact" for finding in findings):
        disposition = ComplianceDisposition.REDACT
    else:
        disposition = ComplianceDisposition.ALLOW

    return ComplianceResult(
        contains_pii=has_pii,
        contains_secrets=has_secrets,
        findings=findings[:200],
        risk_score=risk,
        disposition=disposition,
        policy_version=POLICY_VERSION,
    )


__all__ = ["compliance_risk_score", "decide_compliance"]
