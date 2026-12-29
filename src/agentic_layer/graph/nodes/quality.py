"""quality — deterministic ingestion metrics fused with a semantic judgement.

If parsing/OCR is fundamentally broken the node returns REPROCESS instead of
burning further model calls; Dagster owns the rerun.
"""

from __future__ import annotations

from agentic_layer.graph.deps import GraphDeps
from agentic_layer.graph.nodes.common import call_model, record_error
from agentic_layer.graph.state import DocumentState
from agentic_layer.llm.client import LLMOutputError, LLMRequest
from agentic_layer.llm.prompts import PromptName
from agentic_layer.observability.tracing import span
from agentic_layer.schemas.llm_outputs import QualityAssessment
from agentic_layer.schemas.results import QualityRecommendation, QualityResult

HARD_FAILURE_CHARS_PER_PAGE = 25.0


def _hard_failure(metrics: dict) -> str | None:
    """Cheap pre-check: obviously broken extraction never reaches the model."""
    if metrics.get("page_count", 0) == 0:
        return "no_pages_extracted"
    if metrics.get("failed_page_count", 0) >= max(1, metrics.get("page_count", 1) // 2):
        return "half_or_more_pages_failed"
    if float(metrics.get("chars_per_page", 0.0)) < HARD_FAILURE_CHARS_PER_PAGE:
        return "text_density_below_floor"
    return None


async def quality(state: DocumentState, deps: GraphDeps) -> dict:
    metrics = state.get("deterministic_metrics") or {}
    deterministic_score = float(metrics.get("deterministic_quality_score", 0.0))

    with span(
        "quality",
        run_id=state.get("run_id", ""),
        document_id=state.get("document_id", ""),
        page_count=int(metrics.get("page_count", 0)),
    ) as active:
        failure = _hard_failure(metrics)
        if failure is not None:
            result = QualityResult(
                score=round(min(0.3, deterministic_score), 4),
                extraction_complete=False,
                ocr_problem=True,
                missing_content_suspected=True,
                tables_suspicious=False,
                issues=[failure],
                recommendation=QualityRecommendation.REPROCESS,
                deterministic_score=deterministic_score,
                semantic_score=0.0,
            )
            active.set_attribute("recommendation", result.recommendation.value)
            return {
                "quality": result.model_dump(mode="json"),
                "requires_reprocessing": True,
                "status": "QUALITY_REPROCESS",
            }

        request = LLMRequest(
            prompt_name=PromptName.QUALITY.value,
            schema=QualityAssessment,
            context={"metrics": metrics, "excerpt": state.get("excerpt", "")},
        )
        try:
            with span("llm.call", prompt=PromptName.QUALITY.value):
                assessment, usage = await call_model(deps, state, request)
        except LLMOutputError as exc:
            result = QualityResult(
                score=deterministic_score,
                issues=["semantic_assessment_unavailable"],
                recommendation=QualityRecommendation.HUMAN_REVIEW,
                deterministic_score=deterministic_score,
            )
            return {
                "quality": result.model_dump(mode="json"),
                "node_errors": record_error(state, f"quality: {exc}"),
                "status": "QUALITY_DEGRADED",
            }

        score = round(0.5 * deterministic_score + 0.5 * assessment.semantic_score, 4)
        recommendation = QualityRecommendation(assessment.recommendation)
        if recommendation is QualityRecommendation.PASS and score < (
            deps.settings.thresholds.quality_score_threshold
        ):
            recommendation = QualityRecommendation.HUMAN_REVIEW
        if score < deps.settings.thresholds.quality_reprocess_score and assessment.ocr_problem:
            recommendation = QualityRecommendation.REPROCESS

        result = QualityResult(
            score=score,
            extraction_complete=assessment.extraction_complete,
            ocr_problem=assessment.ocr_problem,
            missing_content_suspected=assessment.missing_content_suspected,
            tables_suspicious=assessment.tables_suspicious,
            issues=assessment.issues,
            recommendation=recommendation,
            deterministic_score=deterministic_score,
            semantic_score=assessment.semantic_score,
        )
        active.set_attribute("score", result.score)
        active.set_attribute("recommendation", result.recommendation.value)
        return {
            "quality": result.model_dump(mode="json"),
            "requires_reprocessing": recommendation is QualityRecommendation.REPROCESS,
            "token_usage": usage,
            "status": "QUALITY_ASSESSED",
        }


__all__ = ["quality"]
