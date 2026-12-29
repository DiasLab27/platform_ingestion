"""Read-only access to canonical documents produced by the ingestion pipeline.

This is intentionally decoupled from `pdf_ingestion`: it validates only the
fields the agentic layer needs and ignores everything else, so the two projects
can evolve independently.
"""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import unquote, urlparse

from pydantic import BaseModel, ConfigDict, Field


class CanonicalPage(BaseModel):
    model_config = ConfigDict(extra="ignore")

    page_number: int
    char_count: int = 0
    has_usable_text: bool = False
    is_image_only: bool = False
    is_likely_scanned: bool = False
    ocr_applied: bool = False
    confidence: float | None = None
    failed: bool = False


class CanonicalBlock(BaseModel):
    model_config = ConfigDict(extra="ignore")

    block_id: str
    page_number: int
    sequence: int = 0
    block_type: str = "paragraph"
    text: str = ""
    section_path: list[str] = Field(default_factory=list)
    confidence: float | None = None


class CanonicalView(BaseModel):
    """Slim projection of `CanonicalDocument` for reasoning and retrieval."""

    model_config = ConfigDict(extra="ignore")

    document_id: str
    source_checksum_sha256: str = ""
    contract_version: str = ""
    primary_parser: str = "none"
    ocr_page_numbers: list[int] = Field(default_factory=list)
    metadata: dict = Field(default_factory=dict)
    pages: list[CanonicalPage] = Field(default_factory=list)
    blocks: list[CanonicalBlock] = Field(default_factory=list)
    visual_assets: list[dict] = Field(default_factory=list)
    quality_report: dict | None = None

    # -- derived signals used by the quality node --------------------------
    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def total_characters(self) -> int:
        return sum(len(block.text) for block in self.blocks)

    @property
    def table_blocks(self) -> list[CanonicalBlock]:
        return [b for b in self.blocks if "table" in b.block_type]

    @property
    def empty_page_numbers(self) -> list[int]:
        return [p.page_number for p in self.pages if p.char_count == 0 and not p.ocr_applied]

    @property
    def failed_page_numbers(self) -> list[int]:
        return [p.page_number for p in self.pages if p.failed]

    def page_text(self, page_number: int) -> str:
        blocks = sorted(
            (b for b in self.blocks if b.page_number == page_number),
            key=lambda b: b.sequence,
        )
        return "\n\n".join(b.text for b in blocks if b.text.strip())

    def head_text(self, max_chars: int = 6000) -> str:
        """Leading text used as the reasoning window; bounded on purpose."""
        chunks: list[str] = []
        size = 0
        for block in self.blocks:
            text = block.text.strip()
            if not text:
                continue
            chunks.append(text)
            size += len(text)
            if size >= max_chars:
                break
        return "\n\n".join(chunks)[:max_chars]

    def sections(self) -> list[str]:
        seen: list[str] = []
        for block in self.blocks:
            if block.block_type in {"heading", "title", "section_header"} and block.text.strip():
                label = block.text.strip()
                if label not in seen:
                    seen.append(label)
        return seen


def uri_to_path(uri: str, *, root: Path | None = None) -> Path:
    """Resolve `file://` URIs and bare paths, optionally relative to a root."""
    parsed = urlparse(uri)
    if parsed.scheme in {"", "file"}:
        raw = unquote(parsed.path if parsed.scheme == "file" else uri)
        path = Path(raw)
        if not path.is_absolute() and root is not None:
            path = root / path
        return path
    raise ValueError(f"Unsupported canonical URI scheme: {parsed.scheme!r} ({uri})")


class CanonicalDocumentStore:
    """Loads and caches canonical documents by URI for the duration of a run."""

    def __init__(self, *, root: Path | None = None) -> None:
        self._root = root
        self._cache: dict[str, CanonicalView] = {}

    def load(self, uri: str) -> CanonicalView:
        if uri in self._cache:
            return self._cache[uri]
        path = uri_to_path(uri, root=self._root)
        if not path.exists():
            raise FileNotFoundError(f"Canonical document not found: {path}")
        payload = json.loads(path.read_text(encoding="utf-8"))
        view = CanonicalView.model_validate(payload)
        self._cache[uri] = view
        return view

    def put(self, uri: str, view: CanonicalView) -> None:
        """Seed the cache directly (used by tests and the local demo)."""
        self._cache[uri] = view


__all__ = [
    "CanonicalBlock",
    "CanonicalDocumentStore",
    "CanonicalPage",
    "CanonicalView",
    "uri_to_path",
]
