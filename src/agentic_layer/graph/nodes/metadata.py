"""metadata — extraction, deterministic validation, bounded repair.

Loop shape: metadata -> validation -> (repair -> validation)*, capped by
`settings.max_metadata_attempts`. Entities are validated against master data
through tools rather than trusted from the model.
"""

from __future__ import annotations

from agentic_layer.graph.deps import GraphDeps
from agentic_layer.graph.nodes.common import call_model, record_error
from agentic_layer.graph.state import DocumentState
from agentic_layer.llm.client import LLMOutputError, LLMRequest
from agentic_layer.llm.prompts import PromptName
from agentic_layer.observability.tracing import span
from agentic_layer.schemas.llm_outputs import MetadataDraft
from agentic_layer.schemas.results import (
    ExtractedEntity,
    MetadataResult,
    Severity,
    ValidationIssue,
    ValidationReport,
)
from agentic_layer.tools.knowledge import COMPANIES

CRITICAL_FIELDS = ("title", "business_domain")
MIN_RESOLUTION_RATE = 0.5


async def _resolve_entities(
    deps: GraphDeps,
    state: DocumentState,
    draft: MetadataDraft,
) -> tuple[list[ExtractedEntity], list[dict]]:
    """Resolve organization mentions against company and supplier master data."""
    ctx = deps.tool_context(state)
    entities: list[ExtractedEntity] = []
    resolutions: list[dict] = []
    for candidate in draft.entities[:25]:
        if candidate.entity_type != "organization":
            entities.append(
                ExtractedEntity(name=candidate.name, entity_type=candidate.entity_type)
            )
            continue
        with span("entity.resolve", entity_type="organization"):
            company = await deps.toolbox.resolve_company.call(ctx, name=candidate.name)
            supplier = await deps.toolbox.resolve_supplier.call(ctx, name=candidate.name)
        resolved_id = company.entity_id or supplier.supplier_id
        payload = company.model_dump()
        payload["supplier_id"] = supplier.supplier_id
        resolutions.append(payload)
        entities.append(
            ExtractedEntity(
                name=company.canonical_name or candidate.name,
                entity_type="organization",
                resolved_id=resolved_id,
                resolved=bool(resolved_id),
                confidence=max(company.score, supplier.score),
            )
        )
    return entities, resolutions


def _to_result(
    draft: MetadataDraft,
    entities: list[ExtractedEntity],
    *,
    attempts: int,
) -> MetadataResult:
    return MetadataResult(
        title=draft.title,
        business_domain=draft.business_domain,
        department=draft.department,
        owner=draft.owner,
        language=draft.language,
        entities=entities,
        dates=draft.dates,
        products=draft.products,
        locations=draft.locations,
        confidence=draft.confidence,
        attempts=attempts,
    )


async def metadata(state: DocumentState, deps: GraphDeps) -> dict:
    attempt = int(state.get("metadata_retry_count", 0)) + 1
    classification = state.get("classification") or {}

    with span(
        "metadata",
        run_id=state.get("run_id", ""),
        document_id=state.get("document_id", ""),
        attempt=attempt,
    ) as active:
        request = LLMRequest(
            prompt_name=PromptName.METADATA.value,
            schema=MetadataDraft,
            context={
                "excerpt": state.get("excerpt", ""),
                "sections": state.get("sections", []),
                "document_type": classification.get("document_type", "unknown"),
                "category": classification.get("category"),
                "source_title": (state.get("source_metadata") or {}).get("title"),
                "language": (state.get("source_metadata") or {}).get("language"),
                "known_organizations": [company["name"] for company in COMPANIES],
            },
        )
        try:
            with span("llm.call", prompt=PromptName.METADATA.value):
                draft, usage = await call_model(deps, state, request)
        except LLMOutputError as exc:
            return {
                "metadata": MetadataResult(confidence=0.0, attempts=attempt).model_dump(
                    mode="json"
                ),
                "metadata_retry_count": attempt,
                "node_errors": record_error(state, f"metadata: {exc}"),
                "status": "METADATA_DEGRADED",
            }

        entities, resolutions = await _resolve_entities(deps, state, draft)
        result = _to_result(draft, entities, attempts=attempt)
        active.set_attribute("entity_count", len(entities))
        active.set_attribute("confidence", result.confidence)
        return {
            "metadata": result.model_dump(mode="json"),
            "metadata_retry_count": attempt,
            "resolved_entities": resolutions,
            "token_usage": usage,
            "status": "METADATA_EXTRACTED",
        }


