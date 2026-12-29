"""Full-graph runs: happy path, bounded loops and conditional short-circuits."""

from __future__ import annotations

import copy
from typing import Any

from agentic_layer.config import Settings
from agentic_layer.dagster_handoff.emitter import build_canonicalized_event
from agentic_layer.events.schemas import DocumentCanonicalizedEvent
from agentic_layer.graph.deps import GraphDeps
from agentic_layer.graph.runner import AgenticGraphRunner
from agentic_layer.schemas.results import ComplianceDisposition, Disposition, QualityRecommendation
from agentic_layer.tools import Toolbox


async def test_happy_path_produces_complete_result(
    deps: GraphDeps, event: DocumentCanonicalizedEvent
) -> None:
    result = await AgenticGraphRunner(deps).run(event)

    assert result.document_id == event.document_id
    assert result.run_id == event.run_id
    assert result.classification.document_type == "invoice"
    assert result.metadata.title
    assert result.quality.recommendation is QualityRecommendation.PASS
    assert result.enrichment.summary
    assert 0.0 <= result.risk_score <= 1.0
    assert result.token_usage.llm_calls >= 5
    assert result.latency_ms >= 0


async def test_graph_is_deterministic_with_the_stub_model(
    deps: GraphDeps, event: DocumentCanonicalizedEvent
) -> None:
    first = await AgenticGraphRunner(deps).run(event)
    second = await AgenticGraphRunner(deps).run(event)
    assert first.classification == second.classification
    assert first.risk_score == second.risk_score
    assert first.input_hash == second.input_hash


async def test_pii_document_is_not_auto_approved(
    deps: GraphDeps, event: DocumentCanonicalizedEvent
) -> None:
    result = await AgenticGraphRunner(deps).run(event)
    assert result.compliance.contains_pii is True
    assert result.recommended_disposition is not Disposition.AUTO_APPROVE
    assert result.review_reasons


async def test_broken_extraction_routes_to_reprocess(
    settings: Settings,
    toolbox: Toolbox,
    sample_canonical: dict[str, Any],
    write_canonical: Any,
) -> None:
    broken = copy.deepcopy(sample_canonical)
    broken["document_id"] = "broken-doc"
    broken["blocks"] = [
        {
            "block_id": "b-1",
            "page_number": 1,
            "sequence": 0,
            "block_type": "paragraph",
            "text": "l1",
        }
    ]
    broken["pages"] = [
        {"page_number": number, "char_count": 0, "has_usable_text": False, "failed": False}
        for number in range(1, 11)
    ]
    broken["metadata"]["page_count"] = 10
    broken["quality_report"] = {"outcome": "fail", "checks": [], "summary": "bad"}
    path = write_canonical(broken, "broken.json")

    deps = GraphDeps.build(settings=settings, toolbox=toolbox)
    event = build_canonicalized_event(
        canonical=broken, tenant_id="t1", canonical_uri=path.as_uri()
    )
    result = await AgenticGraphRunner(deps).run(event)

    assert result.quality.recommendation is QualityRecommendation.REPROCESS
    assert result.requires_reprocessing is True
    assert result.recommended_disposition is Disposition.REPROCESS
    # Compliance and enrichment are skipped on the reprocess path.
    assert result.enrichment.summary == ""


async def test_secret_quarantines_and_skips_enrichment(
    settings: Settings,
    toolbox: Toolbox,
    sample_canonical: dict[str, Any],
    write_canonical: Any,
) -> None:
    leaky = copy.deepcopy(sample_canonical)
    leaky["document_id"] = "leaky-doc"
    leaky["blocks"].append(
        {
            "block_id": "b-999",
            "page_number": 2,
            "sequence": 9,
            "block_type": "paragraph",
            "text": "Deployment key AKIAIOSFODNN7EXAMPLE must be rotated.",
        }
    )
    path = write_canonical(leaky, "leaky.json")

    deps = GraphDeps.build(settings=settings, toolbox=toolbox)
    event = build_canonicalized_event(
        canonical=leaky, tenant_id="t1", canonical_uri=path.as_uri()
    )
    result = await AgenticGraphRunner(deps).run(event)

    assert result.compliance.contains_secrets is True
    assert result.compliance.disposition is ComplianceDisposition.QUARANTINE
    assert result.recommended_disposition is Disposition.QUARANTINE
    assert result.enrichment.summary == ""


async def test_metadata_loop_is_bounded(
    settings: Settings, toolbox: Toolbox, event: DocumentCanonicalizedEvent
) -> None:
    strict = settings.model_copy(update={"max_metadata_attempts": 2})
    deps = GraphDeps.build(settings=strict, toolbox=toolbox)
    result = await AgenticGraphRunner(deps).run(event)
    assert result.metadata.attempts <= strict.max_metadata_attempts


async def test_classification_retry_is_bounded(
    settings: Settings, toolbox: Toolbox, sample_canonical: dict[str, Any], write_canonical: Any
) -> None:
    ambiguous = copy.deepcopy(sample_canonical)
    ambiguous["document_id"] = "ambiguous-doc"
    ambiguous["blocks"] = [
        {
            "block_id": "b-1",
            "page_number": 1,
            "sequence": 0,
            "block_type": "paragraph",
            "text": "Assorted notes about nothing in particular, gathered over several months "
            "by the office team and kept for future reference in the shared drive.",
        }
    ]
    path = write_canonical(ambiguous, "ambiguous.json")

    deps = GraphDeps.build(settings=settings, toolbox=toolbox)
    event = build_canonicalized_event(
        canonical=ambiguous, tenant_id="t1", canonical_uri=path.as_uri()
    )
    result = await AgenticGraphRunner(deps).run(event)

    assert result.classification.document_type == "unknown"
    assert result.classification.attempts <= settings.max_classification_retries + 1
    assert result.recommended_disposition is Disposition.HUMAN_REVIEW
