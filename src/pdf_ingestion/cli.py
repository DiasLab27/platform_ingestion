"""CLI entrypoint — callable outside Dagster."""

from __future__ import annotations

import argparse
import json
import logging
import sys

from pdf_ingestion.config.settings import load_settings
from pdf_ingestion.domain.enums.engines import OcrPolicy
from pdf_ingestion.domain.models.request import PdfIngestionRequest
from pdf_ingestion.factory import build_processor


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic PDF ingestion pipeline")
    parser.add_argument("--document-id", required=True)
    parser.add_argument("--source-uri", required=True)
    parser.add_argument("--config", default=None, help="Path to YAML config")
    parser.add_argument("--contract-version", default=None)
    parser.add_argument("--parser-policy-version", default=None)
    parser.add_argument("--force-reprocess", action="store_true")
    parser.add_argument(
        "--ocr-policy",
        choices=[p.value for p in OcrPolicy],
        default=OcrPolicy.AUTO.value,
    )
    parser.add_argument("--output-dir", default=None)
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO)

    settings = load_settings(args.config)
    if args.output_dir:
        settings.output_dir = type(settings.output_dir)(args.output_dir)

    processor = build_processor(settings)
    request = PdfIngestionRequest(
        document_id=args.document_id,
        source_uri=args.source_uri,
        contract_version=args.contract_version or settings.contract_version,
        parser_policy_version=args.parser_policy_version or settings.parser_policy_version,
        force_reprocess=args.force_reprocess,
        ocr_policy=OcrPolicy(args.ocr_policy),
    )
    result = processor.process(request)
    print(json.dumps(result.dagster_metadata(), indent=2))
    return 0 if result.status.value.startswith("accepted") else 1


if __name__ == "__main__":
    sys.exit(main())
