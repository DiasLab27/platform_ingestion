"""Approved documents become searchable, within their tenant and without secrets."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
from sqlalchemy import delete, func, select

from agentic_layer.api.auth import hash_key
from agentic_layer.api.server import create_app
from agentic_layer.config import ReviewApiKey, Settings
from agentic_layer.events.publisher import InMemoryEventPublisher
from agentic_layer.events.schemas import DocumentApprovedEvent, utc_now
from agentic_layer.graph.state import initial_state
from agentic_layer.persistence.models import (
    EMBEDDING_DIMENSIONS,
    ApprovedDocumentIntelligence,
    DocumentPassage,
)
from agentic_layer.schemas.review import ApprovedIntelligence, MetadataLayers
from agentic_layer.scripts import reindex
from agentic_layer.search import HashEmbedder, PgVectorIndex, build_embedder
from agentic_layer.search.embeddings import OpenAIEmbedder
from agentic_layer.search.passages import MAX_PASSAGE_CHARS, split_document
from agentic_layer.tools.document_store import CanonicalView
from agentic_layer.tools.pii_scanner import mask_sensitive
from agentic_layer.workflow.container import Container, build_container


@pytest.fixture
async def service(clean_database: None, settings: Settings) -> AsyncIterator[Container]:
    """The production wiring: no toolbox override, so tools use the real index."""
    settings.review_api_keys = [
        ReviewApiKey(reviewer_id="ann", tenant_id="acme", key_sha256=hash_key("acme-key")),
        ReviewApiKey(reviewer_id="bob", tenant_id="other", key_sha256=hash_key("other-key")),
    ]
    async with build_container(settings=settings, transport=InMemoryEventPublisher()) as built:
        yield built


@pytest.fixture
def approve(service: Container, write_canonical):
    """Store an approval whose canonical document has one text per page."""

    async def _approve(
        document_id: str,
        *pages: str,
        tenant: str = "acme",
        run: str = "1",
        age_minutes: int = 0,
        edits: dict | None = None,
    ) -> DocumentApprovedEvent:
        key = f"{tenant}-{document_id}-{run}"
        path = write_canonical(_document(document_id, *pages), f"{key}.json")
        await service.approvals.save(
            ApprovedIntelligence(
                intelligence_id=f"intel-{key}",
                run_id=f"run-{key}",
                document_id=document_id,
                tenant_id=tenant,
                canonical_uri=path.as_uri(),
                document_type="policy",
                metadata_layers=MetadataLayers(
                    agent_extracted_metadata={"title": f"Title of {document_id}"},
                    human_approved_metadata=edits or {},
                ),
                approved_at=utc_now() - timedelta(minutes=age_minutes),
            )
        )
        return DocumentApprovedEvent(
            document_id=document_id,
            run_id=f"run-{key}",
            tenant_id=tenant,
            canonical_uri=path.as_uri(),
            approved_by="policy",
            approval_mode="AUTO",
            intelligence_id=f"intel-{key}",
        )

    return _approve


def _document(document_id: str, *pages: str) -> dict:
    return {
        "document_id": document_id,
        "pages": [{"page_number": number} for number, _ in enumerate(pages, 1)],
        "blocks": [
            {"block_id": f"b{number}", "page_number": number, "text": text}
            for number, text in enumerate(pages, 1)
        ],
    }


async def _contents(service: Container) -> list[str]:
    async with service.database.session() as session:
        return list(
            await session.scalars(
                select(DocumentPassage.content).order_by(
                    DocumentPassage.document_id, DocumentPassage.position
                )
            )
        )


async def test_an_approved_document_is_found_with_its_page(service: Container, approve) -> None:
    event = await approve("travel", "Introduction and scope", "Hotel reimbursement ceiling")
    await approve("garden", "Watering schedule for tomatoes")
    assert await service.vector_indexer.handle(event) == {"indexed": True, "vectors": 2}
    await service.vector_indexer.index_document("acme", "garden")

    hits = await service.search_index.search("hotel reimbursement", 5, tenant_id="acme")

    assert [hit.document_id for hit in hits] == ["travel"]
    assert (hits[0].title, hits[0].page_number) == ("Title of travel", 2)
    assert "Hotel" in hits[0].snippet
    assert await service.search_index.search("?!", 5, tenant_id="acme") == []


async def test_tenants_never_see_each_other(service: Container, approve) -> None:
    for number in range(30):
        event = await approve(f"doc-{number}", "merger negotiation terms", tenant="other")
        await service.vector_indexer.handle(event)
    await service.vector_indexer.handle(await approve("mine", "merger calendar and agenda"))

    mine = await service.search_index.search("merger negotiation", 5, tenant_id="acme")
    assert [hit.document_id for hit in mine] == ["mine"], "closer foreign hits must not crowd it out"
    assert await service.search_index.search("merger", 5, tenant_id="third") == []


async def test_only_the_latest_approval_is_indexed(service: Container, approve) -> None:
    old = await approve("policy", "obsolete wording", "second page", run="1", age_minutes=5)
    await service.vector_indexer.handle(old)
    new = await approve("policy", "current wording", run="2")

    await service.vector_indexer.handle(new)
    await service.vector_indexer.handle(old)  # a late replay
    await service.vector_indexer.handle(new)

    assert await _contents(service) == ["current wording"]


async def test_an_approval_overtaken_while_embedding_is_dropped(
    service: Container, approve
) -> None:
    await approve("policy", "old", run="1", age_minutes=5)
    old = await service.approvals.latest("acme", "policy")
    await approve("policy", "current wording", run="2")
    await service.vector_indexer.index_document("acme", "policy")

    assert old is not None
    assert await service.search_index.replace(old, title="old", passages=[]) == 0
    assert await _contents(service) == ["current wording"]


async def test_deleting_an_approval_removes_it_from_search(service: Container, approve) -> None:
    await service.vector_indexer.handle(await approve("policy", "some wording"))
    async with service.database.session() as session:
        await session.execute(delete(ApprovedDocumentIntelligence))
    assert await _contents(service) == []


async def test_sensitive_values_are_masked_before_embedding(
    service: Container, approve, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []
    embed = HashEmbedder.embed

    async def _spy(self: HashEmbedder, texts: Sequence[str]) -> list[list[float]]:
        seen.extend(texts)
        return await embed(self, texts)

    monkeypatch.setattr(HashEmbedder, "embed", _spy)
    pages = ["clean"] * 11 + ["Contact jane@example.com, password: hunter2secret"]
    await service.vector_indexer.handle(
        await approve("contacts", *pages, edits={"title": "For bob@example.com"})
    )

    stored = await _contents(service)
    assert stored[-1] == "Contact [email], [password_assignment]"
    for text in (*seen, *stored):
        assert "example.com" not in text and "hunter2" not in text


async def test_agents_search_approved_documents_only(
    service: Container, approve, state
) -> None:
    await service.vector_indexer.handle(await approve("self", "supplier onboarding rules"))
    await service.vector_indexer.handle(await approve("peer", "supplier onboarding checklist"))
    ctx = service.graph_deps.tool_context(
        initial_state(run_id="r", document_id="self", tenant_id="acme", canonical_uri="x")
    )

    found = await service.graph_deps.toolbox.get_related_documents.call(
        ctx, query="supplier onboarding"
    )

    assert [hit.document_id for hit in found.related] == ["peer"], "no sample data, not itself"


async def test_other_models_vectors_are_ignored(service: Container, approve) -> None:
    await service.vector_indexer.handle(await approve("policy", "some wording"))

    class OtherModel(HashEmbedder):
        model = "other"

    index = PgVectorIndex(service.database, OtherModel())
    assert await index.search("some wording", 5, tenant_id="acme") == []


async def test_search_api_uses_the_tenant_of_the_key(service: Container, approve) -> None:
    await service.vector_indexer.handle(await approve("travel", "hotel ceiling"))
    app = create_app()
    app.state.container = service
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:

        async def _search(body: dict, key: str | None) -> httpx.Response:
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            return await client.post("/api/search", json=body, headers=headers)

        found = await _search({"query": "hotel"}, "acme-key")
        assert [hit["document_id"] for hit in found.json()] == ["travel"]
        assert (await _search({"query": "hotel"}, "other-key")).json() == []
        assert (await _search({"query": "hotel"}, None)).status_code == 401
        for body in (
            {"query": " "},
            {"query": "hotel", "limit": 1000},
            {"query": "hotel", "tenant_id": "acme"},
        ):
            assert (await _search(body, "other-key")).status_code == 422


async def test_reindex_continues_after_a_failure(
    service: Container, approve, monkeypatch: pytest.MonkeyPatch, capsys, tmp_path: Path
) -> None:
    await approve("a-missing", "text")
    (tmp_path / "acme-a-missing-1.json").unlink()
    await approve("b-present", "text")
    await approve("c-other", "text", tenant="other")
    monkeypatch.setattr(
        reindex, "build_container", lambda: build_container(settings=service.settings)
    )

    assert await reindex._run("acme") == 1

    output = capsys.readouterr().out
    assert "FAILED  acme/a-missing" in output
    assert "ok      acme/b-present: 1 passages" in output
    assert "1 of 2 documents indexed" in output
    async with service.database.session() as session:
        assert await session.scalar(select(func.count()).select_from(DocumentPassage)) == 1


def test_passages_respect_pages_and_the_size_limit() -> None:
    long = "word " * 1000
    view = CanonicalView.model_validate(
        _document("d", f"short\n\n{long}\n\nend", "x" * 4000, "nul\x00byte", "")
    )
    passages = split_document(view)

    assert all(0 < len(item.text) <= MAX_PASSAGE_CHARS for item in passages)
    assert [item.page_number for item in passages] == sorted(i.page_number for i in passages)
    first_page = " ".join(item.text for item in passages if item.page_number == 1)
    assert first_page.split() == ["short", *long.split(), "end"]
    assert "".join(i.text for i in passages if i.page_number == 2) == "x" * 4000
    assert passages[-1].text == "nulbyte"


def test_passages_drop_padding_and_empty_table_rows() -> None:
    table = f"| Travel{' ' * 40}| 12 |\n|{'-' * 40}|\nScope {'.' * 60} 3"
    view = CanonicalView.model_validate(_document("d", table, "|  |  |"))

    assert [(item.page_number, item.text) for item in split_document(view)] == [
        (1, "| Travel | 12 |\n|---|\nScope ... 3")
    ]


async def test_unrelated_text_stays_below_the_default_score() -> None:
    query, related, unrelated = await HashEmbedder().embed(
        ["cake recipe with butter", "a butter cake for the party", "the audit was with the team"]
    )

    def _score(other: list[float]) -> float:
        return sum(a * b for a, b in zip(query, other, strict=True))

    assert _score(unrelated) < Settings().search_min_score < _score(related)


def test_masking_keeps_ordinary_figures() -> None:
    table = "Budget 2021 2022 2023 2024 and host 10.0.0.1, Mr. Smith"
    assert mask_sensitive(table) == table
    assert mask_sensitive("card 4111 1111 1111 1111 ok") == "card [credit_card] ok"
    key = "-----BEGIN PRIVATE KEY-----\nabc\ndef\n-----END PRIVATE KEY-----\nafter"
    assert mask_sensitive(key) == "[private_key]\nafter"


async def test_hash_embeddings_are_stable_and_ignore_accents() -> None:
    first, second, other = await HashEmbedder().embed(["Sécurité réseau", "SECURITE reseau", "x y"])
    assert first == second
    assert len(first) == EMBEDDING_DIMENSIONS
    assert not any(other), "single letters carry no meaning"


async def test_openai_embeddings_are_opt_in_and_batched(monkeypatch: pytest.MonkeyPatch) -> None:
    assert isinstance(build_embedder(Settings(llm_provider="openai")), HashEmbedder)
    pytest.importorskip("openai")
    monkeypatch.setenv("OPENAI_API_KEY", "test")
    embedder = build_embedder(Settings(embedding_provider="openai"))
    assert isinstance(embedder, OpenAIEmbedder)
    requests: list[dict] = []

    def _respond(request: httpx.Request) -> httpx.Response:
        import json

        body = json.loads(request.content)
        requests.append(body)
        data = [
            {"object": "embedding", "index": i, "embedding": [float(text)]}
            for i, text in enumerate(body["input"])
        ]
        usage = {"prompt_tokens": 1, "total_tokens": 1}
        return httpx.Response(
            200, json={"object": "list", "data": data, "model": body["model"], "usage": usage}
        )

    embedder._client = embedder._client.with_options(
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(_respond))
    )
    vectors = await embedder.embed([str(number) for number in range(250)])

    assert vectors == [[float(number)] for number in range(250)]
    assert [len(body["input"]) for body in requests] == [100, 100, 50]
    assert {body["dimensions"] for body in requests} == {EMBEDDING_DIMENSIONS}
