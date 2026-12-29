"""Document-reference tools.

The graph state holds URIs, not document bodies. Nodes pull bounded slices of
content through these tools so context size stays predictable.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from agentic_layer.tools.base import Tool, ToolContext, ToolError
from agentic_layer.tools.document_store import CanonicalDocumentStore


class GetPagesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page_numbers: list[int] = Field(default_factory=list, max_length=20)
    max_chars: int = Field(default=8000, ge=100, le=100_000)


class PageContent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page_number: int
    text: str
    truncated: bool = False
    ocr_applied: bool = False


class GetPagesOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: str
    pages: list[PageContent] = Field(default_factory=list)
    total_pages: int = 0


class GetDocumentPagesTool(Tool[GetPagesInput, GetPagesOutput]):
    name = "get_document_pages"
    description = "Return text for specific pages of the canonical document."
    required_permission = "document:read"
    input_model = GetPagesInput
    output_model = GetPagesOutput

    def __init__(self, store: CanonicalDocumentStore, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self._store = store

    async def _run(self, ctx: ToolContext, payload: GetPagesInput) -> GetPagesOutput:
        if not ctx.canonical_uri:
            raise ToolError("No canonical_uri bound to this tool context")
        view = await self._store.aload(ctx.canonical_uri)
        wanted = payload.page_numbers or [p.page_number for p in view.pages[:5]]
        budget = payload.max_chars
        pages: list[PageContent] = []
        ocr_pages = set(view.ocr_page_numbers)
        for number in wanted:
            text = view.page_text(number)
            truncated = len(text) > budget
            pages.append(
                PageContent(
                    page_number=number,
                    text=text[:budget],
                    truncated=truncated,
                    ocr_applied=number in ocr_pages,
                )
            )
            budget -= min(len(text), budget)
            if budget <= 0:
                break
        return GetPagesOutput(
            document_id=view.document_id, pages=pages, total_pages=view.page_count
        )


class GetSectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    section: str = Field(min_length=1, max_length=200)
    max_chars: int = Field(default=6000, ge=100, le=100_000)


class GetSectionOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_id: str
    section: str
    found: bool = False
    text: str = ""
    available_sections: list[str] = Field(default_factory=list)


class GetDocumentSectionTool(Tool[GetSectionInput, GetSectionOutput]):
    name = "get_document_section"
    description = "Return the text under a named heading/section."
    required_permission = "document:read"
    input_model = GetSectionInput
    output_model = GetSectionOutput

    def __init__(self, store: CanonicalDocumentStore, **kwargs: object) -> None:
        super().__init__(**kwargs)  # type: ignore[arg-type]
        self._store = store

    async def _run(self, ctx: ToolContext, payload: GetSectionInput) -> GetSectionOutput:
        if not ctx.canonical_uri:
            raise ToolError("No canonical_uri bound to this tool context")
        view = await self._store.aload(ctx.canonical_uri)
        target = payload.section.strip().lower()
        collected: list[str] = []
        capturing = False
        for block in view.blocks:
            is_heading = block.block_type in {"heading", "title", "section_header"}
            if is_heading:
                if capturing:
                    break
                capturing = target in block.text.strip().lower()
                continue
            if capturing and block.text.strip():
                collected.append(block.text.strip())
        text = "\n\n".join(collected)[: payload.max_chars]
        return GetSectionOutput(
            document_id=view.document_id,
            section=payload.section,
            found=bool(text),
            text=text,
            available_sections=view.sections()[:50],
        )


__all__ = [
    "GetDocumentPagesTool",
    "GetDocumentSectionTool",
    "GetPagesOutput",
    "GetSectionOutput",
]
