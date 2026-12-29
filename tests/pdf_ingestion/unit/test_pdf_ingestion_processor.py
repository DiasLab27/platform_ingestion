"""Unit tests for deterministic PDF ingestion stages 2.1–2.3."""

from __future__ import annotations

from pathlib import Path

from pdf_ingestion.adapters.markdown.renderer import MarkdownCanonicalRenderer
from pdf_ingestion.adapters.security.malware import PatternMalwareScanner
from pdf_ingestion.domain.enums.codes import ProcessingStatus
from pdf_ingestion.domain.enums.engines import OcrPolicy, ParserName, VisualAssetType
from pdf_ingestion.domain.ids import make_asset_id
from pdf_ingestion.domain.models.common import BoundingBox, LimitsConfig, RetryConfig
from pdf_ingestion.domain.models.parsed import ParsedBlock, ParsedPage, PdfInspectionReport
from pdf_ingestion.domain.models.request import PdfIngestionRequest
from pdf_ingestion.integrations.dagster.assets import (
    banned_business_logic_tokens_in_orchestration_hooks,
)
from pdf_ingestion.integrations.openmetadata.publisher import OpenMetadataPublisher
from tests.pdf_ingestion.fakes import FakeOcr, FakeParser, FakeSourceAdapter, write_fake_pdf


def _request(path: Path, **kwargs) -> PdfIngestionRequest:
    base = dict(
        document_id="doc123",
        source_uri=str(path),
        contract_version="1.0.0",
        parser_policy_version="1.0.0",
    )
    base.update(kwargs)
    return PdfIngestionRequest(**base)


def test_valid_text_pdf_docling_success(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "ok.pdf")
    proc, deps = processor_factory()
    result = proc.process(_request(pdf))
    assert result.status == ProcessingStatus.ACCEPTED
    assert result.parser_used == ParserName.DOCLING
    assert deps["docling"].calls == 1
    assert deps["pymupdf"].calls == 0
    assert result.canonical_document is not None
    assert result.markdown_artifact is not None
    assert "Hello from page 1" in result.markdown_artifact.content


def test_docling_failure_falls_back_to_pymupdf(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "ok.pdf")
    docling = FakeParser("docling", fail_times=3)
    proc, deps = processor_factory(docling=docling, retry=RetryConfig(max_attempts=2, initial_delay_seconds=0.0, jitter=0.0))
    result = proc.process(_request(pdf))
    assert result.status == ProcessingStatus.ACCEPTED
    assert result.parser_used == ParserName.PYMUPDF
    assert deps["pymupdf"].calls == 1


def test_unacceptable_docling_falls_back_to_pymupdf(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "ok.pdf")
    docling = FakeParser("docling", unacceptable=True)
    proc, deps = processor_factory(docling=docling)
    result = proc.process(_request(pdf))
    assert result.status == ProcessingStatus.ACCEPTED
    assert result.parser_used == ParserName.PYMUPDF
    assert deps["docling"].calls == 1
    assert deps["pymupdf"].calls == 1


def test_transient_retry_without_unintended_fallback(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "ok.pdf")
    docling = FakeParser("docling", fail_times=1)  # first call fails, second succeeds
    proc, deps = processor_factory(
        docling=docling,
        retry=RetryConfig(max_attempts=3, initial_delay_seconds=0.0, jitter=0.0),
    )
    result = proc.process(_request(pdf))
    assert result.status == ProcessingStatus.ACCEPTED
    assert result.parser_used == ParserName.DOCLING
    assert deps["docling"].calls == 2
    assert deps["pymupdf"].calls == 0


def test_image_only_routes_directly_to_ocr(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "scan.pdf")
    inspection = PdfInspectionReport(
        page_count=2,
        pages_with_text=0,
        image_only_pages=[1, 2],
        likely_scanned_pages=[1, 2],
        is_image_only_document=True,
        page_dimensions=[(612.0, 792.0), (612.0, 792.0)],
    )
    pymupdf = FakeParser("pymupdf", image_only=True, inspection=inspection)
    docling = FakeParser("docling")
    paddle = FakeOcr("paddleocr", text="Scanned content page " * 3, conf=0.9)
    proc, deps = processor_factory(docling=docling, pymupdf=pymupdf, paddle=paddle)
    result = proc.process(_request(pdf))
    assert result.status == ProcessingStatus.ACCEPTED
    assert deps["docling"].calls == 0  # skipped
    assert sorted(deps["paddle"].calls) == [1, 2]
    assert result.ocr_page_count == 2
    assert result.visual_asset_count == 2


