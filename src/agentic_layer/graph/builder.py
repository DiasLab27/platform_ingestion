"""Graph construction.

    START -> load_context -> classification -> metadata -> metadata_validation
          -> quality -> compliance -> enrichment -> finalize -> END

with three bounded conditional paths layered on top:

    classification        -> classification        (low confidence, once)
    metadata_validation   -> metadata_repair       (invalid, capped attempts)
    quality               -> finalize              (REPROCESS: skip the rest)
    compliance            -> finalize              (QUARANTINE: skip enrichment)
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from langgraph.graph import END, START, StateGraph

from agentic_layer.graph import nodes, routing
from agentic_layer.graph.deps import GraphDeps
from agentic_layer.graph.state import DocumentState

NodeFn = Callable[[DocumentState, GraphDeps], Awaitable[dict]]


def _bind(node: NodeFn, deps: GraphDeps) -> Callable[[DocumentState], Awaitable[dict]]:
    """Bind dependencies without hiding the coroutine nature of the node."""

    async def run(state: DocumentState) -> dict:
        return await node(state, deps)

    run.__name__ = node.__name__
    return run


def build_graph(deps: GraphDeps, *, checkpointer: Any | None = None) -> Any:
    """Compile the agentic reasoning graph."""
    graph: StateGraph = StateGraph(DocumentState)

    graph.add_node("load_context", _bind(nodes.load_context, deps))
    graph.add_node("classification", _bind(nodes.classification, deps))
    graph.add_node("metadata", _bind(nodes.metadata, deps))
    graph.add_node("metadata_validation", _bind(nodes.metadata_validation, deps))
    graph.add_node("metadata_repair", _bind(nodes.metadata_repair, deps))
    graph.add_node("quality", _bind(nodes.quality, deps))
    graph.add_node("compliance", _bind(nodes.compliance, deps))
    graph.add_node("enrichment", _bind(nodes.enrichment, deps))
    graph.add_node("finalize", _bind(nodes.finalize, deps))

    graph.add_edge(START, "load_context")
    graph.add_edge("load_context", "classification")

    graph.add_conditional_edges(
        "classification",
        lambda state: routing.route_after_classification(state, deps.settings),
        {
            routing.RETRY_CLASSIFICATION: "classification",
            routing.CONTINUE_TO_METADATA: "metadata",
        },
    )

    graph.add_edge("metadata", "metadata_validation")
    graph.add_conditional_edges(
        "metadata_validation",
        lambda state: routing.route_after_metadata_validation(state, deps.settings),
        {
            routing.REPAIR_METADATA: "metadata_repair",
            routing.CONTINUE_TO_QUALITY: "quality",
        },
    )
    graph.add_edge("metadata_repair", "metadata_validation")

    graph.add_conditional_edges(
        "quality",
        routing.route_after_quality,
        {
            routing.CONTINUE_TO_COMPLIANCE: "compliance",
            routing.GO_TO_FINALIZE: "finalize",
        },
    )
    graph.add_conditional_edges(
        "compliance",
        routing.route_after_compliance,
        {
            routing.CONTINUE_TO_ENRICHMENT: "enrichment",
            routing.GO_TO_FINALIZE: "finalize",
        },
    )
    graph.add_edge("enrichment", "finalize")
    graph.add_edge("finalize", END)

    return graph.compile(checkpointer=checkpointer)


__all__ = ["build_graph"]
