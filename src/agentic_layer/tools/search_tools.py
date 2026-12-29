"""Retrieval tools.

Services search approved documents through `agentic_layer.search.PgVectorIndex`.
`InMemorySemanticIndex` is a bag-of-words index over a small sample knowledge base,
for unit tests and the offline evaluation, which run without a database.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from agentic_layer.tools.base import Tool, ToolContext
from agentic_layer.tools.knowledge import KNOWLEDGE_BASE

_TOKEN = re.compile(r"[a-z0-9]{3,}")


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


class SearchHit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: str
    title: str
    score: float = Field(ge=0.0, le=1.0)
    snippet: str = ""
    document_type: str | None = None
    page_number: int | None = None


class SemanticIndex(Protocol):
    """Minimal retrieval contract. Results must never leave the given tenant."""

    async def search(
        self, query: str, limit: int, *, tenant_id: str, exclude_document_id: str | None = None
    ) -> list[SearchHit]: ...


class InMemorySemanticIndex:
    """Cosine similarity over term-frequency vectors of samples shared by all tenants."""

    def __init__(self, documents: list[dict] | None = None) -> None:
        self._documents = documents if documents is not None else KNOWLEDGE_BASE
        self._vectors = [
            (doc, Counter(_tokens(f"{doc['title']} {doc['text']}"))) for doc in self._documents
        ]

    async def search(
        self, query: str, limit: int, *, tenant_id: str, exclude_document_id: str | None = None
    ) -> list[SearchHit]:
        query_vector = Counter(_tokens(query))
        if not query_vector:
            return []
        hits: list[SearchHit] = []
        for doc, vector in self._vectors:
            shared = set(query_vector) & set(vector)
            if not shared or doc["document_id"] == exclude_document_id:
                continue
            dot = sum(query_vector[term] * vector[term] for term in shared)
            norm = math.sqrt(sum(v * v for v in query_vector.values())) * math.sqrt(
                sum(v * v for v in vector.values())
            )
            score = round(dot / norm, 4) if norm else 0.0
            hits.append(
                SearchHit(
                    document_id=doc["document_id"],
                    title=doc["title"],
                    score=min(1.0, score),
                    snippet=doc["text"][:200],
                    document_type=doc.get("document_type"),
                )
            )
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:limit]


class SemanticSearchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=5, ge=1, le=25)


class SemanticSearchOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    hits: list[SearchHit] = Field(default_factory=list)


class SemanticSearchTool(Tool[SemanticSearchInput, SemanticSearchOutput]):
    name = "semantic_search"
    description = "Search the enterprise knowledge base for related content."
    required_permission = "search:read"
    input_model = SemanticSearchInput
    output_model = SemanticSearchOutput

    def __init__(self, index: SemanticIndex | None = None, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self._index = index or InMemorySemanticIndex()

    async def _run(self, ctx: ToolContext, payload: SemanticSearchInput) -> SemanticSearchOutput:
        hits = await self._index.search(payload.query, payload.limit, tenant_id=ctx.tenant_id)
        return SemanticSearchOutput(hits=hits)


class RelatedDocumentsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=2000)
    document_type: str | None = None
    limit: int = Field(default=5, ge=1, le=25)


class RelatedDocumentsOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    related: list[SearchHit] = Field(default_factory=list)


class GetRelatedDocumentsTool(Tool[RelatedDocumentsInput, RelatedDocumentsOutput]):
    name = "get_related_documents"
    description = "Find previously processed documents related to this one."
    required_permission = "search:read"
    input_model = RelatedDocumentsInput
    output_model = RelatedDocumentsOutput

    def __init__(self, index: SemanticIndex | None = None, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self._index = index or InMemorySemanticIndex()

    async def _run(
        self, ctx: ToolContext, payload: RelatedDocumentsInput
    ) -> RelatedDocumentsOutput:
        hits = await self._index.search(
            payload.query,
            payload.limit * 2,
            tenant_id=ctx.tenant_id,
            exclude_document_id=ctx.document_id,
        )
        if payload.document_type:
            hits = [hit for hit in hits if hit.document_type == payload.document_type] or hits
        return RelatedDocumentsOutput(related=hits[: payload.limit])


__all__ = [
    "GetRelatedDocumentsTool",
    "InMemorySemanticIndex",
    "SearchHit",
    "SemanticIndex",
    "SemanticSearchTool",
]
