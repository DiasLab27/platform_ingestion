"""Unit tests per node, including degradation when the model misbehaves."""

from __future__ import annotations

from typing import Any

from agentic_layer.graph.deps import GraphDeps
from agentic_layer.graph.nodes import (
    classification,
    compliance,
    enrichment,
    finalize,
    load_context,
    metadata,
    metadata_repair,
    metadata_validation,
    quality,
)
from agentic_layer.graph.state import DocumentState
from agentic_layer.schemas.results import Disposition, QualityRecommendation


async def _through_metadata(state: DocumentState, deps: GraphDeps) -> DocumentState:
    state.update(await load_context(state, deps))
    state.update(await classification(state, deps))
    state.update(await metadata(state, deps))
    return state


async def test_load_context_bounds_the_excerpt(state: DocumentState, deps: GraphDeps) -> None:
    update = await load_context(state, deps)
    assert 0 < len(update["excerpt"]) <= 6000
    assert update["deterministic_metrics"]["page_count"] == 2
    assert "Terms and conditions" in update["sections"]


async def test_classification_uses_approved_taxonomy(
    state: DocumentState, deps: GraphDeps
) -> None:
    state.update(await load_context(state, deps))
    update = await classification(state, deps)
    result = update["classification"]
    assert result["document_type"] == "invoice"
    assert result["in_taxonomy"] is True
    assert result["taxonomy_path"] == ["finance", "accounts_payable", "invoice"]


async def test_classification_degrades_on_invalid_model_output(
    state: DocumentState, settings: Any, toolbox: Any
) -> None:
    # Both the initial call and the in-node repair attempt fail validation.
    deps = GraphDeps.build(settings=settings, llm=_AlwaysInvalid(), toolbox=toolbox)
    state.update(await load_context(state, deps))
    update = await classification(state, deps)
    assert update["classification"]["confidence"] == 0.0
    assert update["node_errors"]


async def test_metadata_resolves_entities(state: DocumentState, deps: GraphDeps) -> None:
    state = await _through_metadata(state, deps)
    entities = state["metadata"]["entities"]
    assert any(entity["resolved"] for entity in entities)
    assert state["metadata"]["title"]


async def test_metadata_validation_flags_missing_critical_fields(
    state: DocumentState, deps: GraphDeps
) -> None:
    state = await _through_metadata(state, deps)
    state["metadata"] = {**state["metadata"], "title": None, "business_domain": None}
    update = await metadata_validation(state, deps)
    report = update["metadata_validation"]
    assert report["valid"] is False
    assert set(report["unresolved_critical_fields"]) == {"title", "business_domain"}


async def test_metadata_repair_fixes_flagged_fields(
    state: DocumentState, deps: GraphDeps
) -> None:
    state = await _through_metadata(state, deps)
    state["metadata"] = {**state["metadata"], "business_domain": None}
    state.update(await metadata_validation(state, deps))
    update = await metadata_repair(state, deps)
    assert update["metadata"]["business_domain"]
    assert update["metadata"]["attempts"] == 2


async def test_quality_blends_deterministic_and_semantic_scores(
    state: DocumentState, deps: GraphDeps
) -> None:
    state.update(await load_context(state, deps))
    update = await quality(state, deps)
    result = update["quality"]
    assert 0.0 <= result["score"] <= 1.0
    assert result["recommendation"] == QualityRecommendation.PASS.value
    assert result["deterministic_score"] > 0


async def test_quality_short_circuits_broken_extraction(
    state: DocumentState, deps: GraphDeps
) -> None:
    state["deterministic_metrics"] = {
        "page_count": 20,
        "chars_per_page": 4.0,
        "failed_page_count": 0,
        "deterministic_quality_score": 0.1,
    }
    llm_calls_before = len(getattr(deps.llm, "calls", []))
    update = await quality(state, deps)
    assert update["quality"]["recommendation"] == QualityRecommendation.REPROCESS.value
    assert update["requires_reprocessing"] is True
    assert len(getattr(deps.llm, "calls", [])) == llm_calls_before, "no LLM call when broken"


async def test_compliance_detects_pii_and_sets_disposition(
    state: DocumentState, deps: GraphDeps
) -> None:
    state.update(await load_context(state, deps))
    state.update(await classification(state, deps))
    update = await compliance(state, deps)
    result = update["compliance"]
    assert result["contains_pii"] is True
    assert {finding["type"] for finding in result["findings"]} >= {"email", "phone"}
    assert result["disposition"] in {"REDACT", "REVIEW"}


async def test_compliance_never_leaks_raw_values(
    state: DocumentState, deps: GraphDeps
) -> None:
    state.update(await load_context(state, deps))
    state.update(await classification(state, deps))
    update = await compliance(state, deps)
    for finding in update["compliance"]["findings"]:
        assert "billing@contoso.example.com" not in finding["redacted_sample"]


async def test_enrichment_preserves_extracted_metadata(
    state: DocumentState, deps: GraphDeps
) -> None:
    state = await _through_metadata(state, deps)
    original = dict(state["metadata"])
    state.update(await metadata_validation(state, deps))
    update = await enrichment(state, deps)
    assert state["metadata"] == original, "enrichment must not mutate extracted metadata"
    assert update["enrichment"]["topics"]


async def test_finalize_produces_typed_result(state: DocumentState, deps: GraphDeps) -> None:
    state = await _through_metadata(state, deps)
    state.update(await metadata_validation(state, deps))
    state.update(await quality(state, deps))
    state.update(await compliance(state, deps))
    state.update(await enrichment(state, deps))
    update = await finalize(state, deps)
    result = update["agentic_result"]
    assert result["run_id"] == state["run_id"]
    assert result["graph_version"]
    assert result["token_usage"]["llm_calls"] >= 4
    assert update["recommended_disposition"] in {d.value for d in Disposition}


class _AlwaysInvalid:
    """Model double whose output never validates."""

    model = "always-invalid"

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def structured(self, request: Any) -> Any:
        from agentic_layer.llm.client import LLMOutputError

        self.calls.append(request.prompt_name)
        raise LLMOutputError("invalid output")
