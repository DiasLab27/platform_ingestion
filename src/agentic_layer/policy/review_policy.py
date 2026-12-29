"""Business review policy.

Pure, deterministic and version-stamped. The finalize node uses it to populate
`AgenticResult`; the Inngest workflow re-runs it as the authoritative gate. Same
inputs always yield the same verdict, which is what makes replays safe.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from agentic_layer.config import Thresholds
from agentic_layer.schemas.results import (
    ClassificationResult,
    ComplianceDisposition,
    ComplianceResult,
    Disposition,
    MetadataResult,
    QualityRecommendation,
    QualityResult,
    ValidationReport,
)
from agentic_layer.versions import POLICY_VERSION

CRITICAL_METADATA_FIELDS = ("title", "business_domain")


@dataclass(slots=True)
class ReviewVerdict:
    requires_review: bool
    requires_reprocessing: bool
    disposition: Disposition
    risk_score: float
    reasons: list[str] = field(default_factory=list)
    policy_version: str = POLICY_VERSION


class ReviewPolicy:
    """Threshold-driven rules. Raw LLM confidence is evidence, never proof."""

    def __init__(self, thresholds: Thresholds | None = None) -> None:
        self.thresholds = thresholds or Thresholds()

    def risk_score(
        self,
        *,
        classification: ClassificationResult,
        metadata: MetadataResult,
        quality: QualityResult,
        compliance: ComplianceResult,
    ) -> float:
        """Blend uncertainty and compliance exposure into one 0..1 score."""
        classification_risk = 1.0 - classification.confidence
        metadata_risk = 1.0 - metadata.confidence
        quality_risk = 1.0 - quality.score
        compliance_risk = compliance.risk_score
        score = (
            0.20 * classification_risk
            + 0.15 * metadata_risk
            + 0.25 * quality_risk
            + 0.40 * compliance_risk
        )
        return round(min(1.0, max(0.0, score)), 4)

    def evaluate(
        self,
        *,
        classification: ClassificationResult,
        metadata: MetadataResult,
        quality: QualityResult,
        compliance: ComplianceResult,
        metadata_validation: ValidationReport | None = None,
    ) -> ReviewVerdict:
        thresholds = self.thresholds
        reasons: list[str] = []
        requires_reprocessing = False

        if quality.recommendation is QualityRecommendation.REPROCESS:
            requires_reprocessing = True
            reasons.append("quality.recommendation=REPROCESS")
        if quality.ocr_problem and quality.score < thresholds.quality_reprocess_score:
            requires_reprocessing = True
            reasons.append("ocr_failure")

        if classification.confidence < thresholds.classification_confidence_threshold:
            reasons.append(
                f"classification_confidence<{thresholds.classification_confidence_threshold}"
            )
        if not classification.in_taxonomy:
            reasons.append("classification_outside_taxonomy")
        if metadata.confidence < thresholds.metadata_confidence_threshold:
            reasons.append(f"metadata_confidence<{thresholds.metadata_confidence_threshold}")
        if quality.score < thresholds.quality_score_threshold:
            reasons.append(f"quality_score<{thresholds.quality_score_threshold}")
        if quality.recommendation is QualityRecommendation.HUMAN_REVIEW:
            reasons.append("quality.recommendation=HUMAN_REVIEW")
        if compliance.contains_secrets:
            reasons.append("secret_detected")
        if compliance.risk_score >= thresholds.compliance_risk_threshold:
            reasons.append(f"compliance_risk>={thresholds.compliance_risk_threshold}")
        if compliance.disposition in {
            ComplianceDisposition.REVIEW,
            ComplianceDisposition.QUARANTINE,
        }:
            reasons.append(f"compliance_disposition={compliance.disposition.value}")

        unresolved = self._unresolved_critical_fields(metadata, metadata_validation)
        if unresolved:
            reasons.append(f"critical_metadata_unresolved:{','.join(unresolved)}")

        risk = self.risk_score(
            classification=classification,
            metadata=metadata,
            quality=quality,
            compliance=compliance,
        )
        if risk > thresholds.auto_approve_risk_threshold:
            reasons.append(f"risk_score>{thresholds.auto_approve_risk_threshold}")

        if compliance.contains_secrets or compliance.disposition is (
            ComplianceDisposition.QUARANTINE
        ):
            disposition = Disposition.QUARANTINE
        elif requires_reprocessing:
            disposition = Disposition.REPROCESS
        elif reasons:
            disposition = Disposition.HUMAN_REVIEW
        else:
            disposition = Disposition.AUTO_APPROVE

        return ReviewVerdict(
            requires_review=disposition
            in {Disposition.HUMAN_REVIEW, Disposition.QUARANTINE},
            requires_reprocessing=requires_reprocessing,
            disposition=disposition,
            risk_score=risk,
            reasons=_dedupe(reasons),
        )

    @staticmethod
    def _unresolved_critical_fields(
        metadata: MetadataResult,
        validation: ValidationReport | None,
    ) -> list[str]:
        unresolved = [
            name for name in CRITICAL_METADATA_FIELDS if not getattr(metadata, name, None)
        ]
        if validation is not None:
            unresolved.extend(
                field for field in validation.unresolved_critical_fields if field not in unresolved
            )
        return unresolved


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            ordered.append(value)
    return ordered


__all__ = ["CRITICAL_METADATA_FIELDS", "ReviewPolicy", "ReviewVerdict"]
