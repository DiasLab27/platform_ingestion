"""load_context — pull a bounded working window from the canonical document."""

from __future__ import annotations

import time

from agentic_layer.graph.deps import GraphDeps
from agentic_layer.graph.nodes.common import deterministic_metrics
from agentic_layer.graph.state import DocumentState
from agentic_layer.observability.tracing import span

EXCERPT_CHARS = 6000
CONTEXT_PAGES = 6


async def load_context(state: DocumentState, deps: GraphDeps) -> dict:
    """Fetch the excerpt and ingestion metrics that later nodes reason over."""
    ctx = deps.tool_context(state)
    with span(
        "load_context",
        document_id=state.get("document_id", ""),
        run_id=state.get("run_id", ""),
        tenant_id=state.get("tenant_id", ""),
    ) as active:
        view = await deps.toolbox.document_store.aload(state["canonical_uri"])
        page_numbers = [page.page_number for page in view.pages[:CONTEXT_PAGES]]
        pages = await deps.toolbox.get_document_pages.call(
            ctx, page_numbers=page_numbers, max_chars=EXCERPT_CHARS
        )
        excerpt = "\n\n".join(page.text for page in pages.pages if page.text.strip())
        if not excerpt:
            excerpt = view.head_text(EXCERPT_CHARS)

        metrics = deterministic_metrics(view, float(state.get("deterministic_quality_score", 0.0)))
        active.set_attribute("page_count", metrics["page_count"])
        active.set_attribute("excerpt_chars", len(excerpt))

        source_metadata = dict(state.get("source_metadata") or {})
        source_metadata.setdefault("title", view.metadata.get("title"))
        source_metadata.setdefault("author", view.metadata.get("author"))
        source_metadata.setdefault("language", view.metadata.get("language"))
        source_metadata.setdefault("page_count", view.metadata.get("page_count"))

        return {
            "excerpt": excerpt[:EXCERPT_CHARS],
            "sections": view.sections()[:50],
            "deterministic_metrics": metrics,
            "source_metadata": source_metadata,
            "status": "CONTEXT_LOADED",
            "started_at": state.get("started_at") or time.time(),
        }


__all__ = ["load_context"]
