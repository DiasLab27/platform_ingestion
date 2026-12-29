"""Orchestrate ingestion then intelligence as one beginner-visible pipeline."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agentic_layer.config import Settings
from agentic_layer.dagster_handoff.emitter import build_canonicalized_event
from agentic_layer.events.keys import make_review_id, make_run_id
from agentic_layer.events.publisher import InMemoryEventPublisher
from agentic_layer.observability.tracing import span
from agentic_layer.tools.document_store import read_canonical
from agentic_layer.workflow.container import build_container
from agentic_layer.workflow.steps import LocalStepRunner
from pdf_ingestion.adapters.storage import ArtifactRoot, FsspecCanonicalDocumentStore
from pdf_ingestion.adapters.storage.artifact_root import is_remote, location_uri
from pdf_ingestion.config.settings import IngestionSettings, load_settings
from pdf_ingestion.domain.enums.engines import OcrPolicy
from pdf_ingestion.domain.models.request import PdfIngestionRequest
from pdf_ingestion.factory import build_processor

WIDTH = 72


@dataclass(slots=True)
class PipelineOptions:
    pdf: str
    document_id: str
    tenant: str
    output_dir: str
    config: Path | None
    force_reprocess: bool
    skip_ingest: bool
    database_url: str | None
    llm_provider: str | None
    otel_enabled: bool | None
    review_decision: str
    reviewer_id: str
    human_edits: str | None


def _header(step: str, title: str) -> None:
    print(f"\n{'=' * WIDTH}")
    print(f"{step}  {title}")
    print("=" * WIDTH)


def _why(text: str) -> None:
    print(f"\nWhy this step exists\n  {text}")


def _mask(url: str) -> str:
    if "://" not in url or "@" not in url:
        return url
    scheme, rest = url.split("://", 1)
    credentials, host = rest.rsplit("@", 1)
    return f"{scheme}://{credentials.split(':', 1)[0]}:***@{host}"


def _find_canonical(root: ArtifactRoot, document_id: str) -> str:
    location = FsspecCanonicalDocumentStore(root).latest_location(document_id)
    if location is None:
        raise SystemExit(
            f"No canonical document for {document_id!r} in {root.location('canonical')}. "
            "Run without --skip-ingest first."
        )
    return location


def _ingest(options: PipelineOptions, settings: IngestionSettings) -> dict[str, Any]:
    if not is_remote(options.pdf) and not Path(options.pdf).exists():
        raise SystemExit(f"PDF not found: {options.pdf}")

    processor = build_processor(settings)
    request = PdfIngestionRequest(
        document_id=options.document_id,
        source_uri=str(options.pdf),
        contract_version=settings.contract_version,
        parser_policy_version=settings.parser_policy_version,
        force_reprocess=options.force_reprocess,
        ocr_policy=OcrPolicy.AUTO,
    )
    result = processor.process(request)
    return result.dagster_metadata()


async def run_platform(options: PipelineOptions) -> int:
    _header("STEP 0 of 6", "What this application is about to do")
    print(
        """
  A PDF is not a database. This platform turns one PDF into:
    1. a faithful machine-readable copy  (CanonicalDocument)
    2. human-readable projections        (Markdown, CSV tables, cropped images)
    3. an AI judgement of what it is     (type, metadata, quality, PII, topics)
    4. a policy decision                 (auto-approve, review, or reprocess)
    5. a durable row in PostgreSQL       (approved document intelligence)

  Half A (ingestion) is deterministic: same PDF → same output.
  Half B (intelligence) is AI-assisted: the model proposes, policy decides.
