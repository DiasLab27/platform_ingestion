"""Extract typed VisualAssets from parsed output and page renders."""

from __future__ import annotations

import hashlib
from pathlib import Path

from pdf_ingestion.application.ports.contracts import PageRenderer, VisualAssetStore
from pdf_ingestion.domain.enums.engines import (
    BlockType,
    ExtractionMethod,
    VisualAssetType,
)
from pdf_ingestion.domain.ids import (
    asset_filename,
    make_asset_id,
    make_block_id,
    make_provenance_id,
)
from pdf_ingestion.domain.models.canonical import DocumentBlock
from pdf_ingestion.domain.models.common import BoundingBox, LimitsConfig
from pdf_ingestion.domain.models.context import ParsingContext
from pdf_ingestion.domain.models.parsed import ParsedBlock, ParsedDocument, ParsedPage
from pdf_ingestion.domain.models.provenance import ProvenanceRecord
from pdf_ingestion.domain.models.visual import VisualAsset

_VISUAL_BLOCK_TYPES = {
    BlockType.IMAGE_REFERENCE.value: VisualAssetType.IMAGE,
    BlockType.CHART_REFERENCE.value: VisualAssetType.CHART,
    BlockType.DIAGRAM_REFERENCE.value: VisualAssetType.DIAGRAM,
    BlockType.COMPLEX_TABLE_REFERENCE.value: VisualAssetType.COMPLEX_TABLE,
}

_REF_BLOCK = {
    VisualAssetType.IMAGE: BlockType.IMAGE_REFERENCE,
    VisualAssetType.CHART: BlockType.CHART_REFERENCE,
    VisualAssetType.DIAGRAM: BlockType.DIAGRAM_REFERENCE,
    VisualAssetType.COMPLEX_TABLE: BlockType.COMPLEX_TABLE_REFERENCE,
    VisualAssetType.FIGURE: BlockType.IMAGE_REFERENCE,
    VisualAssetType.UNKNOWN_VISUAL: BlockType.IMAGE_REFERENCE,
}


