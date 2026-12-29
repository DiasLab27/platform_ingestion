"""enrichment — retrieval-backed context.

Enriched values land in their own metadata layer. Source and extracted metadata
are never mutated here.
"""

from __future__ import annotations

from agentic_layer.graph.deps import GraphDeps
from agentic_layer.graph.nodes.common import call_model, record_error
from agentic_layer.graph.state import DocumentState
from agentic_layer.llm.client import LLMOutputError, LLMRequest
from agentic_layer.llm.prompts import PromptName
from agentic_layer.observability.tracing import span
from agentic_layer.schemas.llm_outputs import EnrichmentDraft
from agentic_layer.schemas.results import EnrichmentResult, MetadataResult


async def enrichment(state: DocumentState, deps: GraphDeps) -> dict:
    ctx = deps.tool_context(state)
    classification = state.get("classification") or {}
    metadata = MetadataResult.model_validate(state.get("metadata") or {})
    query = " ".join(
        filter(
            None,
            [
                metadata.title or "",
                classification.get("document_type", ""),
                " ".join(classification.get("tags", [])[:5]),
                state.get("excerpt", "")[:500],
            ],
        )
    )[:2000]

    with span(
        "enrichment",
        run_id=state.get("run_id", ""),
        document_id=state.get("document_id", ""),
    ) as active:
        with span("vector.search"):
            search = await deps.toolbox.semantic_search.call(ctx, query=query, limit=5)
            related = await deps.toolbox.get_related_documents.call(
                ctx,
                query=query,
                document_type=classification.get("document_type"),
                limit=5,
            )

        resolved = list(state.get("resolved_entities") or [])
        for item in resolved:
            country = item.get("country")
            if country and not item.get("region"):
                geo = await deps.toolbox.lookup_geography.call(ctx, country_code=country)
                item["region"] = geo.region

        request = LLMRequest(
            prompt_name=PromptName.ENRICHMENT.value,
            schema=EnrichmentDraft,
            context={
                "classification": classification,
                "metadata": metadata.model_dump(mode="json"),
                "resolved_entities": resolved,
                "related": [hit.model_dump(mode="json") for hit in related.related],
                "excerpt": state.get("excerpt", ""),
                "products": metadata.products,
            },
        )
        try:
            with span("llm.call", prompt=PromptName.ENRICHMENT.value):
                draft, usage = await call_model(deps, state, request)
        except LLMOutputError as exc:
            return {
                "enrichment": EnrichmentResult().model_dump(mode="json"),
                "node_errors": record_error(state, f"enrichment: {exc}"),
                "status": "ENRICHMENT_DEGRADED",
            }

        linked_ids = [
            entity.resolved_id for entity in metadata.entities if entity.resolved_id
        ]
        result = EnrichmentResult(
            organizations=draft.organizations,
            products=draft.products,
            regions=draft.regions,
            topics=draft.topics,
            linked_entity_ids=sorted(set(linked_ids)),
            related_document_ids=[hit.document_id for hit in related.related],
            summary=draft.summary,
            enriched_metadata={
                "search_hit_count": len(search.hits),
                "top_related": [hit.document_id for hit in search.hits[:3]],
                "taxonomy_path": classification.get("taxonomy_path", []),
            },
        )
        active.set_attribute("linked_entity_count", len(result.linked_entity_ids))
        return {
            "enrichment": result.model_dump(mode="json"),
            "related_documents": [hit.model_dump(mode="json") for hit in related.related],
            "token_usage": usage,
            "status": "ENRICHED",
        }


__all__ = ["enrichment"]