"""
    )
    print(f"  PDF          : {options.pdf}")
    print(f"  document_id  : {options.document_id}")
    print(f"  tenant       : {options.tenant}")
    print(f"  output_dir   : {options.output_dir}")

    _header("STEP 1 of 6", "Ingest the PDF (deterministic)")
    _why(
        "Parsing, OCR, reading order and table extraction must be repeatable. "
        "We never let an LLM invent the source of truth."
    )
    ingestion_settings = load_settings(
        options.config if options.config and options.config.exists() else None
    )
    ingestion_settings.output_dir = options.output_dir
    if options.skip_ingest:
        print("\n  --skip-ingest: reusing a previously written canonical document.")
        ingest_meta: dict[str, Any] | None = None
    else:
        print("\n  Running pdf_ingestion (Docling first, PyMuPDF fallback, selective OCR)…")
        ingest_meta = _ingest(options, ingestion_settings)
        print("\n  Ingestion result")
        for key, value in ingest_meta.items():
            print(f"    {key:<28} {value}")
        if ingest_meta.get("status") not in {"accepted", "accepted_with_warnings"}:
            print("\n  Ingestion did not accept the document. Stopping before the AI layer.")
            return 1

    storage_options = ingestion_settings.output_storage_options
    root = ArtifactRoot(options.output_dir, storage_options=storage_options)
    canonical_location = _find_canonical(root, options.document_id)
    canonical = read_canonical(
        canonical_location, root=root.root, storage_options=storage_options
    )

    _header("STEP 2 of 6", "Inspect the stored projections")
    _why(
        "Markdown, CSV tables and cropped PNGs are views of the canonical JSON. "
        "They exist so people and later tools can read the document without the PDF."
    )
    print(f"\n  canonical : {canonical_location}")
    print(f"  markdown  : {root.location(f'markdown/{options.document_id}.md')}")
    print(f"  tables    : {root.location(f'tables/{options.document_id}')}")
    print(f"  assets    : {root.location('assets')}")
    if ingest_meta:
        print(f"  pages     : {ingest_meta.get('page_count')}")
        print(f"  parser    : {ingest_meta.get('parser_used')}")
        print(f"  tables    : {ingest_meta.get('table_csv_count')} CSV files")
        print(f"  assets    : {ingest_meta.get('visual_asset_count')} cropped images")

    overrides: dict[str, Any] = {
        "environment": "local",
        "document_root": root.location("canonical"),
        "storage_options": storage_options,
    }
    if options.database_url:
        overrides["database_url"] = options.database_url
    if options.llm_provider:
        overrides["llm_provider"] = options.llm_provider
    if options.otel_enabled is not None:
        overrides["otel_enabled"] = options.otel_enabled
    settings = Settings(**overrides)

    _header("STEP 3 of 6", "Handoff: emit document.canonicalized")
    _why(
        "The intelligence layer never reopens the PDF. It receives an event with "
        "ids, URIs, checksum and page count — references, not the document body."
    )
    print(f"\n  database     : {_mask(settings.database_url)}")
    print(f"  llm provider : {settings.llm_provider}")
    if settings.otel_enabled:
        print(f"  Phoenix      : ON  → http://localhost:6006  (project {settings.otel_service_name})")
        print("                 Start Phoenix first: python -m phoenix.server.main serve")
    else:
        print("  Phoenix      : OFF — nothing will appear at http://localhost:6006")
        print("                 Re-run with:  platform-run --skip-ingest --otel")
        print("                 (and keep `python -m phoenix.server.main serve` running)")

    event = build_canonicalized_event(
        canonical=canonical,
        tenant_id=options.tenant,
        canonical_uri=location_uri(canonical_location),
        source_uri=location_uri(options.pdf),
    )
    if settings.otel_enabled:
        # A completed run short-circuits before LangGraph, so Phoenix would stay empty.
        fresh_key = hashlib.sha256(
            f"{event.idempotency_key}:{time.time()}:{uuid.uuid4().hex}".encode()
        ).hexdigest()
        event = event.model_copy(
            update={
                "idempotency_key": fresh_key,
                "run_id": make_run_id(idempotency_key=fresh_key),
            }
        )
    print(f"  document_id  : {event.document_id}")
    print(f"  run_id       : {event.run_id}")
    print(f"  pages        : {event.page_count}")
    print(f"  quality hint : {event.deterministic_quality_score}")

    transport = InMemoryEventPublisher()
    async with build_container(settings=settings, transport=transport) as container:
        first = await container.publisher.publish(
            event, idempotency_key=event.idempotency_key
        )
        second = await container.publisher.publish(
            event, idempotency_key=event.idempotency_key
        )
        print(f"  emitted      : {first}  (duplicate suppressed: {not second})")
        print("  Inngest      : this command does NOT send to Inngest (in-memory steps).")
        print("                 To invoke agentic-pipeline in the UI:")
        print("                   platform-inngest-send --fresh")
        print("                 then open http://localhost:8288 → Runs")

        with span("platform.run", document_id=event.document_id, pages=event.page_count):
            review_id_hint = f"document.review.completed:{make_review_id(run_id=event.run_id)}"
        inbox: dict[str, Any] = {}
        if options.review_decision:
            inbox[review_id_hint] = {
                "decision": options.review_decision,
                "reviewer_id": options.reviewer_id,
                "human_edits": json.loads(options.human_edits) if options.human_edits else {},
                "notes": "local platform demo decision",
            }
        step = LocalStepRunner(publisher=transport, inbox=inbox)

        _header("STEP 4 of 6", "Agentic intelligence (LangGraph, bounded)")
        _why(
            "Agents classify, extract metadata, score quality, scan for PII and enrich. "
            "Each node is schema-validated. Loops are hard-capped. Tools are a closed set."
        )
        outcome = await container.workflow.execute(event, step)
        print("\n  Durable workflow steps")
        for name in step.executed_steps:
            print(f"    - {name}")

        stored = await container.results.latest_for_run(event.run_id)
        if stored is not None:
            payload = stored.result
            print("\n  What the graph concluded")
            print(
                f"    document_type : {payload['classification']['document_type']} "
                f"(confidence {payload['classification']['confidence']})"
            )
            print(f"    title         : {payload['metadata']['title']}")
            print(
                f"    quality       : {payload['quality']['score']} "
                f"-> {payload['quality']['recommendation']}"
            )
            print(
                f"    compliance    : {payload['compliance']['disposition']} "
                f"(risk {payload['compliance']['risk_score']}, "
                f"{len(payload['compliance']['findings'])} findings)"
            )
            print(f"    topics        : {payload['enrichment']['topics'][:6]}")
            print(
                f"    tokens        : {payload['token_usage']['total_tokens']} "
                f"across {payload['token_usage']['llm_calls']} calls"
            )

        _header("STEP 5 of 6", "Review policy decides (not the model)")
        _why(
            "Raw model confidence is evidence, never a verdict. Deterministic thresholds "
            "choose AUTO_APPROVE, HUMAN_REVIEW, QUARANTINE or REPROCESS."
        )
        print(f"\n  status        : {outcome.status}")
        print(f"  disposition   : {outcome.disposition}")
        print(f"  risk_score    : {outcome.risk_score}")
        print(f"  review_id     : {outcome.review_id}")
        print(f"  intelligence  : {outcome.intelligence_id}")
        if outcome.review_reasons:
            print("  review reasons:")
            for reason in outcome.review_reasons:
                print(f"    - {reason}")
        print("  events emitted:")
        for name in transport.names():
            print(f"    - {name}")

        approved = list(transport.of("document.approved"))
        if approved:
            _header("STEP 6 of 6", "Downstream consumers")
            _why(
                "Indexing, catalog sync, lakehouse write and notifications each own their "
                "own retries. A catalog outage cannot undo a successful approval."
            )
            event_approved = approved[0]
            print()
            for consumer in (
                container.vector_indexer,
                container.catalog_sync,
                container.delta_writer,
                container.notifier,
            ):
                response = await consumer.handle(event_approved)  # type: ignore[arg-type]
                print(f"    {consumer.name:<16} {response}")

        print("\n  Tool calls (audit log)")
        counts: dict[str, int] = {}
        for record in container.graph_deps.toolbox.audit_log.records:
            counts[record.tool] = counts.get(record.tool, 0) + 1
        for tool, count in sorted(counts.items()):
            print(f"    {tool:<24} {count}")

    print(f"\n{'=' * WIDTH}")
    print("DONE  The document is now in PostgreSQL.")
    print("=" * WIDTH)
    print(
        f"""
  Look at the files:
    {canonical_location}
    {root.location(f'markdown/{options.document_id}.md')}
    {root.location(f'tables/{options.document_id}')}

  Look at the database (adjust the port if you use option A on 5432):
    ./scripts/pg.sh psql

    SELECT document_id, status, page_count FROM document_processing_runs;
    SELECT result->'classification'->>'document_type' AS type,
           risk_score, recommended_disposition
    FROM agent_results;
    SELECT document_type, approval_mode, approved_by
    FROM approved_document_intelligence;
"""
    )
    return 0
