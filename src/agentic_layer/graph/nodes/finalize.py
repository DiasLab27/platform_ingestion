"""finalize — assemble the typed `AgenticResult` and apply review policy.

This is where LangGraph stops. Business approval starts afterwards, in Inngest.
"""

from __future__ import annotations

import time

from agentic_layer.events.keys import content_hash
from agentic_layer.graph.deps import GraphDeps
from agentic_layer.graph.state import DocumentState
from agentic_layer.observability.tracing import span
from agentic_layer.schemas.results import (
    AgenticResult,
    ClassificationResult,
    ComplianceResult,
    Disposition,
    EnrichmentResult,
    MetadataResult,
    QualityRecommendation,
    QualityResult,
    TokenUsage,
    ValidationReport,
)
from agentic_layer.versions import AGENT_VERSION, GRAPH_VERSION, PROMPT_VERSION


def _classification(state: DocumentState) -> ClassificationResult:
    payload = state.get("classification")
    if payload:
        return ClassificationResult.model_validate(payload)
    return ClassificationResult(
        document_type="unknown", category="uncategorized", confidence=0.0, in_taxonomy=False
    )


def _quality(state: DocumentState) -> QualityResult:
    payload = state.get("quality")
    if payload:
        return QualityResult.model_validate(payload)
    return QualityResult(score=0.0, recommendation=QualityRecommendation.HUMAN_REVIEW)


async def finalize(state: DocumentState, deps: GraphDeps) -> dict:
    classification = _classification(state)
    metadata = MetadataResult.model_validate(state.get("metadata") or {})
    quality = _quality(state)
    compliance = ComplianceResult.model_validate(state.get("compliance") or {})
    enrichment = EnrichmentResult.model_validate(state.get("enrichment") or {})
    validation_payload = state.get("metadata_validation")
    validation = (
        ValidationReport.model_validate(validation_payload) if validation_payload else None
    )

    verdict = deps.policy.evaluate(
        classification=classification,
        metadata=metadata,
        quality=quality,
        compliance=compliance,
        metadata_validation=validation,
    )
    reasons = list(verdict.reasons)
    for error in state.get("node_errors") or []:
        reasons.append(f"node_error:{error.split(':')[0]}")

    disposition = verdict.disposition
    if state.get("requires_reprocessing") and disposition is not Disposition.QUARANTINE:
        disposition = Disposition.REPROCESS

    started = float(state.get("started_at") or time.time())
    result = AgenticResult(
        document_id=state.get("document_id", ""),
        run_id=state.get("run_id", ""),
        tenant_id=state.get("tenant_id", "default"),
        classification=classification,
        metadata=metadata,
        quality=quality,
        compliance=compliance,
        enrichment=enrichment,
        risk_score=verdict.risk_score,
        recommended_disposition=disposition,
        review_reasons=reasons,
        requires_reprocessing=verdict.requires_reprocessing
        or bool(state.get("requires_reprocessing")),
        token_usage=TokenUsage.model_validate(state.get("token_usage") or {}),
        latency_ms=int((time.time() - started) * 1000),
        graph_version=GRAPH_VERSION,
        agent_version=AGENT_VERSION,
        prompt_version=PROMPT_VERSION,
        model_name=getattr(deps.llm, "model", "unknown"),
        input_hash=content_hash(
            f"{state.get('document_id','')}|{state.get('checksum_sha256','')}|{GRAPH_VERSION}"
        ),
    )

    with span(
        "finalize",
        run_id=result.run_id,
        document_id=result.document_id,
        risk_score=result.risk_score,
        disposition=result.recommended_disposition.value,
        graph_version=GRAPH_VERSION,
        tokens=result.token_usage.total_tokens,
        llm_calls=result.token_usage.llm_calls,
    ):
        return {
            "agentic_result": result.model_dump(mode="json"),
            "risk_score": result.risk_score,
            "recommended_disposition": result.recommended_disposition.value,
            "review_reasons": result.review_reasons,
            "requires_human_review": verdict.requires_review,
            "requires_reprocessing": result.requires_reprocessing,
            "status": "COMPLETED",
        }


__all__ = ["finalize"]
