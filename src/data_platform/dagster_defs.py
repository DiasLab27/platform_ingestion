"""Dagster code location for the combined platform.

Dagster schedules and materializes assets. It does not parse PDFs itself — it
calls `PdfIngestionProcessor`, then emits `document.canonicalized` for Inngest.

Start the UI from the repository root:

    dagster dev -m data_platform.dagster_defs
    # open http://localhost:3000

Config uses ``config_schema`` (not ``dagster.Config``) so this module loads on
Python 3.12–3.14. Pythonic Config classes break when annotations are postponed.
"""

import asyncio
from pathlib import Path

from pdf_ingestion.adapters.storage.artifact_root import location_uri
from pdf_ingestion.config.settings import load_settings
from pdf_ingestion.domain.enums.engines import OcrPolicy
from pdf_ingestion.domain.models.request import PdfIngestionRequest
from pdf_ingestion.factory import build_processor

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_PDF = str(ROOT / "examples" / "sample_report.pdf")
DEFAULT_OUTPUT = str(ROOT / "output")

try:
    from dagster import (
        AssetCheckResult,
        AssetCheckSeverity,
        Definitions,
        Field,
        MetadataValue,
        asset,
        asset_check,
        define_asset_job,
    )
except ImportError as exc:  # pragma: no cover
    raise ImportError(
        "Dagster is not installed. Run: uv sync --extra dagster"
    ) from exc


INGEST_CONFIG_SCHEMA = {
    "document_id": Field(str, default_value="sample-report", description="Stable document id"),
    "source_uri": Field(str, default_value=EXAMPLE_PDF, description="Path or URI of the PDF"),
    "tenant_id": Field(str, default_value="acme"),
    "force_reprocess": Field(bool, default_value=False),
    "output_dir": Field(str, default_value=DEFAULT_OUTPUT),
}


def _as_metadata(payload):
    return {
        key: (
            MetadataValue.bool(value)
            if isinstance(value, bool)  # before int: bool is a subclass of int
            else MetadataValue.int(value)
            if isinstance(value, int)
            else MetadataValue.text("" if value is None else str(value))
        )
        for key, value in payload.items()
    }


@asset(
    name="canonical_pdf_document",
    group_name="ingestion",
    config_schema=INGEST_CONFIG_SCHEMA,
)
def canonical_pdf_document(context):
    """Parse the PDF into CanonicalDocument + markdown + tables + assets."""
    from agentic_layer.config import get_settings
    from agentic_layer.production import handoff_problems, require_safe

    cfg = context.op_config
    settings = load_settings()
    # Check the handoff too, before spending minutes on parsing.
    problems = handoff_problems(get_settings())
    if settings.malware_scanner == "none":
        problems.append("PDF_INGEST_MALWARE_SCANNER is none: PDFs would not be scanned")
    require_safe(get_settings(), problems)
    settings.output_dir = cfg["output_dir"]
    processor = build_processor(settings)
    result = processor.process(
        PdfIngestionRequest(
            document_id=cfg["document_id"],
            source_uri=cfg["source_uri"],
            contract_version=settings.contract_version,
            parser_policy_version=settings.parser_policy_version,
            force_reprocess=bool(cfg["force_reprocess"]),
            ocr_policy=OcrPolicy.AUTO,
            correlation_id=str(getattr(context, "run_id", "dagster")),
        )
    )
    meta = result.dagster_metadata()
    context.add_output_metadata(_as_metadata(meta))
    return {
        **meta,
        "tenant_id": cfg["tenant_id"],
        "canonical_uri": result.canonical_document_location,
        "source_uri": cfg["source_uri"],
    }


@asset_check(asset=canonical_pdf_document, name="quality_accepted")
def quality_accepted(canonical_pdf_document):
    outcome = canonical_pdf_document.get("quality_outcome")
    passed = outcome in {"accepted", "accepted_with_warnings"}
    return AssetCheckResult(
        passed=passed,
        severity=AssetCheckSeverity.ERROR if not passed else AssetCheckSeverity.WARN,
        metadata={"quality_outcome": str(outcome)},
    )


@asset(
    name="agentic_handoff",
    group_name="intelligence",
    deps=[canonical_pdf_document],
)
def agentic_handoff(context, canonical_pdf_document):
    """Emit document.canonicalized after the canonical JSON is stored."""
    from agentic_layer.config import get_settings
    from agentic_layer.dagster_handoff.emitter import CanonicalizedEventEmitter
    from agentic_layer.events.publisher import IdempotentEventPublisher, InngestEventPublisher
    from agentic_layer.persistence.database import Database
    from agentic_layer.persistence.repositories import EmittedEventRepository
    from agentic_layer.production import handoff_problems, require_safe
    from agentic_layer.tools.document_store import read_canonical

    location = canonical_pdf_document.get(
        "canonical_document_location"
    ) or canonical_pdf_document.get("canonical_uri")
    if not location:
        raise RuntimeError("Ingestion did not return a canonical document location.")
    settings = get_settings()
    require_safe(settings, handoff_problems(settings))
    canonical = read_canonical(
        location, root=settings.document_root, storage_options=settings.storage_options
    )
    database = Database(settings.database_url)

    async def _emit():
        await database.verify_schema()
        publisher = IdempotentEventPublisher(
            transport=InngestEventPublisher(
                base_url=settings.inngest_base_url,
                event_key=settings.inngest_event_key,
            ),
            store=EmittedEventRepository(database),
        )
        emitter = CanonicalizedEventEmitter(publisher=publisher)
        try:
            event = await emitter.emit_from_dict(
                canonical,
                canonical_uri=location_uri(location),
                source_uri=canonical_pdf_document.get("source_uri"),
                tenant_id=canonical_pdf_document.get("tenant_id"),
            )
        finally:
            await database.dispose()
        return {
            "document_id": event.document_id,
            "run_id": event.run_id,
            "idempotency_key": event.idempotency_key,
            "event": "document.canonicalized",
        }

    result = asyncio.run(_emit())
    context.add_output_metadata(_as_metadata(result))
    context.log.info("Emitted document.canonicalized for run %s", result["run_id"])
    return result


document_pipeline_job = define_asset_job(
    "document_pipeline",
    selection=[canonical_pdf_document, agentic_handoff],
)

defs = Definitions(
    assets=[canonical_pdf_document, agentic_handoff],
    asset_checks=[quality_accepted],
    jobs=[document_pipeline_job],
)
