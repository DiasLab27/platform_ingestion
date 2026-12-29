"""Ingest every PDF waiting in the document root and send it to the review workflow.

    <AGENTIC_DOCUMENT_ROOT>/incoming/<tenant>/<name>.pdf  ->  document "<tenant>.<name>"

Made for a scheduled or manually started job. It can be run again at any time: files that
did not change are neither parsed nor sent twice, and files that failed are tried again.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import re
import sys
from dataclasses import dataclass

from agentic_layer.config import Settings
from agentic_layer.events.publisher import EventDeliveryError
from agentic_layer.persistence.database import Database
from agentic_layer.persistence.migrate import SchemaError
from agentic_layer.production import UnsafeSettingsError
from data_platform.handoff import require_safe_ingestion, send_canonicalized
from pdf_ingestion.adapters.security import ClamdMalwareScanner
from pdf_ingestion.adapters.storage import ArtifactRoot
from pdf_ingestion.application.services.pdf_ingestion_processor import PdfIngestionProcessor
from pdf_ingestion.config.settings import IngestionSettings, load_settings
from pdf_ingestion.domain.enums.codes import ProcessingStatus
from pdf_ingestion.domain.exceptions.taxonomy import TransientInfrastructureError
from pdf_ingestion.domain.models.request import PdfIngestionRequest
from pdf_ingestion.factory import build_malware_scanner, build_processor

INBOX = "incoming"
_ACCEPTED = {ProcessingStatus.ACCEPTED, ProcessingStatus.ACCEPTED_WITH_WARNINGS}
# The tenant has no dot, so "<tenant>.<name>" cannot mean two different files.
_WAITING = re.compile(
    rf"{INBOX}/(?P<tenant>[a-z0-9][a-z0-9-]{{0,62}})"
    r"/(?P<name>[A-Za-z0-9][A-Za-z0-9._-]{0,127})\.pdf",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class WaitingPdf:
    key: str
    tenant: str
    document_id: str


def find_waiting(root: ArtifactRoot) -> tuple[list[WaitingPdf], list[str]]:
    """The PDFs to ingest, and the files whose name does not say what to do with them."""
    waiting: dict[str, WaitingPdf] = {}
    unusable: list[str] = []
    for key in root.keys(INBOX):
        match = _WAITING.fullmatch(key)
        if match is None or match["tenant"] != match["tenant"].lower():
            unusable.append(f"{key}: expected {INBOX}/<tenant>/<name>.pdf, see the README")
            continue
        # Lower case, so that two spellings of a name cannot become two documents.
        document_id = f"{match['tenant']}.{match['name'].lower()}"
        if document_id in waiting:
            unusable.append(f"{key}: same document ID as {waiting[document_id].key}")
            continue
        waiting[document_id] = WaitingPdf(key, match["tenant"], document_id)
    return list(waiting.values()), unusable


def ingest_one(
    pdf: WaitingPdf, *, root: ArtifactRoot, processor: PdfIngestionProcessor,
    ingestion: IngestionSettings, settings: Settings,
) -> str | None:
    """Ingest and hand off one file. Returns what went wrong, or None."""
    source_uri = root.location(pdf.key)
    result = processor.process(
        PdfIngestionRequest(
            document_id=pdf.document_id,
            source_uri=source_uri,
            contract_version=ingestion.contract_version,
            parser_policy_version=ingestion.parser_policy_version,
        )
    )
    if result.status not in _ACCEPTED or result.canonical_document_location is None:
        reason = result.error_code.value if result.error_code else "no error code"
        return f"{result.status.value} ({reason})"
    try:
        asyncio.run(
            send_canonicalized(
                result.canonical_document_location,
                source_uri=source_uri,
                tenant_id=pdf.tenant,
                settings=settings,
            )
        )
    except Exception as exc:  # noqa: BLE001 - the other files must still be processed
        # Database errors can quote document data, so only the type is shown.
        detail = str(exc) if isinstance(exc, EventDeliveryError) else type(exc).__name__
        return f"ingested, but not sent to the workflow: {detail}"
    print(
        f"OK      {pdf.key} -> {pdf.document_id} "
        f"({result.page_count} pages, {'unchanged' if result.idempotent_replay else 'ingested'})",
        flush=True,
    )
    return None


def ingest_waiting(settings: Settings, ingestion: IngestionSettings) -> int:
    require_safe_ingestion(ingestion, settings)
    # Sources and results share one root, which is also where the API reads documents.
    ingestion.output_dir = settings.document_root
    ingestion.output_storage_options = settings.storage_options
    ingestion.fsspec_storage_options = settings.storage_options

    asyncio.run(_verify_database(settings))  # before spending minutes on parsing
    root = ArtifactRoot(settings.document_root, storage_options=settings.storage_options)
    waiting, unusable = find_waiting(root)
    for problem in unusable:
        print(f"SKIPPED {problem}", flush=True)

    failed = 0
    if waiting:
        processor = build_processor(ingestion)
        for pdf in waiting:
            problem = ingest_one(
                pdf, root=root, processor=processor, ingestion=ingestion, settings=settings
            )
            if problem:
                failed += 1
                print(f"FAILED  {pdf.key}: {problem}", flush=True)
    print(f"{len(waiting) - failed} succeeded, {failed} failed, {len(unusable)} skipped")
    return 1 if failed or unusable else 0


async def _verify_database(settings: Settings) -> None:
    database = Database(settings.database_url)
    try:
        await database.verify_schema()
    finally:
        await database.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=f"Ingest <AGENTIC_DOCUMENT_ROOT>/{INBOX}/<tenant>/<name>.pdf "
        "and send each document to the review workflow"
    )
    parser.add_argument(
        "--scanner-timeout",
        type=float,
        default=300.0,
        metavar="SECONDS",
        help="how long to wait for the malware scanner to start (default: %(default)s)",
    )
    parser.add_argument(
        "--stop-scanner",
        action="store_true",
        help="shut clamd down at the end; for a job that runs its own clamd container, "
        "which would otherwise keep the job running",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO)
    logging.getLogger("azure").setLevel(logging.WARNING)  # logs every request at INFO

    ingestion = load_settings()
    scanner = build_malware_scanner(ingestion)
    clamd = scanner if isinstance(scanner, ClamdMalwareScanner) else None
    try:
        if clamd:
            clamd.wait_until_ready(args.scanner_timeout)
        return ingest_waiting(Settings(), ingestion)
    except (UnsafeSettingsError, SchemaError, TransientInfrastructureError) as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        if clamd and args.stop_scanner:
            clamd.shut_down()


if __name__ == "__main__":
    sys.exit(main())
