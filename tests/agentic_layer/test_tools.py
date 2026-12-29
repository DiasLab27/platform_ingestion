"""Tool contracts: guardrails, validation, auditing and scanners."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from pydantic import BaseModel

from agentic_layer.tools import Toolbox
from agentic_layer.tools.base import Tool, ToolContext, ToolError
from agentic_layer.tools.pii_scanner import redact, scan_text


def _ctx(canonical_path: Path) -> ToolContext:
    return ToolContext(
        tenant_id="t1",
        run_id="run-1",
        document_id="sample-invoice-0001",
        canonical_uri=canonical_path.as_uri(),
    )


async def test_document_pages_tool_returns_bounded_text(
    toolbox: Toolbox, canonical_path: Path
) -> None:
    result = await toolbox.get_document_pages.call(
        _ctx(canonical_path), page_numbers=[1], max_chars=200
    )
    assert result.document_id == "sample-invoice-0001"
    assert len(result.pages[0].text) <= 200
    assert result.pages[0].truncated is True


async def test_section_tool_finds_named_section(
    toolbox: Toolbox, canonical_path: Path
) -> None:
    result = await toolbox.get_document_section.call(
        _ctx(canonical_path), section="Terms and conditions"
    )
    assert result.found is True
    assert "master supply agreement" in result.text.lower()


async def test_taxonomy_search_only_returns_approved_types(toolbox: Toolbox) -> None:
    ctx = ToolContext(tenant_id="t1", run_id="r", document_id="d")
    result = await toolbox.search_taxonomy.call(
        ctx, query="invoice amount due purchase order vat"
    )
    assert result.matches
    assert result.matches[0].document_type == "invoice"


async def test_entity_resolution_rejects_weak_matches(toolbox: Toolbox) -> None:
    ctx = ToolContext(tenant_id="t1", run_id="r", document_id="d")
    strong = await toolbox.resolve_company.call(ctx, name="Contoso Ltd")
    weak = await toolbox.resolve_company.call(ctx, name="Zzzz Unknown Holdings")
    assert strong.resolved is True and strong.entity_id == "org-0001"
    assert weak.resolved is False


async def test_invalid_tool_input_is_rejected_and_audited(toolbox: Toolbox) -> None:
    ctx = ToolContext(tenant_id="t1", run_id="r", document_id="d")
    with pytest.raises(ToolError):
        await toolbox.search_taxonomy.call(ctx, query="")
    assert toolbox.audit_log.calls_for("search_taxonomy")[-1].ok is False


async def test_missing_permission_is_denied(toolbox: Toolbox) -> None:
    ctx = ToolContext(
        tenant_id="t1", run_id="r", document_id="d", permissions=frozenset({"document:read"})
    )
    with pytest.raises(ToolError, match="Permission denied"):
        await toolbox.semantic_search.call(ctx, query="anything")


async def test_tool_timeout_is_enforced() -> None:
    class SlowInput(BaseModel):
        pass

    class SlowOutput(BaseModel):
        done: bool = True

    class SlowTool(Tool[SlowInput, SlowOutput]):
        name = "slow"
        input_model = SlowInput
        output_model = SlowOutput

        async def _run(self, ctx: ToolContext, payload: SlowInput) -> SlowOutput:
            await asyncio.sleep(1)
            return SlowOutput()

    ctx = ToolContext(tenant_id="t1", run_id="r", document_id="d", timeout_seconds=0.05)
    with pytest.raises(ToolError, match="timeout"):
        await SlowTool().call(ctx)


def test_pii_scanner_detects_and_redacts() -> None:
    findings = scan_text(
        "Contact jane.doe@example.com or 415-555-0182. Key AKIAIOSFODNN7EXAMPLE. SSN 123-45-6789."
    )
    types = {finding.type for finding in findings}
    assert {"email", "phone", "aws_access_key", "ssn"} <= types
    assert all("jane.doe@example.com" not in finding.redacted_sample for finding in findings)


def test_redaction_keeps_only_edges() -> None:
    assert redact("supersecretvalue").startswith("su")
    assert redact("ab") == "**"


def test_clean_text_produces_no_findings() -> None:
    assert scan_text("Quarterly production volumes increased across all facilities.") == []
