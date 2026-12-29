"""The step between ingestion and intelligence, shared by Dagster and `platform-ingest`."""

from __future__ import annotations

from agentic_layer.config import Settings
from agentic_layer.dagster_handoff.emitter import CanonicalizedEventEmitter
from agentic_layer.events.publisher import IdempotentEventPublisher, InngestEventPublisher
from agentic_layer.events.schemas import DocumentCanonicalizedEvent
from agentic_layer.persistence.database import Database
from agentic_layer.persistence.repositories import EmittedEventRepository
from agentic_layer.production import handoff_problems, require_safe
from agentic_layer.tools.document_store import read_canonical
from pdf_ingestion.adapters.storage.artifact_root import location_uri
from pdf_ingestion.config.settings import IngestionSettings


def require_safe_ingestion(ingestion: IngestionSettings, settings: Settings) -> None:
    """In production, refuse to parse files that are not scanned or could not be handed off."""
    problems = handoff_problems(settings)
    if ingestion.malware_scanner == "none":
        problems.append("PDF_INGEST_MALWARE_SCANNER is none: PDFs would not be scanned")
    require_safe(settings, problems)


async def send_canonicalized(
    location: str, *, source_uri: str | None, tenant_id: str | None, settings: Settings
) -> DocumentCanonicalizedEvent:
    """Send `document.canonicalized` for a stored document, unless it was sent before."""
    require_safe(settings, handoff_problems(settings))
    canonical = read_canonical(
        location, root=settings.document_root, storage_options=settings.storage_options
    )
    database = Database(settings.database_url)
    try:
        await database.verify_schema()
        publisher = IdempotentEventPublisher(
            transport=InngestEventPublisher(
                base_url=settings.inngest_base_url, event_key=settings.inngest_event_key
            ),
            store=EmittedEventRepository(database),
        )
        return await CanonicalizedEventEmitter(publisher=publisher).emit_from_dict(
            canonical,
            canonical_uri=location_uri(location),
            source_uri=source_uri,
            tenant_id=tenant_id,
        )
    finally:
        await database.dispose()
