"""Unit tests for table CSV projection."""

from __future__ import annotations

from pathlib import Path

from pdf_ingestion.adapters.storage import ArtifactRoot, FsspecTableCsvStore
from pdf_ingestion.application.services.table_csv_exporter import TableCsvExporter
from pdf_ingestion.domain.enums.engines import BlockType, ExtractionMethod
from pdf_ingestion.domain.models.canonical import (
    CanonicalDocument,
    CanonicalMetadata,
    DocumentBlock,
    DocumentPage,
)


def _canonical_with_table() -> CanonicalDocument:
    table = (
        "| Version | Date | Owner |\n"
        "|---------|------|-------|\n"
        "| V0.3 | 31/03/2026 | DSI |\n"
        "| V1.0 | 12/06/2026 | DSI |\n"
    )
    return CanonicalDocument(
        document_id="demo-tables",
        source_checksum_sha256="a" * 64,
        contract_version="1.0.0",
        parser_policy_version="1.0.0",
        processing_run_id="run1",
        correlation_id="c1",
        metadata=CanonicalMetadata(page_count=1),
        pages=[DocumentPage(page_number=1, has_usable_text=True)],
        blocks=[
            DocumentBlock(
                block_id="b-para",
                page_number=1,
                sequence=0,
                block_type=BlockType.PARAGRAPH,
                text="Intro text",
                extraction_method=ExtractionMethod.DOCLING,
            ),
            DocumentBlock(
                block_id="b-table",
                page_number=1,
                sequence=1,
                block_type=BlockType.TABLE,
                text=table,
                extraction_method=ExtractionMethod.DOCLING,
            ),
        ],
    )


def test_table_csv_exporter_parses_pipe_table():
    export = TableCsvExporter().export(_canonical_with_table())
    assert export.table_count == 1
    artifact = export.tables[0]
    assert artifact.page_number == 1
    assert artifact.column_count == 3
    assert artifact.row_count == 2
    assert artifact.headers == ["Version", "Date", "Owner"]
    assert "V0.3,31/03/2026,DSI" in artifact.csv_content.replace(" ", "")


def test_local_table_csv_store_writes_csv_and_metadata(tmp_path: Path):
    export = TableCsvExporter().export(_canonical_with_table())
    store = FsspecTableCsvStore(ArtifactRoot(tmp_path))
    saved = store.save(export)
    assert saved.tables_location is not None
    assert saved.metadata_location is not None
    csv_path = Path(saved.tables[0].content_location or "")
    assert csv_path.exists()
    content = csv_path.read_text(encoding="utf-8")
    assert "Version,Date,Owner" in content
    assert "V1.0,12/06/2026,DSI" in content
    meta = Path(saved.metadata_location)
    assert meta.exists()
    assert "table_count" in meta.read_text(encoding="utf-8")
