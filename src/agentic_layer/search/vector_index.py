"""Passages of approved documents in PostgreSQL, searched by cosine similarity."""

from __future__ import annotations

from sqlalchemy import delete, func, select, text

from agentic_layer.persistence.database import Database
from agentic_layer.persistence.models import ApprovedDocumentIntelligence, DocumentPassage
from agentic_layer.persistence.repositories import latest_approval
from agentic_layer.search.embeddings import Embedder
from agentic_layer.search.passages import Passage
from agentic_layer.tools.search_tools import SearchHit

_SNIPPET_CHARS = 300
_PASSAGES_PER_HIT = 10  # one document may hold many of the nearest passages


class PgVectorIndex:
    def __init__(self, database: Database, embedder: Embedder, *, min_score: float = 0.0) -> None:
        self._db = database
        self._embedder = embedder
        self._min_score = min_score

    async def replace(
        self, approval: ApprovedDocumentIntelligence, *, title: str, passages: list[Passage]
    ) -> int:
        """Swap a document's passages for those of this approval; return how many.

        Does nothing when a newer approval exists: that one is indexed by its own event.
        """
        # The model sees the title too, so a passage is found by what it belongs to.
        vectors = await self._embedder.embed([f"{title}\n\n{item.text}" for item in passages])
        tenant_id, document_id = approval.tenant_id, approval.document_id
        rows = [
            DocumentPassage(
                tenant_id=tenant_id,
                document_id=document_id,
                position=position,
                intelligence_id=approval.intelligence_id,
                page_number=passage.page_number,
                title=title,
                document_type=approval.document_type,
                content=passage.text,
                embedding_model=self._embedder.model,
                embedding=vector,
            )
            for position, (passage, vector) in enumerate(zip(passages, vectors, strict=True))
        ]
        async with self._db.session() as session:
            await session.execute(
                select(
                    func.pg_advisory_xact_lock(
                        func.hashtextextended(f"passages|{tenant_id}|{document_id}", 0)
                    )
                )
            )
            newest = await session.scalar(latest_approval(tenant_id, document_id))
            if newest is None or newest.intelligence_id != approval.intelligence_id:
                return 0
            await session.execute(
                delete(DocumentPassage).where(
                    DocumentPassage.tenant_id == tenant_id,
                    DocumentPassage.document_id == document_id,
                )
            )
            session.add_all(rows)
        return len(rows)

    async def search(
        self, query: str, limit: int, *, tenant_id: str, exclude_document_id: str | None = None
    ) -> list[SearchHit]:
        """The best passage of each matching document, only within one tenant."""
        [vector] = await self._embedder.embed([query])
        if not any(vector):
            return []  # nothing to compare, for example only punctuation
        distance = DocumentPassage.embedding.cosine_distance(vector).label("distance")
        statement = (
            select(
                DocumentPassage.document_id,
                DocumentPassage.title,
                DocumentPassage.document_type,
                DocumentPassage.page_number,
                func.left(DocumentPassage.content, _SNIPPET_CHARS).label("snippet"),
                distance,
            )
            .where(
                DocumentPassage.tenant_id == tenant_id,
                DocumentPassage.embedding_model == self._embedder.model,
            )
            .order_by(distance)
            .limit(limit * _PASSAGES_PER_HIT)
        )
        if exclude_document_id is not None:
            statement = statement.where(DocumentPassage.document_id != exclude_document_id)
        async with self._db.session() as session:
            # Filters apply after the index scan. Without this, a tenant could get too
            # few results because the nearest vectors belong to other tenants.
            await session.execute(text("SET LOCAL hnsw.iterative_scan = strict_order"))
            rows = (await session.execute(statement)).all()

        hits: dict[str, SearchHit] = {}
        for row in rows:
            score = round(min(1.0, max(0.0, 1.0 - row.distance)), 4)
            if score <= self._min_score or row.document_id in hits:
                continue
            hits[row.document_id] = SearchHit(
                document_id=row.document_id,
                title=row.title,
                score=score,
                snippet=row.snippet,
                document_type=row.document_type,
                page_number=row.page_number,
            )
        return list(hits.values())[:limit]


__all__ = ["PgVectorIndex"]
