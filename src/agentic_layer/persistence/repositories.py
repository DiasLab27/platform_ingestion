"""Repositories.

Every write is idempotent: re-running a step with the same inputs updates the
existing row instead of creating a duplicate, which is what makes Inngest step
retries and Dagster replays safe.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import Select, select

from agentic_layer.events.keys import make_review_id
from agentic_layer.events.schemas import DocumentCanonicalizedEvent, utc_now
from agentic_layer.persistence.database import Database
from agentic_layer.persistence.models import (
    AgentResult,
    ApprovedDocumentIntelligence,
    DocumentProcessingRun,
    EmittedEvent,
    ReviewTask,
)
from agentic_layer.schemas.results import AgenticResult
from agentic_layer.schemas.review import (
    ApprovedIntelligence,
    ReviewDecision,
    ReviewStatus,
    ReviewTaskRecord,
)
from agentic_layer.versions import VERSIONS


class ProcessingRunRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def get_or_create(
        self,
        event: DocumentCanonicalizedEvent,
    ) -> tuple[DocumentProcessingRun, bool]:
        """Return (run, created). Keyed by the Dagster idempotency key."""
        async with self._db.session() as session:
            existing = await session.scalar(
                select(DocumentProcessingRun).where(
                    DocumentProcessingRun.idempotency_key == event.idempotency_key
                )
            )
            if existing is not None:
                existing.attempt += 1
                existing.updated_at = utc_now()
                return existing, False

            run = DocumentProcessingRun(
                run_id=event.run_id,
                idempotency_key=event.idempotency_key,
                document_id=event.document_id,
                tenant_id=event.tenant_id,
                ingestion_run_id=event.ingestion_run_id,
                status="RECEIVED",
                canonical_uri=event.canonical_uri,
                source_uri=event.source_uri,
                checksum_sha256=event.checksum_sha256,
                page_count=event.page_count,
                deterministic_quality_score=event.deterministic_quality_score,
                attempt=1,
                lineage=event.lineage.model_dump(mode="json"),
                pipeline_version=event.pipeline_version,
                graph_version=VERSIONS.graph_version,
                agent_version=VERSIONS.agent_version,
                prompt_version=VERSIONS.prompt_version,
                policy_version=VERSIONS.policy_version,
                taxonomy_version=VERSIONS.taxonomy_version,
                schema_version=event.schema_version,
            )
            session.add(run)
            return run, True

    async def set_status(
        self,
        run_id: str,
        status: str,
        *,
        error: str | None = None,
        latency_ms: int | None = None,
        completed: bool = False,
    ) -> None:
        async with self._db.session() as session:
            run = await session.get(DocumentProcessingRun, run_id)
            if run is None:
                return
            run.status = status
            run.updated_at = utc_now()
            if error is not None:
                run.error = error[:4000]
            if latency_ms is not None:
                run.latency_ms = latency_ms
            if completed:
                run.completed_at = utc_now()

    async def get(self, run_id: str) -> DocumentProcessingRun | None:
        async with self._db.session() as session:
            return await session.get(DocumentProcessingRun, run_id)


class AgentResultRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def save(self, result: AgenticResult) -> AgentResult:
        """Upsert on (run_id, graph_version, input_hash)."""
        async with self._db.session() as session:
            existing = await session.scalar(
                select(AgentResult).where(
                    AgentResult.run_id == result.run_id,
                    AgentResult.graph_version == result.graph_version,
                    AgentResult.input_hash == result.input_hash,
                )
            )
            payload = result.model_dump(mode="json")
            usage = result.token_usage
            values: dict[str, Any] = {
                "document_id": result.document_id,
                "tenant_id": result.tenant_id,
                "risk_score": result.risk_score,
                "recommended_disposition": result.recommended_disposition.value,
                "review_reasons": list(result.review_reasons),
                "result": payload,
                "prompt_tokens": usage.prompt_tokens,
                "completion_tokens": usage.completion_tokens,
                "total_tokens": usage.total_tokens,
                "llm_calls": usage.llm_calls,
                "cost_usd": usage.cost_usd,
                "latency_ms": result.latency_ms,
                "graph_version": result.graph_version,
                "agent_version": result.agent_version,
                "prompt_version": result.prompt_version,
                "policy_version": VERSIONS.policy_version,
                "taxonomy_version": VERSIONS.taxonomy_version,
                "schema_version": VERSIONS.schema_version,
                "model_name": result.model_name,
                "input_hash": result.input_hash,
            }
            if existing is not None:
                for key, value in values.items():
                    setattr(existing, key, value)
                return existing
            row = AgentResult(run_id=result.run_id, **values)
            session.add(row)
            return row

    async def latest_for_run(self, run_id: str) -> AgentResult | None:
        async with self._db.session() as session:
            return await session.scalar(
                select(AgentResult)
                .where(AgentResult.run_id == run_id)
                .order_by(AgentResult.created_at.desc())
            )


class ReviewTaskRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def create_for_result(self, result: AgenticResult) -> ReviewTaskRecord:
        """Deterministic review id => step retries reuse the same task."""
        review_id = make_review_id(run_id=result.run_id)
        record = ReviewTaskRecord.from_result(review_id=review_id, result=result)
        async with self._db.session() as session:
            existing = await session.get(ReviewTask, review_id)
            if existing is not None:
                return _to_record(existing)
            session.add(
                ReviewTask(
                    review_id=review_id,
                    run_id=result.run_id,
                    document_id=result.document_id,
                    tenant_id=result.tenant_id,
                    status=ReviewStatus.PENDING.value,
                    risk_score=result.risk_score,
                    review_reasons=list(result.review_reasons),
                    classification=record.classification,
                    doc_metadata=record.metadata,
                    quality=record.quality,
                    compliance=record.compliance,
                    enrichment=record.enrichment,
                )
            )
        return record

    async def get(self, review_id: str) -> ReviewTaskRecord | None:
        async with self._db.session() as session:
            row = await session.get(ReviewTask, review_id)
            return _to_record(row) if row else None

    async def list_pending(
        self, *, tenant_id: str | None = None, limit: int = 50
    ) -> list[ReviewTaskRecord]:
        async with self._db.session() as session:
            query = select(ReviewTask).where(ReviewTask.status == ReviewStatus.PENDING.value)
            if tenant_id:
                query = query.where(ReviewTask.tenant_id == tenant_id)
            rows = await session.scalars(query.order_by(ReviewTask.created_at).limit(limit))
            return [_to_record(row) for row in rows]

    async def complete(
        self,
        *,
        review_id: str,
        decision: ReviewDecision,
        reviewer_id: str,
        human_edits: dict[str, Any] | None = None,
        notes: str | None = None,
    ) -> ReviewTaskRecord | None:
        """Idempotent: completing an already-completed task returns it unchanged."""
        async with self._db.session() as session:
            row = await session.get(ReviewTask, review_id)
            if row is None:
                return None
            if row.status == ReviewStatus.COMPLETED.value:
                return _to_record(row)
            row.status = ReviewStatus.COMPLETED.value
            row.decision = decision.value
            row.reviewer_id = reviewer_id
            row.human_edits = human_edits or {}
            row.notes = notes
            row.completed_at = utc_now()
            return _to_record(row)


def latest_approval(
    tenant_id: str, document_id: str
) -> Select[tuple[ApprovedDocumentIntelligence]]:
    return (
        select(ApprovedDocumentIntelligence)
        .where(
            ApprovedDocumentIntelligence.tenant_id == tenant_id,
            ApprovedDocumentIntelligence.document_id == document_id,
        )
        .order_by(
            ApprovedDocumentIntelligence.approved_at.desc(),
            ApprovedDocumentIntelligence.intelligence_id,
        )
        .limit(1)
    )


class ApprovedIntelligenceRepository:
    def __init__(self, database: Database) -> None:
        self._db = database

    async def save(self, record: ApprovedIntelligence) -> ApprovedDocumentIntelligence:
        async with self._db.session() as session:
            existing = await session.scalar(
                select(ApprovedDocumentIntelligence).where(
                    ApprovedDocumentIntelligence.run_id == record.run_id
                )
            )
            values: dict[str, Any] = {
                "document_id": record.document_id,
                "tenant_id": record.tenant_id,
                "canonical_uri": record.canonical_uri,
                "document_type": record.document_type,
                "category": record.category,
                "taxonomy_path": list(record.taxonomy_path),
                "risk_score": record.risk_score,
                "approval_mode": record.approval_mode,
                "approved_by": record.approved_by,
                "metadata_layers": record.metadata_layers.model_dump(mode="json"),
                "ai_result": record.ai_result,
                "human_overrides": record.human_overrides,
                "approved_at": record.approved_at,
                "pipeline_version": VERSIONS.pipeline_version,
                "graph_version": VERSIONS.graph_version,
                "agent_version": VERSIONS.agent_version,
                "prompt_version": VERSIONS.prompt_version,
                "policy_version": VERSIONS.policy_version,
                "taxonomy_version": VERSIONS.taxonomy_version,
                "schema_version": VERSIONS.schema_version,
            }
            if existing is not None:
                for key, value in values.items():
                    setattr(existing, key, value)
                return existing
            row = ApprovedDocumentIntelligence(
                intelligence_id=record.intelligence_id, run_id=record.run_id, **values
            )
            session.add(row)
            return row

    async def get_by_run(self, run_id: str) -> ApprovedDocumentIntelligence | None:
        async with self._db.session() as session:
            return await session.scalar(
                select(ApprovedDocumentIntelligence).where(
                    ApprovedDocumentIntelligence.run_id == run_id
                )
            )

    async def latest(
        self, tenant_id: str, document_id: str
    ) -> ApprovedDocumentIntelligence | None:
        async with self._db.session() as session:
            return await session.scalar(latest_approval(tenant_id, document_id))

    async def approved_documents(self, *, tenant_id: str | None = None) -> list[tuple[str, str]]:
        """Every (tenant_id, document_id) with at least one approval."""
        columns = (
            ApprovedDocumentIntelligence.tenant_id,
            ApprovedDocumentIntelligence.document_id,
        )
        query = select(*columns).distinct().order_by(*columns)
        if tenant_id is not None:
            query = query.where(ApprovedDocumentIntelligence.tenant_id == tenant_id)
        async with self._db.session() as session:
            return [(row.tenant_id, row.document_id) for row in await session.execute(query)]


class EmittedEventRepository:
    """Durable dedupe store used by `IdempotentEventPublisher`."""

    def __init__(self, database: Database) -> None:
        self._db = database

    async def already_emitted(self, event_id: str) -> bool:
        async with self._db.session() as session:
            return await session.get(EmittedEvent, event_id) is not None

    async def mark_emitted(self, *, event_id: str, event_name: str, run_id: str) -> None:
        async with self._db.session() as session:
            if await session.get(EmittedEvent, event_id) is not None:
                return
            session.add(EmittedEvent(event_id=event_id, event_name=event_name, run_id=run_id))


def _to_record(row: ReviewTask) -> ReviewTaskRecord:
    return ReviewTaskRecord(
        review_id=row.review_id,
        run_id=row.run_id,
        document_id=row.document_id,
        tenant_id=row.tenant_id,
        status=ReviewStatus(row.status),
        risk_score=row.risk_score,
        review_reasons=list(row.review_reasons or []),
        classification=dict(row.classification or {}),
        metadata=dict(row.doc_metadata or {}),
        quality=dict(row.quality or {}),
        compliance=dict(row.compliance or {}),
        enrichment=dict(row.enrichment or {}),
        created_at=_aware(row.created_at),
        completed_at=_aware(row.completed_at) if row.completed_at else None,
        reviewer_id=row.reviewer_id,
        decision=ReviewDecision(row.decision) if row.decision else None,
        human_edits=dict(row.human_edits or {}),
        notes=row.notes,
    )


def _aware(value: datetime) -> datetime:
    """Normalize to UTC-aware so comparisons stay safe across drivers."""
    return value if value.tzinfo else value.replace(tzinfo=utc_now().tzinfo)


__all__ = [
    "AgentResultRepository",
    "ApprovedIntelligenceRepository",
    "EmittedEventRepository",
    "ProcessingRunRepository",
    "ReviewTaskRepository",
]