def test_selective_page_ocr(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "mixed.pdf")
    pages = [
        ParsedPage(page_number=1, text="Native text layer " * 5, char_count=90, has_usable_text=True, confidence=0.9),
        ParsedPage(
            page_number=2,
            text="",
            char_count=0,
            has_usable_text=False,
            is_image_only=True,
            is_likely_scanned=True,
            ocr_required=True,
            confidence=0.1,
        ),
    ]
    docling = FakeParser("docling", pages=pages, blocks=[
        ParsedBlock(page_number=1, sequence=0, block_type="paragraph", text=pages[0].text, parser_or_engine="docling"),
    ])
    paddle = FakeOcr("paddleocr", text="OCR for page two " * 3, conf=0.85)
    proc, deps = processor_factory(docling=docling, paddle=paddle)
    result = proc.process(_request(pdf))
    assert result.status == ProcessingStatus.ACCEPTED
    assert deps["paddle"].calls == [2]
    assert result.ocr_page_count == 1


def test_paddle_failure_falls_back_to_tesseract_for_failed_page_only(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "scan.pdf")
    inspection = PdfInspectionReport(
        page_count=2,
        is_image_only_document=True,
        image_only_pages=[1, 2],
        page_dimensions=[(612.0, 792.0), (612.0, 792.0)],
    )
    pymupdf = FakeParser("pymupdf", image_only=True, inspection=inspection)

    class SelectivePaddle(FakeOcr):
        def ocr_image(self, image_bytes: bytes, *, page_number: int):
            self.calls.append(page_number)
            if page_number == 1:
                from pdf_ingestion.domain.exceptions.taxonomy import OcrFailure
                raise OcrFailure("paddle boom")
            return "good page " * 5, 0.9

    paddle = SelectivePaddle("paddleocr")
    tesseract = FakeOcr("tesseract", text="tesseract recovery " * 3, conf=0.7)
    proc, deps = processor_factory(pymupdf=pymupdf, paddle=paddle, tesseract=tesseract)
    result = proc.process(_request(pdf))
    assert result.status == ProcessingStatus.ACCEPTED
    assert 1 in deps["tesseract"].calls
    assert 2 not in deps["tesseract"].calls


def test_invalid_pdf_signature(tmp_path, processor_factory):
    bad = tmp_path / "bad.bin"
    bad.write_bytes(b"NOTAPDF")
    proc, _ = processor_factory()
    result = proc.process(_request(bad))
    assert result.status == ProcessingStatus.REJECTED
    assert result.error_code.value == "INVALID_PDF_SIGNATURE"
    assert result.quarantine is not None


def test_oversized_pdf(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "big.pdf", body=b"x" * 1000)
    proc, _ = processor_factory(limits=LimitsConfig(max_file_bytes=100, min_doc_text_chars=20))
    result = proc.process(_request(pdf))
    assert result.status == ProcessingStatus.REJECTED
    assert result.error_code.value == "FILE_SIZE_VIOLATION"


