"""Normalize ParsedDocument into CanonicalDocument + provenance."""

from __future__ import annotations

from pdf_ingestion.domain.enums.engines import BlockType, ExtractionMethod, ParserName
from pdf_ingestion.domain.ids import make_block_id, make_provenance_id
from pdf_ingestion.domain.models.canonical import (
    CanonicalDocument,
    CanonicalMetadata,
    DocumentBlock,
    DocumentPage,
)
from pdf_ingestion.domain.models.common import LimitsConfig
from pdf_ingestion.domain.models.context import ParsingContext
from pdf_ingestion.domain.models.parsed import ParsedBlock, ParsedDocument
from pdf_ingestion.domain.models.provenance import ProvenanceRecord
from pdf_ingestion.domain.models.visual import VisualAsset

_BLOCK_MAP: dict[str, BlockType] = {bt.value: bt for bt in BlockType}


class Canonicalizer:
    def __init__(self, limits: LimitsConfig | None = None) -> None:
        self._limits = limits or LimitsConfig()

    def canonicalize(
        self,
        parsed: ParsedDocument,
        *,
        context: ParsingContext,
        visual_assets: list[VisualAsset] | None = None,
    ) -> CanonicalDocument:
        assets = visual_assets or []
        pages = [
            DocumentPage(
                page_number=p.page_number,
                width=p.width,
                height=p.height,
                char_count=p.char_count,
                has_usable_text=p.has_usable_text,
                is_image_only=p.is_image_only,
                is_likely_scanned=p.is_likely_scanned,
                ocr_applied=p.ocr_engine is not None,
                ocr_engine=p.ocr_engine.value if p.ocr_engine else None,
                confidence=p.confidence,
                failed=p.failed,
            )
            for p in parsed.pages
        ][: self._limits.max_pages]

        blocks: list[DocumentBlock] = []
        provenance: list[ProvenanceRecord] = []
        ocr_provenance: list[ProvenanceRecord] = []

        source_blocks = parsed.blocks or self._blocks_from_pages(parsed)
        for idx, pb in enumerate(source_blocks[: self._limits.max_blocks]):
            block = self._to_block(pb, checksum=parsed.checksum_sha256, sequence_fallback=idx)
            blocks.append(block)
            prov = ProvenanceRecord(
                provenance_id=make_provenance_id(
                    checksum_sha256=parsed.checksum_sha256,
                    kind="block",
                    page_number=block.page_number,
                    subject_id=block.block_id,
                ),
                document_id=parsed.document_id,
                source_checksum_sha256=parsed.checksum_sha256,
                source_page=block.page_number,
                bounding_box=block.bounding_box,
                extraction_method=block.extraction_method.value,
                parser_or_engine=block.parser_or_engine,
                parser_version=parsed.parser_version,
                confidence=block.confidence,
                processing_run_id=context.processing_run_id,
                related_block_id=block.block_id,
            )
            block.provenance = prov
            if block.extraction_method in {
                ExtractionMethod.OCR_PADDLE,
                ExtractionMethod.OCR_TESSERACT,
            }:
                ocr_provenance.append(prov)
            else:
                provenance.append(prov)

        meta = CanonicalMetadata(
            page_count=len(pages),
            source_uri=context.request.source_uri,
            media_type="application/pdf",
            title=parsed.metadata.get("title"),
            author=parsed.metadata.get("author"),
            extra={k: v for k, v in parsed.metadata.items() if k not in {"title", "author"}},
        )

        return CanonicalDocument(
            document_id=parsed.document_id,
            source_checksum_sha256=parsed.checksum_sha256,
            contract_version=context.request.contract_version,
            parser_policy_version=context.request.parser_policy_version,
            processing_run_id=context.processing_run_id,
            correlation_id=context.request.correlation_id,
            metadata=meta,
            pages=pages,
            blocks=blocks,
            visual_assets=assets[: self._limits.max_visual_assets],
            parser_provenance=provenance,
            ocr_provenance=ocr_provenance,
            processing_attempts=list(parsed.attempts) + list(context.attempts),
            primary_parser=parsed.parser_name if parsed.parser_name != ParserName.NONE else ParserName.NONE,
            ocr_page_numbers=sorted({p.page_number for p in parsed.pages if p.ocr_engine is not None}),
            idempotency_key=context.idempotency_key or "",
            execution_version=context.execution_version,
        )

    def _to_block(self, pb: ParsedBlock, *, checksum: str, sequence_fallback: int) -> DocumentBlock:
        btype = _BLOCK_MAP.get(pb.block_type, BlockType.UNKNOWN)
        seq = pb.sequence if pb.sequence is not None else sequence_fallback
        text = pb.text[: self._limits.max_text_chars_per_block]
        block_id = make_block_id(
            checksum_sha256=checksum,
            page_number=pb.page_number,
            sequence=seq,
            block_type=btype.value,
        )
        return DocumentBlock(
            block_id=block_id,
            page_number=pb.page_number,
            sequence=seq,
            block_type=btype,
            text=text,
            bounding_box=pb.bounding_box,
            confidence=pb.confidence,
            extraction_method=pb.extraction_method,
            parser_or_engine=pb.parser_or_engine,
            source_asset_id=pb.metadata.get("source_asset_id"),
        )

    def _blocks_from_pages(self, parsed: ParsedDocument) -> list[ParsedBlock]:
        blocks: list[ParsedBlock] = []
        for page in parsed.pages:
            if page.blocks:
                blocks.extend(page.blocks)
                continue
            if page.text.strip():
                method = ExtractionMethod.NATIVE_TEXT
                engine = parsed.parser_name.value
                if page.ocr_engine is not None:
                    method = (
                        ExtractionMethod.OCR_PADDLE
                        if page.ocr_engine.value == "paddleocr"
                        else ExtractionMethod.OCR_TESSERACT
                    )
                    engine = page.ocr_engine.value
                blocks.append(
                    ParsedBlock(
                        page_number=page.page_number,
                        sequence=0,
                        block_type=BlockType.PARAGRAPH.value,
                        text=page.text,
                        confidence=page.confidence,
                        extraction_method=method,
                        parser_or_engine=engine,
                    )
                )
        return blocks
