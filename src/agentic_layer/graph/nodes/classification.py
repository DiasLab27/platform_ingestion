"""classification — approved-taxonomy classification with one bounded retry.

On a low-confidence first pass the graph loops back here once, this time with the
full taxonomy lookup in context. A second low-confidence answer is not retried
again; it becomes a review reason.
"""

from __future__ import annotations

from agentic_layer.graph.deps import GraphDeps
from agentic_layer.graph.nodes.common import call_model, record_error
from agentic_layer.graph.state import DocumentState
from agentic_layer.llm.client import LLMOutputError, LLMRequest
from agentic_layer.llm.prompts import PromptName
from agentic_layer.observability.tracing import span
from agentic_layer.schemas.llm_outputs import ClassificationDraft
from agentic_layer.schemas.results import ClassificationResult
from agentic_layer.tools.knowledge import APPROVED_DOCUMENT_TYPES, TAXONOMY


def _taxonomy_summary() -> list[dict[str, str]]:
    return [
        {"document_type": entry["document_type"], "category": entry["category"]}
        for entry in TAXONOMY
    ]


def _taxonomy_path_for(document_type: str) -> list[str]:
    for entry in TAXONOMY:
        if entry["document_type"] == document_type:
            return list(entry["path"])
    return ["uncategorized"]


async def classification(state: DocumentState, deps: GraphDeps) -> dict:
    ctx = deps.tool_context(state)
    attempt = int(state.get("classification_retry_count", 0)) + 1
    excerpt = state.get("excerpt", "")

    with span(
        "classification",
        run_id=state.get("run_id", ""),
        document_id=state.get("document_id", ""),
        attempt=attempt,
        agent_version=deps.settings.environment,
    ) as active:
        with span("taxonomy.search"):
            hits = await deps.toolbox.search_taxonomy.call(ctx, query=excerpt, limit=5)
        hit_dicts = [match.model_dump() for match in hits.matches]

        request = LLMRequest(
            prompt_name=PromptName.CLASSIFICATION.value,
            schema=ClassificationDraft,
            context={
                "excerpt": excerpt,
                "taxonomy": _taxonomy_summary(),
                "taxonomy_hits": hit_dicts,
            },
        )
        try:
            with span("llm.call", prompt=PromptName.CLASSIFICATION.value):
                draft, usage = await call_model(deps, state, request)
        except LLMOutputError as exc:
            return {
                "classification": ClassificationResult(
                    document_type="unknown",
                    category="uncategorized",
                    taxonomy_path=["uncategorized"],
                    confidence=0.0,
                    in_taxonomy=False,
                    attempts=attempt,
                ).model_dump(mode="json"),
                "classification_retry_count": attempt,
                "taxonomy_hits": hit_dicts,
                "node_errors": record_error(state, f"classification: {exc}"),
                "status": "CLASSIFIED_DEGRADED",
            }

        in_taxonomy = draft.document_type in APPROVED_DOCUMENT_TYPES
        # An out-of-taxonomy label is never trusted at face value.
        confidence = draft.confidence if in_taxonomy else min(draft.confidence, 0.4)
        result = ClassificationResult(
            document_type=draft.document_type if in_taxonomy else "unknown",
            category=draft.category if in_taxonomy else "uncategorized",
            taxonomy_path=_taxonomy_path_for(draft.document_type if in_taxonomy else "unknown"),
            tags=draft.tags,
            confidence=round(confidence, 4),
            evidence=draft.evidence,
            in_taxonomy=in_taxonomy,
            attempts=attempt,
        )
        active.set_attribute("document_type", result.document_type)
        active.set_attribute("confidence", result.confidence)
        return {
            "classification": result.model_dump(mode="json"),
            "classification_retry_count": attempt,
            "taxonomy_hits": hit_dicts,
            "token_usage": usage,
            "status": "CLASSIFIED",
        }


__all__ = ["classification"]