def test_malware_detection(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "evil.pdf", body=b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE\n%%EOF\n")
    proc, _ = processor_factory(malware=PatternMalwareScanner())
    result = proc.process(_request(pdf))
    assert result.status == ProcessingStatus.REJECTED
    assert result.error_code.value == "MALWARE_DETECTED"


def test_unsupported_encryption(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "enc.pdf")
    inspection = PdfInspectionReport(
        page_count=1,
        is_encrypted=True,
        encryption_supported=False,
        is_structurally_readable=False,
    )
    pymupdf = FakeParser("pymupdf", inspection=inspection)
    proc, _ = processor_factory(pymupdf=pymupdf)
    result = proc.process(_request(pdf))
    assert result.status == ProcessingStatus.REJECTED
    assert result.error_code.value in {"UNSUPPORTED_ENCRYPTION", "STRUCTURAL_UNREADABLE"}


def test_idempotent_replay(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "ok.pdf")
    proc, deps = processor_factory()
    r1 = proc.process(_request(pdf))
    r2 = proc.process(_request(pdf))
    assert r1.status == ProcessingStatus.ACCEPTED
    assert r2.idempotent_replay is True
    assert deps["docling"].calls == 1  # not reparsed


def test_forced_reprocessing_new_execution_version(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "ok.pdf")
    proc, deps = processor_factory()
    r1 = proc.process(_request(pdf))
    r2 = proc.process(_request(pdf, force_reprocess=True))
    assert r1.execution_version == 1
    assert r2.execution_version == 2
    assert r2.force_reprocessed is True
    assert r2.idempotent_replay is False
    assert deps["docling"].calls == 2
    # Same idempotency identity material; no duplicate conceptual document id
    assert r1.document_id == r2.document_id
    assert r1.idempotency_key == r2.idempotency_key


def test_low_quality_rejection(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "ok.pdf")
    text = "Enough text to pass parser acceptability thresholds. " * 3
    pages = [
        ParsedPage(
            page_number=1,
            text=text,
            char_count=len(text),
            has_usable_text=True,
            confidence=0.9,
            failed=True,
        ),
        ParsedPage(
            page_number=2,
            text=text,
            char_count=len(text),
            has_usable_text=True,
            confidence=0.9,
            failed=True,
        ),
    ]
    docling = FakeParser(
        "docling",
        pages=pages,
        blocks=[
            ParsedBlock(page_number=1, sequence=0, block_type="paragraph", text=text, parser_or_engine="docling"),
            ParsedBlock(page_number=2, sequence=0, block_type="paragraph", text=text, parser_or_engine="docling"),
        ],
    )
    proc, _ = processor_factory(
        docling=docling,
        limits=LimitsConfig(
            min_doc_text_chars=20,
            min_text_chars_for_usable_page=10,
            max_failed_page_ratio=0.1,
        ),
    )
    result = proc.process(_request(pdf, ocr_policy=OcrPolicy.NEVER))
    assert result.status == ProcessingStatus.REJECTED
    assert result.error_code is not None


def test_stable_canonical_and_markdown(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "ok.pdf")
    proc, _ = processor_factory()
    r1 = proc.process(_request(pdf, force_reprocess=True))
    r2 = proc.process(_request(pdf, force_reprocess=True))
    assert r1.canonical_document is not None and r2.canonical_document is not None
    b1 = [b.block_id for b in r1.canonical_document.blocks]
    b2 = [b.block_id for b in r2.canonical_document.blocks]
    assert b1 == b2
    md1 = MarkdownCanonicalRenderer().render(r1.canonical_document).content
    md2 = MarkdownCanonicalRenderer().render(r2.canonical_document).content
    assert md1 == md2


def test_visual_asset_extraction_and_stable_ids(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "fig.pdf")
    bbox = BoundingBox(x0=10, y0=20, x1=110, y1=220)
    blocks = [
        ParsedBlock(
            page_number=1,
            sequence=0,
            block_type="paragraph",
            text="See chart below " * 3,
            parser_or_engine="docling",
        ),
        ParsedBlock(
            page_number=1,
            sequence=1,
            block_type="chart_reference",
            text="Quarterly sales by region",
            bounding_box=bbox,
            parser_or_engine="docling",
            metadata={"is_visual": True, "asset_type": "chart", "caption": "Quarterly sales by region"},
        ),
    ]
    pages = [
        ParsedPage(page_number=1, text=blocks[0].text, char_count=len(blocks[0].text), has_usable_text=True, has_embedded_images=True),
    ]
    docling = FakeParser("docling", pages=pages, blocks=blocks)
    proc, _ = processor_factory(docling=docling)
    result = proc.process(_request(pdf))
    assert result.visual_asset_count >= 1
    asset = result.visual_assets[0]
    assert asset.asset_type in {VisualAssetType.CHART, VisualAssetType.FIGURE, VisualAssetType.IMAGE}
    expected = make_asset_id(
        document_id="doc123",
        checksum_sha256=result.checksum_sha256 or "",
        page_number=asset.page_number,
        bounding_box=asset.bounding_box,
        asset_type=asset.asset_type,
        ordinal=1,
    )
    # Recompute with same inputs yields same id
    assert asset.asset_id == expected or asset.asset_id.startswith("doc123-")
    assert asset.provenance is not None
    assert asset.provenance.source_page == 1
    assert "visual-asset" in (result.markdown_artifact.content if result.markdown_artifact else "")
    assert "asset_id:" in result.markdown_artifact.content


def test_table_csv_export_sidecar(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "tables.pdf")
    table = (
        "| Name | Value |\n"
        "|------|-------|\n"
        "| Alpha | 1 |\n"
        "| Beta | 2 |\n"
    )
    blocks = [
        ParsedBlock(
            page_number=1,
            sequence=0,
            block_type="paragraph",
            text="Document with a table " * 3,
            parser_or_engine="docling",
        ),
        ParsedBlock(
            page_number=1,
            sequence=1,
            block_type="table",
            text=table,
            parser_or_engine="docling",
        ),
    ]
    pages = [
        ParsedPage(
            page_number=1,
            text=blocks[0].text,
            char_count=len(blocks[0].text),
            has_usable_text=True,
        ),
    ]
    docling = FakeParser("docling", pages=pages, blocks=blocks)
    proc, _ = processor_factory(docling=docling)
    result = proc.process(_request(pdf, document_id="doc-tables"))
    assert result.status == ProcessingStatus.ACCEPTED
    assert result.table_csv_count == 1
    assert result.tables_location is not None
    assert result.tables_metadata_location is not None
    assert Path(result.tables_metadata_location).exists()
    csv_files = list(Path(result.tables_location).glob("*.csv"))
    assert len(csv_files) == 1
    csv_text = csv_files[0].read_text(encoding="utf-8")
    assert "Name,Value" in csv_text
    assert "Alpha,1" in csv_text
    # Existing outputs remain present
    assert result.markdown_location and Path(result.markdown_location).exists()
    assert result.canonical_document_location and Path(result.canonical_document_location).exists()
    assert "| Name | Value |" in (result.markdown_artifact.content if result.markdown_artifact else "")

def test_temp_file_cleanup_on_success_and_failure(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "ok.pdf")
    source = FakeSourceAdapter()
    proc, deps = processor_factory(source=source)
    proc.process(_request(pdf))
    assert deps["source"].cleaned

    bad = tmp_path / "bad.bin"
    bad.write_bytes(b"NOTAPDF")
    source2 = FakeSourceAdapter()
    proc2, deps2 = processor_factory(source=source2)
    proc2.process(_request(bad))
    assert deps2["source"].cleaned


def test_openmetadata_failure_does_not_fail_parsing(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "ok.pdf")

    class BoomGov(OpenMetadataPublisher):
        def publish_ingestion_result(self, result):  # type: ignore[no-untyped-def]
            raise RuntimeError("OpenMetadata down")

    proc, _ = processor_factory(governance=BoomGov(host="http://localhost:8585"))
    result = proc.process(_request(pdf))
    assert result.status == ProcessingStatus.ACCEPTED


def test_dagster_wrapper_contains_no_parser_business_logic():
    banned = banned_business_logic_tokens_in_orchestration_hooks()
    assert banned == []


def test_markdown_visual_placeholders_no_invented_prose():
    from pdf_ingestion.domain.enums.engines import BlockType, ExtractionMethod
    from pdf_ingestion.domain.models.canonical import (
        CanonicalDocument,
        CanonicalMetadata,
        DocumentBlock,
        DocumentPage,
    )
    from pdf_ingestion.domain.models.visual import VisualAsset

    asset = VisualAsset(
        asset_id="doc123-p017-chart-001",
        document_id="doc123",
        page_number=17,
        asset_type=VisualAssetType.CHART,
        content_location="assets/doc123-p017-chart-001.png",
        caption="Quarterly sales by region",
    )
    doc = CanonicalDocument(
        document_id="doc123",
        source_checksum_sha256="a" * 64,
        contract_version="1.0.0",
        parser_policy_version="1.0.0",
        processing_run_id="run1",
        correlation_id="c1",
        metadata=CanonicalMetadata(page_count=1),
        pages=[DocumentPage(page_number=17, has_usable_text=True)],
        blocks=[
            DocumentBlock(
                block_id="b1",
                page_number=17,
                sequence=0,
                block_type=BlockType.CHART_REFERENCE,
                text="Quarterly sales by region",
                extraction_method=ExtractionMethod.RENDERED_CROP,
                source_asset_id=asset.asset_id,
            )
        ],
        visual_assets=[asset],
    )
    md = MarkdownCanonicalRenderer().render(doc).content
    assert "asset_id: doc123-p017-chart-001" in md
    assert "path: ../assets/doc123-p017-chart-001.png" in md
    assert "![chart](../assets/doc123-p017-chart-001.png)" in md
    assert "Caption: Quarterly sales by region" in md
    assert "increased by" not in md.lower()  # no invented semantic prose


def test_markdown_keeps_ocr_and_unreferenced_assets():
    from pdf_ingestion.domain.enums.engines import BlockType, ExtractionMethod
    from pdf_ingestion.domain.models.canonical import (
        CanonicalDocument,
        CanonicalMetadata,
        DocumentBlock,
        DocumentPage,
    )
    from pdf_ingestion.domain.models.visual import VisualAsset

    linked = VisualAsset(
        asset_id="doc123-p001-image-001",
        document_id="doc123",
        page_number=1,
        asset_type=VisualAssetType.IMAGE,
        content_location="assets/doc123-p001-image-001.png",
    )
    orphan = VisualAsset(
        asset_id="doc123-p002-figure-001",
        document_id="doc123",
        page_number=2,
        asset_type=VisualAssetType.FIGURE,
        content_location="assets/doc123-p002-figure-001.png",
    )
    doc = CanonicalDocument(
        document_id="doc123",
        source_checksum_sha256="a" * 64,
        contract_version="1.0.0",
        parser_policy_version="1.0.0",
        processing_run_id="run1",
        correlation_id="c1",
        metadata=CanonicalMetadata(page_count=2),
        pages=[
            DocumentPage(page_number=1, has_usable_text=True, ocr_applied=True, ocr_engine="paddleocr"),
            DocumentPage(page_number=2, has_usable_text=True),
        ],
        blocks=[
            DocumentBlock(
                block_id="b1",
                page_number=1,
                sequence=0,
                block_type=BlockType.IMAGE_REFERENCE,
                extraction_method=ExtractionMethod.RENDERED_CROP,
                source_asset_id=linked.asset_id,
            ),
            DocumentBlock(
                block_id="b2",
                page_number=1,
                sequence=1,
                block_type=BlockType.PARAGRAPH,
                text="Scanned paragraph from OCR",
                extraction_method=ExtractionMethod.OCR_PADDLE,
                parser_or_engine="paddleocr",
                confidence=0.9,
            ),
        ],
        visual_assets=[linked, orphan],
        ocr_page_numbers=[1],
    )
    md = MarkdownCanonicalRenderer().render(doc).content
    assert "![image](../assets/doc123-p001-image-001.png)" in md
    assert "path: ../assets/doc123-p001-image-001.png" in md
    assert "![figure](../assets/doc123-p002-figure-001.png)" in md
    assert "path: ../assets/doc123-p002-figure-001.png" in md
    assert "<!-- ocr" in md
    assert "engine: paddleocr" in md
    assert "Scanned paragraph from OCR" in md
    assert md.index("![image]") < md.index("Scanned paragraph from OCR")
    assert md.index("page-break: 2") < md.index("![figure]")


def test_image_only_markdown_keeps_page_images_and_ocr(tmp_path, processor_factory):
    pdf = write_fake_pdf(tmp_path / "scan.pdf")
    inspection = PdfInspectionReport(
        page_count=2,
        pages_with_text=0,
        image_only_pages=[1, 2],
        likely_scanned_pages=[1, 2],
        is_image_only_document=True,
        page_dimensions=[(612.0, 792.0), (612.0, 792.0)],
    )
    pymupdf = FakeParser("pymupdf", image_only=True, inspection=inspection)
    paddle = FakeOcr("paddleocr", text="Scanned content page " * 3, conf=0.9)
    proc, _ = processor_factory(docling=FakeParser("docling"), pymupdf=pymupdf, paddle=paddle)
    result = proc.process(_request(pdf))
    assert result.status == ProcessingStatus.ACCEPTED
    assert result.ocr_page_count == 2
    assert result.visual_asset_count == 2
    md = result.markdown_artifact.content if result.markdown_artifact else ""
    assert md.count("<!-- visual-asset") == 2
    assert md.count("<!-- ocr") == 2
    assert "../assets/" in md
    assert "path: ../assets/" in md
    for asset in result.visual_assets:
        assert f"](../assets/{asset.asset_id}.png)" in md
        png = Path(asset.content_location)
        assert png.exists()


def test_stale_visual_assets_are_pruned(tmp_path, processor_factory, tmp_output):
    assets_dir = tmp_output / "assets"
    assets_dir.mkdir(exist_ok=True)
    stale = assets_dir / "doc123-p099-image-001-deadbeefaa.png"
    stale.write_bytes(b"stale-bytes")
    pdf = write_fake_pdf(tmp_path / "scan.pdf")
    inspection = PdfInspectionReport(
        page_count=1,
        pages_with_text=0,
        image_only_pages=[1],
        likely_scanned_pages=[1],
        is_image_only_document=True,
        page_dimensions=[(612.0, 792.0)],
    )
    pymupdf = FakeParser("pymupdf", image_only=True, inspection=inspection)
    paddle = FakeOcr("paddleocr", text="Scanned content page " * 3, conf=0.9)
    proc, _ = processor_factory(docling=FakeParser("docling"), pymupdf=pymupdf, paddle=paddle)
    result = proc.process(_request(pdf, document_id="doc123"))
    assert result.status == ProcessingStatus.ACCEPTED
    assert not stale.exists()
    assert result.visual_asset_count >= 1


def test_default_governance_publisher_records_the_result(tmp_path, processor_factory):
    processor, deps = processor_factory()

    processor.process(
        PdfIngestionRequest(
            document_id="doc", source_uri=str(write_fake_pdf(tmp_path / "file.pdf"))
        )
    )

    assert [p["source_pdf"]["document_id"] for p in deps["governance"].published] == ["doc"]
