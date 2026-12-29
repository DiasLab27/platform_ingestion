"""Taxonomy and policy lookups. Classification may only use approved values."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from agentic_layer.tools.base import Tool, ToolContext
from agentic_layer.tools.knowledge import POLICIES, TAXONOMY, TAXONOMY_VERSION


class SearchTaxonomyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=20_000)
    limit: int = Field(default=5, ge=1, le=20)


class TaxonomyMatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    document_type: str
    category: str
    taxonomy_path: list[str]
    score: float = Field(ge=0.0, le=1.0)
    matched_keywords: list[str] = Field(default_factory=list)


class SearchTaxonomyOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    matches: list[TaxonomyMatch] = Field(default_factory=list)
    taxonomy_version: str = TAXONOMY_VERSION


class SearchTaxonomyTool(Tool[SearchTaxonomyInput, SearchTaxonomyOutput]):
    name = "search_taxonomy"
    description = "Find approved taxonomy entries matching free text."
    required_permission = "catalog:read"
    input_model = SearchTaxonomyInput
    output_model = SearchTaxonomyOutput

    async def _run(self, ctx: ToolContext, payload: SearchTaxonomyInput) -> SearchTaxonomyOutput:
        haystack = payload.query.lower()
        matches: list[TaxonomyMatch] = []
        for entry in TAXONOMY:
            keywords: list[str] = entry["keywords"]
            if not keywords:
                continue
            hits = [keyword for keyword in keywords if keyword in haystack]
            if not hits:
                continue
            matches.append(
                TaxonomyMatch(
                    document_type=entry["document_type"],
                    category=entry["category"],
                    taxonomy_path=list(entry["path"]),
                    score=round(min(1.0, len(hits) / max(2, len(keywords)) + 0.25), 4),
                    matched_keywords=hits[:10],
                )
            )
        matches.sort(key=lambda match: match.score, reverse=True)
        return SearchTaxonomyOutput(matches=matches[: payload.limit])


class LookupPolicyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    policy_id: str = Field(min_length=1, max_length=100)


class LookupPolicyOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    found: bool = False
    policy_id: str = ""
    title: str = ""
    summary: str = ""
    mandatory_review_severities: list[str] = Field(default_factory=list)
    version: str = ""


class LookupPolicyTool(Tool[LookupPolicyInput, LookupPolicyOutput]):
    name = "lookup_policy"
    description = "Fetch an approved governance policy by id."
    required_permission = "catalog:read"
    input_model = LookupPolicyInput
    output_model = LookupPolicyOutput

    async def _run(self, ctx: ToolContext, payload: LookupPolicyInput) -> LookupPolicyOutput:
        policy = POLICIES.get(payload.policy_id)
        if policy is None:
            return LookupPolicyOutput(found=False, policy_id=payload.policy_id)
        return LookupPolicyOutput(found=True, **policy)


__all__ = [
    "LookupPolicyOutput",
    "LookupPolicyTool",
    "SearchTaxonomyOutput",
    "SearchTaxonomyTool",
    "TaxonomyMatch",
]
