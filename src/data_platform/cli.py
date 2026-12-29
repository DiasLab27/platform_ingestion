"""One command that runs the whole platform, from PDF to approved intelligence."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from agentic_layer.persistence.migrate import SchemaError
from agentic_layer.production import refuse_demo_in_production
from agentic_layer.schemas.review import ReviewDecision
from data_platform.pipeline import PipelineOptions, run_platform
from pdf_ingestion.adapters.storage.artifact_root import resolve_location

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PDF = ROOT / "examples" / "sample_report.pdf"
DEFAULT_CONFIG = ROOT / "config" / "ingestion.yaml"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "End-to-end data platform: ingest a PDF, then run the agentic "
            "intelligence layer. Default example: a small synthetic report."
        )
    )
    parser.add_argument(
        "--pdf",
        default=str(DEFAULT_PDF),
        help="path or URI of the source PDF (default: bundled synthetic sample)",
    )
    parser.add_argument(
        "--document-id",
        default="sample-report",
        help="stable document identity used for outputs and database rows",
    )
    parser.add_argument("--tenant", default="acme")
    parser.add_argument(
        "--output-dir",
        default=str(ROOT / "output"),
        help="directory or object storage URI (s3://bucket/prefix) for the results",
    )
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), help="ingestion YAML config")
    parser.add_argument(
        "--force-reprocess",
        action="store_true",
        help="re-parse the PDF even if this document was ingested before",
    )
    parser.add_argument(
        "--skip-ingest",
        action="store_true",
        help="skip parsing and reuse an existing canonical JSON in --output-dir",
    )
    parser.add_argument("--database-url", help="override AGENTIC_DATABASE_URL")
    parser.add_argument("--llm-provider", choices=["stub", "openai"])
    parser.add_argument(
        "--review-decision",
        choices=[decision.value for decision in ReviewDecision],
        default=ReviewDecision.APPROVED.value,
        help="simulated reviewer decision if policy requires human review",
    )
    parser.add_argument("--reviewer-id", default="demo.reviewer")
    parser.add_argument("--human-edits", help="JSON object of reviewer edits")
    parser.add_argument(
        "--otel",
        action="store_true",
        help="send LangGraph traces to Phoenix at http://localhost:6006",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    refuse_demo_in_production("platform-run")

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(levelname)s %(name)s %(message)s",
    )
    if not args.verbose:
        for name in ("pdf_ingestion", "docling", "RapidOCR", "transformers", "torch"):
            logging.getLogger(name).setLevel(logging.ERROR)

    options = PipelineOptions(
        pdf=resolve_location(args.pdf),
        document_id=args.document_id,
        tenant=args.tenant,
        output_dir=resolve_location(args.output_dir),
        config=Path(args.config).expanduser().resolve() if args.config else None,
        force_reprocess=args.force_reprocess,
        skip_ingest=args.skip_ingest,
        database_url=args.database_url,
        llm_provider=args.llm_provider,
        otel_enabled=True if args.otel else None,
        review_decision=args.review_decision,
        reviewer_id=args.reviewer_id,
        human_edits=args.human_edits,
    )
    try:
        return asyncio.run(run_platform(options))
    except SchemaError as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    sys.exit(main())
