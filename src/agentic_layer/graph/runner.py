"""Invoke the compiled graph for one canonicalized document."""

from __future__ import annotations

import logging
from typing import Any

from agentic_layer.events.schemas import DocumentCanonicalizedEvent
from agentic_layer.graph.builder import build_graph
from agentic_layer.graph.deps import GraphDeps
from agentic_layer.graph.state import DocumentState, initial_state
from agentic_layer.observability.tracing import span
from agentic_layer.schemas.results import AgenticResult
from agentic_layer.versions import GRAPH_VERSION

logger = logging.getLogger(__name__)


class AgenticGraphRunner:
    """Thin adapter between the workflow layer and LangGraph.

    Owns nothing except invocation: retries around *this* call belong to Inngest,
    while retries *inside* the graph belong to the nodes.
    """

    def __init__(self, deps: GraphDeps, *, checkpointer: Any | None = None) -> None:
        self._deps = deps
        self._graph = build_graph(deps, checkpointer=checkpointer)

    @property
    def graph(self) -> Any:
        return self._graph

    def build_state(self, event: DocumentCanonicalizedEvent) -> DocumentState:
        return initial_state(
            run_id=event.run_id,
            document_id=event.document_id,
            tenant_id=event.tenant_id,
            canonical_uri=event.canonical_uri,
            text_uri=event.text_uri,
            pipeline_version=event.pipeline_version,
            checksum_sha256=event.checksum_sha256,
            deterministic_quality_score=event.deterministic_quality_score,
            source_metadata=dict(event.metadata),
        )

    async def run(self, event: DocumentCanonicalizedEvent) -> AgenticResult:
        """Run the graph. `run_id` doubles as the LangGraph thread id."""
        state = self.build_state(event)
        config = {
            "configurable": {"thread_id": event.run_id},
            "recursion_limit": 40,
        }
        with span(
            "document.agentic_pipeline",
            run_id=event.run_id,
            document_id=event.document_id,
            tenant_id=event.tenant_id,
            graph_version=GRAPH_VERSION,
            page_count=event.page_count,
        ) as active:
            final_state = await self._graph.ainvoke(state, config=config)
            payload = final_state.get("agentic_result")
            if not payload:
                raise RuntimeError(f"Graph finished without a result (run_id={event.run_id})")
            result = AgenticResult.model_validate(payload)
            active.set_attribute("risk_score", result.risk_score)
            active.set_attribute("disposition", result.recommended_disposition.value)
            active.set_attribute("tokens", result.token_usage.total_tokens)
            active.set_attribute("cost_usd", result.token_usage.cost_usd)
            logger.info(
                "agentic.completed run_id=%s disposition=%s risk=%.3f",
                result.run_id,
                result.recommended_disposition.value,
                result.risk_score,
            )
            return result


__all__ = ["AgenticGraphRunner"]
