"""Minimal example: ingest a local PDF outside Dagster."""

from pathlib import Path

from pdf_ingestion.domain.models.request import PdfIngestionRequest
from pdf_ingestion.factory import build_processor


def main() -> None:
    pdf = Path(__file__).parent / "sample_report.pdf"
    if not pdf.exists():
        raise SystemExit(f"PDF not found: {pdf}")

    processor = build_processor()
    result = processor.process(
        PdfIngestionRequest(
            document_id="example-001",
            source_uri=str(pdf.resolve()),
            contract_version="1.0.0",
            parser_policy_version="1.0.0",
        )
    )
    print(result.status.value, result.quality_outcome)
    print("canonical:", result.canonical_document_location)
    print("markdown:", result.markdown_location)


if __name__ == "__main__":
    main()
