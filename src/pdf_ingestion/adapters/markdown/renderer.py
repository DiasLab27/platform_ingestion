"""Deterministic Markdown projection of CanonicalDocument."""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict

from pdf_ingestion.domain.enums.engines import BlockType, ExtractionMethod
from pdf_ingestion.domain.ids import asset_filename
from pdf_ingestion.domain.models.canonical import CanonicalDocument, DocumentBlock, DocumentPage
from pdf_ingestion.domain.models.visual import MarkdownArtifact, VisualAsset

_VISUAL_TYPES = {
    BlockType.IMAGE_REFERENCE,
    BlockType.CHART_REFERENCE,
    BlockType.DIAGRAM_REFERENCE,
    BlockType.COMPLEX_TABLE_REFERENCE,
}

_OCR_METHODS = {
    ExtractionMethod.OCR_PADDLE,
    ExtractionMethod.OCR_TESSERACT,
}


class MarkdownCanonicalRenderer:
    """
    Renders CanonicalDocument -> MarkdownArtifact.

    Never invents semantic descriptions for charts/diagrams/complex tables.
    Emits stable visual-asset placeholders (with ../assets/ links) and keeps
    OCR text in reading order so later multimodal / RAG steps can resolve files.
    """

    name = "markdown_canonical_renderer"
    version = "1.1.0"

    def render(self, document: CanonicalDocument) -> MarkdownArtifact:
        lines: list[str] = []
        asset_by_id = {a.asset_id: a for a in document.visual_assets}
        assets_by_page: dict[int, list[VisualAsset]] = defaultdict(list)
        for asset in document.visual_assets:
            assets_by_page[asset.page_number].append(asset)
        page_by_number = {p.page_number: p for p in document.pages}
        blocks_by_page: dict[int, list[DocumentBlock]] = defaultdict(list)
        for block in document.blocks:
            blocks_by_page[block.page_number].append(block)
        visual_ids: list[str] = []
        emitted_asset_ids: set[str] = set()

        def flush_unemitted(page_number: int) -> None:
            for asset in assets_by_page.get(page_number, []):
                if asset.asset_id in emitted_asset_ids:
                    continue
                lines.append(self._render_asset(asset))
                emitted_asset_ids.add(asset.asset_id)
                visual_ids.append(asset.asset_id)

        page_numbers = sorted(set(blocks_by_page) | set(assets_by_page))
        for index, page_number in enumerate(page_numbers):
            if index > 0:
                lines.append("")
                lines.append(f"<!-- page-break: {page_number} -->")
                lines.append("")
            for block in blocks_by_page.get(page_number, []):
                rendered = self._render_block(
                    block, asset_by_id, page_by_number.get(block.page_number)
                )
                if rendered:
                    lines.append(rendered)
                    if block.source_asset_id:
                        visual_ids.append(block.source_asset_id)
                        emitted_asset_ids.add(block.source_asset_id)
            flush_unemitted(page_number)

        content = "\n\n".join(lines).strip() + "\n"
        checksum = hashlib.sha256(content.encode("utf-8")).hexdigest()
        return MarkdownArtifact(
            document_id=document.document_id,
            content=content,
            relative_path="document.md",
            checksum_sha256=checksum,
            visual_asset_ids=sorted(set(visual_ids)),
            contract_version=document.contract_version,
            renderer_name=self.name,
            renderer_version=self.version,
        )

    def _render_block(
        self,
        block: DocumentBlock,
        assets: dict[str, VisualAsset],
        page: DocumentPage | None,
    ) -> str:
        if block.block_type == BlockType.PAGE_BREAK:
            return f"<!-- page-break: {block.page_number} -->"
        if block.block_type in {
            BlockType.IMAGE_REFERENCE,
            BlockType.CHART_REFERENCE,
            BlockType.DIAGRAM_REFERENCE,
        }:
            return self._maybe_wrap_ocr(block, self._render_visual(block, assets), page)
        if block.block_type == BlockType.COMPLEX_TABLE_REFERENCE:
            return self._maybe_wrap_ocr(block, self._render_complex_table(block, assets), page)

        text = (block.text or "").strip()
        if not text and block.block_type != BlockType.TABLE and not block.source_asset_id:
            return ""

        if block.block_type == BlockType.TITLE:
            body = f"# {self._single_line(text)}" if text else ""
        elif block.block_type == BlockType.HEADING:
            level = min(3, max(2, text.count("#") or 2))
            clean = text.lstrip("#").strip()
            body = f"{'#' * level} {self._single_line(clean)}" if clean else ""
        elif block.block_type == BlockType.LIST:
            items = [ln.strip() for ln in text.splitlines() if ln.strip()]
            out = []
            for item in items:
                if re.match(r"^([-*+]|\d+\.)\s+", item):
                    out.append(item)
                else:
                    out.append(f"- {item}")
            body = "\n".join(out)
        elif block.block_type == BlockType.CODE:
            body = f"```\n{text.strip('`').strip()}\n```" if text else ""
        elif block.block_type == BlockType.CAPTION:
            body = f"> Caption: {self._single_line(text)}" if text else ""
        elif block.block_type == BlockType.TABLE:
            if self._looks_like_pipe_table(text):
                body = text
            else:
                body = self._plain_table_fallback(text)
        else:
            body = text

        if block.source_asset_id and block.block_type not in _VISUAL_TYPES:
            visual = self._render_visual(block, assets)
            if body and visual:
                body = f"{body}\n\n{visual}"
            else:
                body = visual or body

        return self._maybe_wrap_ocr(block, body, page)

    def _render_complex_table(self, block: DocumentBlock, assets: dict[str, VisualAsset]) -> str:
        text = (block.text or "").strip()
        visual = self._render_visual(block, assets, include_caption=not self._looks_like_pipe_table(text))
        if self._looks_like_pipe_table(text):
            return f"{text}\n\n{visual}" if visual else text
        return visual

    def _render_visual(
        self,
        block: DocumentBlock,
        assets: dict[str, VisualAsset],
        *,
        include_caption: bool = True,
    ) -> str:
        asset_id = block.source_asset_id
        asset = assets.get(asset_id) if asset_id else None
        if asset is not None:
            return self._render_asset(
                asset,
                caption_override=block.text,
                include_caption=include_caption,
            )
        asset_type = block.block_type.value.replace("_reference", "")
        filename = asset_filename(asset_id) if asset_id else "missing.png"
        rel_path = f"../assets/{filename}"
        parts = [
            "<!-- visual-asset",
            f"asset_id: {asset_id or 'unknown'}",
            f"type: {asset_type}",
            f"page: {block.page_number}",
            f"path: {rel_path}",
            "-->",
            f"![{asset_type}]({rel_path})",
        ]
        if include_caption and block.text and not self._looks_like_pipe_table(block.text):
            parts.append(f"> Caption: {self._single_line(block.text)}")
        return "\n".join(parts)

    def _render_asset(
        self,
        asset: VisualAsset,
        *,
        caption_override: str | None = None,
        include_caption: bool = True,
    ) -> str:
        filename = asset_filename(asset.asset_id)
        rel_path = f"../assets/{filename}"
        asset_type = asset.asset_type.value
        caption = None
        if include_caption:
            caption = asset.caption
            if not caption and caption_override and not self._looks_like_pipe_table(caption_override):
                caption = caption_override
        parts = [
            "<!-- visual-asset",
            f"asset_id: {asset.asset_id}",
            f"type: {asset_type}",
            f"page: {asset.page_number}",
            f"path: {rel_path}",
            "-->",
            f"![{asset_type}]({rel_path})",
        ]
        if caption:
            parts.append(f"> Caption: {self._single_line(caption)}")
        return "\n".join(parts)

    def _maybe_wrap_ocr(self, block: DocumentBlock, body: str, page: DocumentPage | None) -> str:
        if not body:
            return body
        is_ocr = block.extraction_method in _OCR_METHODS
        if not is_ocr and page is not None and page.ocr_applied and block.block_type == BlockType.PARAGRAPH:
            is_ocr = True
        if not is_ocr:
            return body
        engine = block.parser_or_engine or (page.ocr_engine if page else None) or "ocr"
        conf = block.confidence if block.confidence is not None else (page.confidence if page else None)
        parts = [
            "<!-- ocr",
            f"page: {block.page_number}",
            f"engine: {engine}",
        ]
        if conf is not None:
            parts.append(f"confidence: {conf}")
        parts.append("-->")
        return "\n".join(parts) + "\n" + body

    @staticmethod
    def _single_line(text: str) -> str:
        return re.sub(r"\s+", " ", text).strip()

    @staticmethod
    def _looks_like_pipe_table(text: str) -> bool:
        rows = [ln.strip() for ln in text.splitlines() if ln.strip()]
        pipe_rows = [r for r in rows if r.startswith("|") and r.count("|") >= 2]
        return len(pipe_rows) >= 2

    @classmethod
    def _plain_table_fallback(cls, text: str) -> str:
        rows = [r.strip() for r in text.splitlines() if r.strip()]
        if not rows:
            return ""
        split_rows = [cls._split_table_row(r) for r in rows]
        width = max(len(r) for r in split_rows)
        if width <= 1:
            # Single-column fallback keeps content readable without inventing structure.
            header = split_rows[0][0]
            body = split_rows[1:]
            lines = [f"| {header} |", "| --- |"]
            lines.extend(f"| {r[0]} |" for r in body)
            return "\n".join(lines)
        normalized = [r + [""] * (width - len(r)) for r in split_rows]
        header = normalized[0]
        sep = ["---"] * width
        out = [
            "| " + " | ".join(header) + " |",
            "| " + " | ".join(sep) + " |",
        ]
        out.extend("| " + " | ".join(r) + " |" for r in normalized[1:])
        return "\n".join(out)

    @staticmethod
    def _split_table_row(row: str) -> list[str]:
        if "|" in row:
            cells = [c.strip() for c in row.strip().strip("|").split("|")]
            return cells or [row]
        # Prefer tab-delimited, then 2+ space aligned columns.
        if "\t" in row:
            cells = [c.strip() for c in row.split("\t") if c.strip()]
            if len(cells) > 1:
                return cells
        cells = [c.strip() for c in re.split(r"\s{2,}", row) if c.strip()]
        return cells or [row]
