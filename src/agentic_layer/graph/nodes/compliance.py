"""compliance — hybrid PII/secret assessment.

Pipeline: deterministic scanners produce candidates -> the model judges them in
context -> `decide_compliance` (deterministic policy) sets the disposition. The
model never decides quarantine on its own.
"""

from __future__ import annotations

from agentic_layer.graph.deps import GraphDeps
from agentic_layer.graph.nodes.common import call_model, record_error
from agentic_layer.graph.state import DocumentState
from agentic_layer.llm.client import LLMOutputError, LLMRequest
from agentic_layer.llm.prompts import PromptName
from agentic_layer.observability.tracing import span
from agentic_layer.policy.compliance_policy import decide_compliance
from agentic_layer.schemas.llm_outputs import ComplianceAssessment
from agentic_layer.schemas.results import ComplianceFinding

SCAN_PAGE_LIMIT = 10


async def compliance(state: DocumentState, deps: GraphDeps) -> dict:
    ctx = deps.tool_context(state)
    classification = state.get("classification") or {}
    threshold = deps.settings.thresholds.compliance_risk_threshold

    with span(
        "compliance",
        run_id=state.get("run_id", ""),
        document_id=state.get("document_id", ""),
    ) as active:
        with span("pii.scan"):
            scan = await deps.toolbox.pii_scan.call(
                ctx, text=state.get("excerpt", ""), location="excerpt"
            )
        candidates: list[ComplianceFinding] = list(scan.findings)

        # Scan beyond the excerpt: compliance must not be limited to page one.
        view = await deps.toolbox.document_store.aload(state["canonical_uri"])
        for page in view.pages[:SCAN_PAGE_LIMIT]:
            text = view.page_text(page.page_number)
            if not text:
                continue
            with span("pii.scan", page=page.page_number):
                page_scan = await deps.toolbox.pii_scan.call(
                    ctx, text=text, location=f"page:{page.page_number}"
                )
            candidates.extend(page_scan.findings)

        candidates = _dedupe(candidates)
        active.set_attribute("candidate_count", len(candidates))

        if not candidates:
            result = decide_compliance([], risk_threshold=threshold)
            return {
                "compliance": result.model_dump(mode="json"),
                "candidate_findings": [],
                "status": "COMPLIANCE_CLEAR",
            }

        request = LLMRequest(
            prompt_name=PromptName.COMPLIANCE.value,
            schema=ComplianceAssessment,
            context={
                "candidates": [finding.model_dump(mode="json") for finding in candidates],
                "document_type": classification.get("document_type", "unknown"),
                "excerpt": state.get("excerpt", ""),
            },
        )
        try:
            with span("llm.call", prompt=PromptName.COMPLIANCE.value):
                assessment, usage = await call_model(deps, state, request)
        except LLMOutputError as exc:
            # Fail closed: keep every deterministic candidate.
            result = decide_compliance(candidates, risk_threshold=threshold)
            return {
                "compliance": result.model_dump(mode="json"),
                "candidate_findings": [f.model_dump(mode="json") for f in candidates],
                "node_errors": record_error(state, f"compliance: {exc}"),
                "status": "COMPLIANCE_DEGRADED",
            }

        findings = _dedupe(
            [
                *assessment.confirmed_findings,
                *[
                    finding.model_copy(update={"detector": "llm"})
                    for finding in assessment.additional_findings
                ],
            ]
        )
        # Secrets are never dismissed by contextual reasoning.
        for candidate in candidates:
            if candidate.detector == "secret" and candidate not in findings:
                findings.append(candidate)

        result = decide_compliance(findings, risk_threshold=threshold)
        active.set_attribute("risk_score", result.risk_score)
        active.set_attribute("disposition", result.disposition.value)
        return {
            "compliance": result.model_dump(mode="json"),
            "candidate_findings": [f.model_dump(mode="json") for f in candidates],
            "token_usage": usage,
            "status": "COMPLIANCE_ASSESSED",
        }


def _dedupe(findings: list[ComplianceFinding]) -> list[ComplianceFinding]:
    """The same value found in the excerpt and again on its page is one finding."""
    seen: set[tuple[str, str]] = set()
    unique: list[ComplianceFinding] = []
    for finding in findings:
        key = (finding.type, finding.redacted_sample)
        if key in seen:
            continue
        seen.add(key)
        unique.append(finding)
    return unique


__all__ = ["compliance"]
