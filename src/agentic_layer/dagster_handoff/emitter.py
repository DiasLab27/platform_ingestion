"""Build and emit `document.canonicalized`.

This runs at the end of the deterministic Dagster pipeline, after the canonical
document is durably persisted. It reads the already-written canonical JSON and
publishes references only — never the document body.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from agentic_layer.events.keys import make_idempotency_key, make_run_id
from agentic_layer.events.publisher import IdempotentEventPublisher
from agentic_layer.events.schemas import DocumentCanonicalizedEvent, DocumentLineage
from agentic_layer.versions import PIPELINE_VERSION

logger = logging.getLogger(__name__)

_QUALITY_OUTCOME_SCORES = {
    "pass": 1.0,
    "passed": 1.0,
    "warn": 0.7,
    "warning": 0.7,
    "degraded": 0.55,
    "fail": 0.2,
    "failed": 0.2,
    "quarantine": 0.0,
}


def deterministic_quality_score(canonical: dict[str, Any]) -> float:
    """Collapse the deterministic quality report into a single 0..1 signal.

    The agentic layer treats this as evidence, not as a verdict — the quality node
    combines it with semantic analysis.
    """
    report = canonical.get("quality_report") or {}
    checks = report.get("checks") or []
    outcome = str(report.get("outcome", "")).lower()
    base = _QUALITY_OUTCOME_SCORES.get(outcome, 0.6)
    if checks:
        passed = sum(1 for check in checks if check.get("passed"))
        base = (base + passed / len(checks)) / 2
    pages = canonical.get("pages") or []
    if pages:
        usable = sum(1 for page in pages if page.get("has_usable_text"))
        base = (base + usable / len(pages)) / 2
    return round(max(0.0, min(1.0, base)), 4)


def build_canonicalized_event(
    *,
    canonical: dict[str, Any],
    tenant_id: str,
    canonical_uri: str,
    source_uri: str | None = None,
    text_uri: str | None = None,
    pipeline_version: str = PIPELINE_VERSION,
    extra_metadata: dict[str, Any] | None = None,
) -> DocumentCanonicalizedEvent:
    """Project a persisted `CanonicalDocument` into the handoff contract."""
    metadata = canonical.get("metadata") or {}
    checksum = canonical["source_checksum_sha256"]
    document_id = canonical["document_id"]
    idempotency_key = make_idempotency_key(
        document_id=document_id,
        checksum_sha256=checksum,
        pipeline_version=pipeline_version,
    )
    lineage = DocumentLineage(
        ingestion_run_id=canonical.get("processing_run_id", ""),
        parser_used=canonical.get("primary_parser"),
        parser_policy_version=canonical.get("parser_policy_version"),
        contract_version=canonical.get("contract_version"),
        execution_version=int(canonical.get("execution_version", 1)),
        upstream_asset="canonical_document",
        correlation_id=canonical.get("correlation_id"),
    )
    return DocumentCanonicalizedEvent(
        document_id=document_id,
        run_id=make_run_id(idempotency_key=idempotency_key),
        tenant_id=tenant_id,
        ingestion_run_id=canonical.get("processing_run_id", ""),
        source_uri=source_uri or metadata.get("source_uri") or "",
        canonical_uri=canonical_uri,
        text_uri=text_uri,
        mime_type=metadata.get("media_type", "application/pdf"),
        checksum_sha256=checksum,
        page_count=int(metadata.get("page_count") or len(canonical.get("pages") or [])),
        deterministic_quality_score=deterministic_quality_score(canonical),
        pipeline_version=pipeline_version,
        idempotency_key=idempotency_key,
        lineage=lineage,
        metadata={
            "title": metadata.get("title"),
            "author": metadata.get("author"),
            "language": metadata.get("language"),
            "ocr_page_count": len(canonical.get("ocr_page_numbers") or []),
            "visual_asset_count": len(canonical.get("visual_assets") or []),
            "block_count": len(canonical.get("blocks") or []),
            **(extra_metadata or {}),
        },
    )


class CanonicalizedEventEmitter:
    """Emits the handoff event exactly once per (document, checksum, pipeline)."""

    def __init__(
        self,
        *,
        publisher: IdempotentEventPublisher,
        tenant_id: str = "default",
        pipeline_version: str = PIPELINE_VERSION,
    ) -> None:
        self._publisher = publisher
        self._tenant_id = tenant_id
        self._pipeline_version = pipeline_version

    async def emit_from_dict(
        self,
        canonical: dict[str, Any],
        *,
        canonical_uri: str,
        source_uri: str | None = None,
        text_uri: str | None = None,
        tenant_id: str | None = None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> DocumentCanonicalizedEvent:
        event = build_canonicalized_event(
            canonical=canonical,
            tenant_id=tenant_id or self._tenant_id,
            canonical_uri=canonical_uri,
            source_uri=source_uri,
            text_uri=text_uri,
            pipeline_version=self._pipeline_version,
            extra_metadata=extra_metadata,
        )
        sent = await self._publisher.publish(event, idempotency_key=event.idempotency_key)
        logger.info(
            "canonicalized.handoff document_id=%s run_id=%s sent=%s",
            event.document_id,
            event.run_id,
            sent,
        )
        return event

    async def emit_from_path(
        self,
        canonical_path: str | Path,
        *,
        source_uri: str | None = None,
        text_uri: str | None = None,
        tenant_id: str | None = None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> DocumentCanonicalizedEvent:
        path = Path(canonical_path)
        canonical = json.loads(path.read_text(encoding="utf-8"))
        return await self.emit_from_dict(
            canonical,
            canonical_uri=path.resolve().as_uri(),
            source_uri=source_uri,
            text_uri=text_uri,
            tenant_id=tenant_id,
            extra_metadata=extra_metadata,
        )


__all__ = [
    "CanonicalizedEventEmitter",
    "build_canonicalized_event",
    "deterministic_quality_score",
]