class VisualAssetExtractor:
    def __init__(
        self,
        *,
        store: VisualAssetStore,
        renderer: PageRenderer | None = None,
        limits: LimitsConfig | None = None,
    ) -> None:
        self._store = store
        self._renderer = renderer
        self._limits = limits or LimitsConfig()

    def extract(
        self,
        parsed: ParsedDocument,
        *,
        context: ParsingContext,
        pdf_path: Path,
    ) -> tuple[list[VisualAsset], list[DocumentBlock]]:
        assets: list[VisualAsset] = []
        reference_blocks: list[DocumentBlock] = []
        ordinals: dict[tuple[int, str], int] = {}
        candidates = self._collect_candidates(parsed)

        for cand in candidates[: self._limits.max_visual_assets]:
            asset_type = self._resolve_type(cand.block_type, cand.metadata)
            key = (cand.page_number, asset_type.value)
            ordinals[key] = ordinals.get(key, 0) + 1
            ordinal = ordinals[key]
            asset_id = make_asset_id(
                document_id=parsed.document_id,
                checksum_sha256=parsed.checksum_sha256,
                page_number=cand.page_number,
                bounding_box=cand.bounding_box,
                asset_type=asset_type,
                ordinal=ordinal,
            )
            content = self._render_content(
                pdf_path, cand.page_number, bounding_box=cand.bounding_box
            )
            checksum = hashlib.sha256(content).hexdigest() if content else None
            location = f"assets/{asset_filename(asset_id)}"
            surrounding = self._surrounding_text(parsed, cand.page_number, cand.sequence)
            caption = cand.metadata.get("caption") or (cand.text or None)

            prov = ProvenanceRecord(
                provenance_id=make_provenance_id(
                    checksum_sha256=parsed.checksum_sha256,
                    kind="visual",
                    page_number=cand.page_number,
                    subject_id=asset_id,
                ),
                document_id=parsed.document_id,
                source_checksum_sha256=parsed.checksum_sha256,
                source_page=cand.page_number,
                bounding_box=cand.bounding_box,
                extraction_method=ExtractionMethod.RENDERED_CROP.value,
                parser_or_engine=parsed.parser_name.value,
                parser_version=parsed.parser_version,
                confidence=cand.confidence,
                processing_run_id=context.processing_run_id,
                related_visual_asset_id=asset_id,
            )
            asset = VisualAsset(
                asset_id=asset_id,
                document_id=parsed.document_id,
                page_number=cand.page_number,
                asset_type=asset_type,
                bounding_box=cand.bounding_box,
                content_location=location,
                checksum_sha256=checksum,
                extraction_method=ExtractionMethod.RENDERED_CROP,
                source_parser=parsed.parser_name.value,
                caption=caption,
                surrounding_text=surrounding,
                confidence=cand.confidence,
                provenance=prov,
            )
            if content:
                asset = self._store.save(asset, content)
            assets.append(asset)

            # Link the originating parsed block so markdown placeholders resolve.
            cand.metadata["source_asset_id"] = asset_id

            ref_type = _REF_BLOCK[asset_type]
            block_id = make_block_id(
                checksum_sha256=parsed.checksum_sha256,
                page_number=cand.page_number,
                sequence=cand.sequence,
                block_type=ref_type.value,
            )
            reference_blocks.append(
                DocumentBlock(
                    block_id=block_id,
                    page_number=cand.page_number,
                    sequence=cand.sequence,
                    block_type=ref_type,
                    text=caption or "",
                    bounding_box=cand.bounding_box,
                    confidence=cand.confidence,
                    extraction_method=ExtractionMethod.RENDERED_CROP,
                    parser_or_engine=parsed.parser_name.value,
                    source_asset_id=asset_id,
                    provenance=prov,
                )
            )
            asset.related_block_ids.append(block_id)

        return assets, reference_blocks

    def _collect_candidates(self, parsed: ParsedDocument) -> list[ParsedBlock]:
        candidates = [
            b
            for b in parsed.blocks
            if b.block_type in _VISUAL_BLOCK_TYPES or b.metadata.get("is_visual")
        ]
        covered_pages = {c.page_number for c in candidates}
        for page in parsed.pages:
            if page.page_number in covered_pages:
                continue
            if not self._page_needs_visual_fallback(page):
                continue
            bbox = None
            if page.width and page.height:
                bbox = BoundingBox(x0=0, y0=0, x1=page.width, y1=page.height)
            used = {b.sequence for b in parsed.blocks if b.page_number == page.page_number}
            seq = 0
            while seq in used:
                seq += 1
            candidates.append(
                ParsedBlock(
                    page_number=page.page_number,
                    sequence=seq,
                    block_type=BlockType.IMAGE_REFERENCE.value,
                    text="",
                    bounding_box=bbox,
                    extraction_method=ExtractionMethod.RENDERED_CROP,
                    parser_or_engine=parsed.parser_name.value,
                    metadata={"is_visual": True, "asset_type": VisualAssetType.FIGURE.value},
                )
            )
        return candidates

    @staticmethod
    def _page_needs_visual_fallback(page: ParsedPage) -> bool:
        """Keep a cropped page image even after OCR clears is_image_only."""
        return bool(
            page.is_image_only
            or page.has_embedded_images
            or page.is_likely_scanned
            or page.ocr_engine is not None
        )

    def _render_content(
        self,
        pdf_path: Path,
        page_number: int,
        *,
        bounding_box: BoundingBox | None,
    ) -> bytes:
        if self._renderer is None:
            return b""
        try:
            dpi = self._limits.page_render_dpi
            render_region = getattr(self._renderer, "render_region", None)
            if callable(render_region):
                return render_region(
                    pdf_path,
                    page_number,
                    dpi=dpi,
                    bounding_box=bounding_box,
                )
            return self._renderer.render_page(pdf_path, page_number, dpi=dpi)
        except Exception:  # noqa: BLE001
            return b""

    @staticmethod
    def _resolve_type(block_type: str, metadata: dict) -> VisualAssetType:
        if block_type in _VISUAL_BLOCK_TYPES:
            return _VISUAL_BLOCK_TYPES[block_type]
        raw = metadata.get("asset_type")
        if raw:
            try:
                return VisualAssetType(str(raw))
            except ValueError:
                pass
        return VisualAssetType.FIGURE

    @staticmethod
    def _surrounding_text(parsed: ParsedDocument, page_number: int, sequence: int) -> str | None:
        texts = [
            b.text
            for b in parsed.blocks
            if b.page_number == page_number
            and b.sequence != sequence
            and b.text
            and b.block_type not in _VISUAL_BLOCK_TYPES
        ]
        if not texts:
            page = next((p for p in parsed.pages if p.page_number == page_number), None)
            if page and page.text:
                return page.text[:500]
            return None
        return " ".join(texts)[:500]
