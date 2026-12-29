"""Shared node helpers: schema-level repair, usage accounting, metrics."""

from __future__ import annotations

import logging
from typing import Any, TypeVar

from pydantic import BaseModel

from agentic_layer.graph.deps import GraphDeps
from agentic_layer.graph.state import DocumentState
from agentic_layer.llm.client import LLMOutputError, LLMRequest
from agentic_layer.schemas.results import TokenUsage
from agentic_layer.tools.document_store import CanonicalView

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

SCHEMA_REPAIR_ATTEMPTS = 2
"""Schema-level retries inside a node. Distinct from the graph's semantic loops."""


async def call_model[T: BaseModel](
    deps: GraphDeps,
    state: DocumentState,
    request: LLMRequest[T],
) -> tuple[T, dict[str, Any]]:
    """Invoke the model, re-prompting once if the output fails validation.

    Raises `LLMOutputError` when the model cannot produce a schema-valid answer;
    the calling node decides how to degrade.
    """
    last_error: LLMOutputError | None = None
    usage = TokenUsage()
    for attempt in range(1, SCHEMA_REPAIR_ATTEMPTS + 1):
        try:
            response = await deps.llm.structured(request)
        except LLMOutputError as exc:
            last_error = exc
            logger.warning(
                "llm.invalid_output prompt=%s attempt=%s error=%s",
                request.prompt_name,
                attempt,
                exc,
            )
            request = LLMRequest(
                prompt_name=request.prompt_name,
                schema=request.schema,
                context=request.context,
                temperature=request.temperature,
                repair_hint=str(exc),
            )
            continue
        usage = usage.merged(response.usage)
        return response.output, merge_usage(state, usage)
    raise last_error or LLMOutputError(f"{request.prompt_name}: no output")


def merge_usage(state: DocumentState, usage: TokenUsage) -> dict[str, Any]:
    """Fold a call's usage into the run total carried in state."""
    current = TokenUsage.model_validate(state.get("token_usage") or {})
    return current.merged(usage).model_dump()


def deterministic_metrics(view: CanonicalView, deterministic_quality_score: float) -> dict[str, Any]:
    """Ingestion facts the quality node reasons over. No LLM involvement."""
    page_count = view.page_count or 1
    total_chars = view.total_characters
    return {
        "page_count": view.page_count,
        "total_characters": total_chars,
        "chars_per_page": round(total_chars / page_count, 2),
        "block_count": len(view.blocks),
        "table_block_count": len(view.table_blocks),
        "visual_asset_count": len(view.visual_assets),
        "ocr_page_count": len(view.ocr_page_numbers),
        "ocr_page_ratio": round(len(view.ocr_page_numbers) / page_count, 4),
        "empty_page_count": len(view.empty_page_numbers),
        "empty_page_ratio": round(len(view.empty_page_numbers) / page_count, 4),
        "failed_page_count": len(view.failed_page_numbers),
        "primary_parser": view.primary_parser,
        "deterministic_quality_score": deterministic_quality_score,
    }


def record_error(state: DocumentState, message: str) -> list[str]:
    errors = list(state.get("node_errors") or [])
    errors.append(message)
    return errors[:50]


__all__ = [
    "SCHEMA_REPAIR_ATTEMPTS",
    "call_model",
    "deterministic_metrics",
    "merge_usage",
    "record_error",
]
