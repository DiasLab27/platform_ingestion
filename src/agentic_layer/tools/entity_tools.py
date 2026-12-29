"""Entity resolution against master data. Used to validate extracted metadata."""

from __future__ import annotations

from difflib import SequenceMatcher

from pydantic import BaseModel, ConfigDict, Field

from agentic_layer.tools.base import Tool, ToolContext
from agentic_layer.tools.knowledge import COMPANIES, REGIONS, SUPPLIERS


def _similarity(left: str, right: str) -> float:
    return SequenceMatcher(None, left.lower().strip(), right.lower().strip()).ratio()


def _best_match(name: str, records: list[dict]) -> tuple[dict | None, float]:
    best: dict | None = None
    best_score = 0.0
    for record in records:
        candidates = [record["name"], *record.get("aliases", [])]
        score = max(_similarity(name, candidate) for candidate in candidates)
        if score > best_score:
            best, best_score = record, score
    return best, round(best_score, 4)


class ResolveInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=200)
    min_score: float = Field(default=0.82, ge=0.0, le=1.0)


class ResolveCompanyOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolved: bool = False
    entity_id: str | None = None
    canonical_name: str | None = None
    industry: str | None = None
    country: str | None = None
    region: str | None = None
    score: float = 0.0


class ResolveCompanyTool(Tool[ResolveInput, ResolveCompanyOutput]):
    name = "resolve_company"
    description = "Resolve an organization name against the company master list."
    required_permission = "catalog:read"
    input_model = ResolveInput
    output_model = ResolveCompanyOutput

    async def _run(self, ctx: ToolContext, payload: ResolveInput) -> ResolveCompanyOutput:
        record, score = _best_match(payload.name, COMPANIES)
        if record is None or score < payload.min_score:
            return ResolveCompanyOutput(resolved=False, score=score)
        return ResolveCompanyOutput(
            resolved=True,
            entity_id=record["id"],
            canonical_name=record["name"],
            industry=record.get("industry"),
            country=record.get("country"),
            region=REGIONS.get(record.get("country", ""), None),
            score=score,
        )


class ResolveSupplierOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    resolved: bool = False
    supplier_id: str | None = None
    canonical_name: str | None = None
    status: str | None = None
    risk_tier: str | None = None
    score: float = 0.0


class ResolveSupplierTool(Tool[ResolveInput, ResolveSupplierOutput]):
    name = "resolve_supplier"
    description = "Resolve a supplier name against the supplier master list."
    required_permission = "catalog:read"
    input_model = ResolveInput
    output_model = ResolveSupplierOutput

    async def _run(self, ctx: ToolContext, payload: ResolveInput) -> ResolveSupplierOutput:
        record, score = _best_match(payload.name, SUPPLIERS)
        if record is None or score < payload.min_score:
            return ResolveSupplierOutput(resolved=False, score=score)
        return ResolveSupplierOutput(
            resolved=True,
            supplier_id=record["id"],
            canonical_name=record["name"],
            status=record.get("status"),
            risk_tier=record.get("risk_tier"),
            score=score,
        )


class GeographyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    country_code: str = Field(min_length=2, max_length=3)


class GeographyOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    country_code: str
    region: str | None = None
    found: bool = False


class LookupGeographyTool(Tool[GeographyInput, GeographyOutput]):
    name = "lookup_geography"
    description = "Map a country code to an enterprise region."
    required_permission = "catalog:read"
    input_model = GeographyInput
    output_model = GeographyOutput

    async def _run(self, ctx: ToolContext, payload: GeographyInput) -> GeographyOutput:
        region = REGIONS.get(payload.country_code.upper())
        return GeographyOutput(
            country_code=payload.country_code.upper(), region=region, found=region is not None
        )


__all__ = [
    "LookupGeographyTool",
    "ResolveCompanyOutput",
    "ResolveCompanyTool",
    "ResolveSupplierOutput",
    "ResolveSupplierTool",
]