async def metadata_validation(state: DocumentState, deps: GraphDeps) -> dict:
    """Deterministic checks. No model call — validation must be reproducible."""
    payload = state.get("metadata") or {}
    result = MetadataResult.model_validate(payload)
    issues: list[ValidationIssue] = []
    unresolved_critical: list[str] = []

    for field_name in CRITICAL_FIELDS:
        if not getattr(result, field_name, None):
            issues.append(
                ValidationIssue(
                    field=field_name,
                    message=f"{field_name} is missing",
                    severity=Severity.HIGH,
                )
            )
            unresolved_critical.append(field_name)

    if not result.language:
        issues.append(
            ValidationIssue(field="language", message="language not detected")
        )

    organizations = [e for e in result.entities if e.entity_type == "organization"]
    if organizations:
        resolved = sum(1 for entity in organizations if entity.resolved)
        rate = resolved / len(organizations)
        if rate < MIN_RESOLUTION_RATE:
            issues.append(
                ValidationIssue(
                    field="entities",
                    message=f"only {resolved}/{len(organizations)} organizations resolved",
                    severity=Severity.MEDIUM,
                )
            )

    if result.confidence < deps.settings.thresholds.metadata_confidence_threshold:
        issues.append(
            ValidationIssue(
                field="confidence",
                message="extraction confidence below threshold",
                severity=Severity.MEDIUM,
            )
        )

    report = ValidationReport(
        valid=not issues,
        issues=issues,
        unresolved_critical_fields=unresolved_critical,
    )
    with span("metadata_validation", valid=report.valid, issue_count=len(issues)):
        return {
            "metadata_validation": report.model_dump(mode="json"),
            "status": "METADATA_VALIDATED" if report.valid else "METADATA_INVALID",
        }


async def metadata_repair(state: DocumentState, deps: GraphDeps) -> dict:
    """One targeted repair pass driven by the validation report."""
    attempt = int(state.get("metadata_retry_count", 0)) + 1
    previous = state.get("metadata") or {}
    report = state.get("metadata_validation") or {}
    classification = state.get("classification") or {}

    with span("metadata_repair", attempt=attempt) as active:
        request = LLMRequest(
            prompt_name=PromptName.METADATA_REPAIR.value,
            schema=MetadataDraft,
            context={
                "previous": previous,
                "issues": report.get("issues", []),
                "resolutions": state.get("resolved_entities", []),
                "excerpt": state.get("excerpt", ""),
                "category": classification.get("category"),
                "fallback_title": (state.get("source_metadata") or {}).get("title"),
            },
        )
        try:
            with span("llm.call", prompt=PromptName.METADATA_REPAIR.value):
                draft, usage = await call_model(deps, state, request)
        except LLMOutputError as exc:
            return {
                "metadata_retry_count": attempt,
                "node_errors": record_error(state, f"metadata_repair: {exc}"),
                "status": "METADATA_REPAIR_FAILED",
            }

        entities, resolutions = await _resolve_entities(deps, state, draft)
        result = _to_result(draft, entities, attempts=attempt)
        active.set_attribute("confidence", result.confidence)
        return {
            "metadata": result.model_dump(mode="json"),
            "metadata_retry_count": attempt,
            "resolved_entities": resolutions,
            "token_usage": usage,
            "status": "METADATA_REPAIRED",
        }


__all__ = ["metadata", "metadata_repair", "metadata_validation"]
