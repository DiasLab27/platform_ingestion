"""Read-only access to canonical documents produced by the ingestion pipeline.

This is intentionally decoupled from `pdf_ingestion`: it validates only the
fields the agentic layer needs and ignores everything else, so the two projects
can evolve independently.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import fsspec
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


def read_canonical(
    uri: str,
    *,
    root: str | Path | None = None,
    storage_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Load canonical JSON from a local path, a `file://` URI or object storage.

    URIs arrive in events, so a remote one is only followed below the configured
    root: an event must not choose which bucket or host this service reads.
    """
    if "://" not in uri or uri.startswith("file://"):
        local_root = None if root is None or "://" in str(root) else Path(root)
        path = uri_to_path(uri, root=local_root)
        if not path.exists():
            raise FileNotFoundError(f"Canonical document not found: {path}")
        return json.loads(path.read_text(encoding="utf-8"))

    prefix = f"{str(root).rstrip('/')}/" if root is not None and "://" in str(root) else None
    if (
        prefix is None
        or not uri.startswith(prefix)
        or "::" in uri  # fsspec would follow a chained second URL
        or ".." in uri.split("/")
    ):
        raise ValueError(f"Canonical URI is outside the configured document root: {uri}")
    fs, path = fsspec.core.url_to_fs(uri, **(storage_options or {}))
    try:
        return json.loads(fs.cat_file(path))
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Canonical document not found: {uri}") from exc


class CanonicalDocumentStore:
    """Loads and caches canonical documents by URI for the duration of a run."""

    def __init__(
        self,
        *,
        root: str | Path | None = None,
        storage_options: dict[str, Any] | None = None,
    ) -> None:
        self._root = root
        self._storage_options = storage_options
        self._cache: dict[str, CanonicalView] = {}

    def load(self, uri: str) -> CanonicalView:
        if uri in self._cache:
            return self._cache[uri]
        payload = read_canonical(uri, root=self._root, storage_options=self._storage_options)
        view = CanonicalView.model_validate(payload)
        self._cache[uri] = view
        return view

    async def aload(self, uri: str) -> CanonicalView:
        """`load` without blocking the event loop while storage answers."""
        if uri in self._cache:
            return self._cache[uri]
        return await asyncio.to_thread(self.load, uri)

    def put(self, uri: str, view: CanonicalView) -> None:
        """Seed the cache directly (used by tests and the local demo)."""
        self._cache[uri] = view


__all__ = [
    "CanonicalBlock",
    "CanonicalDocumentStore",
    "CanonicalPage",
    "CanonicalView",
    "read_canonical",
    "uri_to_path",
]
