"""LLM client.

Two implementations behind one interface:

* `StubLLMClient`  - deterministic, offline, no API key. Used by tests, the local
  demo and CI. It produces genuinely schema-valid outputs from simple heuristics.
* `OpenAILLMClient` - real structured-output calls, still validated by Pydantic.

Malformed model output raises `LLMOutputError`; the *node* decides whether to
retry, because bounded semantic/validation loops are LangGraph's responsibility.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from agentic_layer.llm.prompts import PromptName, render
from agentic_layer.schemas.llm_outputs import (
    ClassificationDraft,
    ComplianceAssessment,
    EnrichmentDraft,
    EntityDraft,
    MetadataDraft,
    QualityAssessment,
)
from agentic_layer.schemas.results import TokenUsage
from agentic_layer.versions import PROMPT_VERSION

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

# USD per 1K tokens; extend as models are added.
_PRICES: dict[str, tuple[float, float]] = {
    "gpt-4o-mini": (0.00015, 0.0006),
    "gpt-4o": (0.0025, 0.01),
    "stub": (0.0, 0.0),
}


class LLMOutputError(RuntimeError):
    """Model returned something that does not satisfy the requested schema."""


@dataclass(slots=True)
class LLMRequest[T: BaseModel]:
    prompt_name: str
    schema: type[T]
    context: dict[str, Any] = field(default_factory=dict)
    temperature: float = 0.0
    repair_hint: str | None = None


@dataclass(slots=True)
class LLMResponse[T: BaseModel]:
    output: T
    usage: TokenUsage
    model: str
    prompt_version: str = PROMPT_VERSION
    latency_ms: int = 0


class LLMClient(Protocol):
    model: str

    async def structured[T: BaseModel](self, request: LLMRequest[T]) -> LLMResponse[T]: ...


def _estimate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    prompt_price, completion_price = _PRICES.get(model, (0.0, 0.0))
    return round(
        (prompt_tokens / 1000) * prompt_price + (completion_tokens / 1000) * completion_price, 6
    )


# ---------------------------------------------------------------------------
# Deterministic offline model
# ---------------------------------------------------------------------------
_DATE = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{2,4}|"
    r"(?:January|February|March|April|May|June|July|August|September|October|"
    r"November|December)\s+\d{1,2},?\s+\d{4}|FY\s?\d{4})\b"
)
_ORG = re.compile(r"\b[A-Z][A-Za-z&.\-]+(?:\s+[A-Z][A-Za-z&.\-]+)*\s+(?:Inc|Ltd|LLC|GmbH|Corp)\b")
_STOPWORDS = frozenset(
    ["the", "and", "for", "with", "that", "this", "from", "have", "been", "will", "not", "are", "was", "were", "which", "their", "they", "our", "its", "into", "than", "then", "such", "other", "more", "some", "can", "may", "also"]
)


class StubLLMClient:
    """Rule-based stand-in that satisfies the same contract as a real model.

    It is intentionally simple and fully deterministic: identical input always
    yields identical output, which makes idempotency and replay tests meaningful.
    """

    model = "stub"

    def __init__(self, *, fail_prompts: set[str] | None = None) -> None:
        self._fail_prompts = fail_prompts or set()
        self.calls: list[str] = []

    async def structured(self, request: LLMRequest[T]) -> LLMResponse[T]:
        started = time.perf_counter()
        self.calls.append(request.prompt_name)
        # Simulate malformed output once per configured prompt, to exercise
        # node-level validation retries.
        if request.prompt_name in self._fail_prompts:
            self._fail_prompts.discard(request.prompt_name)
            raise LLMOutputError(f"stub: forced invalid output for {request.prompt_name}")

        system, user = render(request.prompt_name, **_render_values(request.context))
        payload = _STUB_HANDLERS[request.prompt_name](request.context)
        try:
            output = request.schema.model_validate(payload)
        except ValidationError as exc:  # pragma: no cover - guards handler drift
            raise LLMOutputError(str(exc)) from exc

        prompt_tokens = max(1, (len(system) + len(user)) // 4)
        completion_tokens = max(1, len(json.dumps(payload)) // 4)
        return LLMResponse(
            output=output,
            usage=TokenUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
                cost_usd=0.0,
                llm_calls=1,
            ),
            model=self.model,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )


def _render_values(context: dict[str, Any]) -> dict[str, Any]:
    """Prompt templates need every placeholder present, even when empty."""
    defaults = {
        "taxonomy": "",
        "taxonomy_hits": "",
        "excerpt": "",
        "document_type": "unknown",
        "sections": "",
        "previous": "",
        "issues": "",
        "resolutions": "",
        "metrics": "",
        "candidates": "",
        "classification": "",
        "metadata": "",
        "resolved_entities": "",
        "related": "",
    }
    for key, value in context.items():
        if key in defaults:
            defaults[key] = value if isinstance(value, str) else json.dumps(value, default=str)
    return defaults


def _stub_classification(context: dict[str, Any]) -> dict[str, Any]:
    hits = context.get("taxonomy_hits") or []
    excerpt = str(context.get("excerpt", ""))
    if hits:
        best = hits[0]
        matched = len(best.get("matched_keywords", []))
        confidence = min(0.95, 0.55 + 0.12 * matched)
        return ClassificationDraft(
            document_type=best["document_type"],
            category=best["category"],
            tags=list(best.get("matched_keywords", []))[:5],
            confidence=round(confidence, 4),
            evidence=[kw for kw in best.get("matched_keywords", [])][:3],
        ).model_dump()
    return ClassificationDraft(
        document_type="unknown",
        category="uncategorized",
        tags=[],
        confidence=0.3,
        evidence=[excerpt[:80]] if excerpt else [],
    ).model_dump()


def _stub_metadata(context: dict[str, Any]) -> dict[str, Any]:
    excerpt = str(context.get("excerpt", ""))
    sections = context.get("sections") or []
    title = context.get("source_title") or (sections[0] if sections else None)
    if not title and excerpt:
        title = excerpt.strip().splitlines()[0][:120]
    entities = [
        EntityDraft(name=name.strip(), entity_type="organization")
        for name in dict.fromkeys(_ORG.findall(excerpt))
    ][:10]
    for known in context.get("known_organizations", []) or []:
        if known.lower() in excerpt.lower() and all(
            entity.name.lower() != known.lower() for entity in entities
        ):
            entities.append(EntityDraft(name=known, entity_type="organization"))
    dates = list(dict.fromkeys(_DATE.findall(excerpt)))[:10]
    filled = sum(bool(value) for value in (title, entities, dates))
    return MetadataDraft(
        title=title,
        business_domain=context.get("business_domain") or context.get("category"),
        department=None,
        owner=None,
        language=context.get("language") or "en",
        entities=entities,
        dates=dates,
        products=[],
        locations=[],
        confidence=round(min(0.92, 0.35 + 0.18 * filled), 4),
    ).model_dump()


def _stub_metadata_repair(context: dict[str, Any]) -> dict[str, Any]:
    previous = dict(context.get("previous") or {})
    # `previous` is a full MetadataResult; narrow it back to what a model may emit.
    previous["entities"] = [
        {key: value for key, value in entity.items() if key in EntityDraft.model_fields}
        for entity in previous.get("entities") or []
    ]
    draft = MetadataDraft.model_validate(
        {key: value for key, value in previous.items() if key in MetadataDraft.model_fields}
    )
    issues = context.get("issues") or []
    fixed = draft.model_dump()
    for issue in issues:
        field_name = issue.get("field") if isinstance(issue, dict) else None
        if field_name == "title" and not fixed.get("title"):
            fixed["title"] = str(context.get("fallback_title") or "Untitled document")
        if field_name == "business_domain" and not fixed.get("business_domain"):
            fixed["business_domain"] = str(context.get("category") or "uncategorized")
        if field_name == "language" and not fixed.get("language"):
            fixed["language"] = "en"
    resolutions = context.get("resolutions") or []
    resolved_names = {
        item.get("canonical_name", "").lower() for item in resolutions if item.get("resolved")
    }
    for entity in fixed.get("entities", []):
        if entity["name"].lower() in resolved_names:
            entity["entity_type"] = "organization"
    fixed["confidence"] = round(min(0.95, float(fixed.get("confidence", 0.5)) + 0.2), 4)
    return fixed


def _stub_quality(context: dict[str, Any]) -> dict[str, Any]:
    metrics = context.get("metrics") or {}
    excerpt = str(context.get("excerpt", ""))
    deterministic = float(metrics.get("deterministic_quality_score", 0.7))
    empty_ratio = float(metrics.get("empty_page_ratio", 0.0))
    ocr_ratio = float(metrics.get("ocr_page_ratio", 0.0))
    chars_per_page = float(metrics.get("chars_per_page", 0.0))

    issues: list[str] = []
    ocr_problem = False
    missing = False
    if chars_per_page < 60 and metrics.get("page_count", 0):
        issues.append("very_low_text_density")
        missing = True
    if empty_ratio > 0.3:
        issues.append("many_empty_pages")
        missing = True
    if ocr_ratio > 0.5 and chars_per_page < 200:
        issues.append("ocr_output_sparse")
        ocr_problem = True
    if metrics.get("failed_page_count", 0):
        issues.append("failed_pages")
        ocr_problem = True
    garbled = sum(1 for ch in excerpt if not ch.isprintable()) / max(1, len(excerpt))
    if garbled > 0.02:
        issues.append("garbled_characters")
        ocr_problem = True
    tables_suspicious = bool(
        metrics.get("table_block_count", 0) == 0 and metrics.get("visual_asset_count", 0) > 3
    )
    if tables_suspicious:
        issues.append("tables_possibly_missed")

    semantic = 1.0 - min(0.9, 0.2 * len(issues))
    score = round(max(0.0, min(1.0, 0.5 * deterministic + 0.5 * semantic)), 4)
    if ocr_problem and score < 0.4:
        recommendation = "REPROCESS"
    elif issues and score < 0.7:
        recommendation = "HUMAN_REVIEW"
    else:
        recommendation = "PASS"
    return QualityAssessment(
        semantic_score=round(semantic, 4),
        extraction_complete=not missing,
        ocr_problem=ocr_problem,
        missing_content_suspected=missing,
        tables_suspicious=tables_suspicious,
        issues=issues,
        recommendation=recommendation,
    ).model_dump()


def _stub_compliance(context: dict[str, Any]) -> dict[str, Any]:
    candidates = context.get("candidates") or []
    confirmed: list[dict[str, Any]] = []
    false_positives: list[str] = []
    document_type = str(context.get("document_type", ""))
    for candidate in candidates:
        # Contextual judgement: IP addresses in technical manuals are not PII.
        if candidate.get("type") == "ip_address" and document_type in {
            "technical_manual",
            "research_paper",
        }:
            false_positives.append(candidate.get("redacted_sample", ""))
            continue
        confirmed.append(candidate)
    return ComplianceAssessment(
        confirmed_findings=confirmed,
        additional_findings=[],
        false_positive_samples=[sample for sample in false_positives if sample],
        notes="stub contextual review",
    ).model_dump()


def _stub_enrichment(context: dict[str, Any]) -> dict[str, Any]:
    excerpt = str(context.get("excerpt", ""))
    resolved = context.get("resolved_entities") or []
    organizations = [
        item.get("canonical_name")
        for item in resolved
        if item.get("resolved") and item.get("canonical_name")
    ]
    regions = sorted({item.get("region") for item in resolved if item.get("region")})
    words = [
        word
        for word in re.findall(r"[a-z]{4,}", excerpt.lower())
        if word not in _STOPWORDS
    ]
    topics = [word for word, _ in Counter(words).most_common(8)]
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", excerpt) if s.strip()]
    summary = " ".join(sentences[:3])[:1000]
    return EnrichmentDraft(
        organizations=[org for org in organizations if org][:50],
        products=list(context.get("products") or [])[:50],
        regions=[region for region in regions if region][:50],
        topics=topics,
        summary=summary,
    ).model_dump()


_STUB_HANDLERS = {
    PromptName.CLASSIFICATION.value: _stub_classification,
    PromptName.METADATA.value: _stub_metadata,
    PromptName.METADATA_REPAIR.value: _stub_metadata_repair,
    PromptName.QUALITY.value: _stub_quality,
    PromptName.COMPLIANCE.value: _stub_compliance,
    PromptName.ENRICHMENT.value: _stub_enrichment,
}


# ---------------------------------------------------------------------------
# Real model
# ---------------------------------------------------------------------------
class OpenAILLMClient:
    """Structured-output calls validated against the requested Pydantic schema."""

    def __init__(
        self,
        *,
        model: str = "gpt-4o-mini",
        api_key: str | None = None,
        timeout: float = 60.0,
        max_output_tokens: int = 2048,
    ) -> None:
        try:
            from openai import AsyncOpenAI
        except ImportError as exc:  # pragma: no cover
            raise ImportError(
                "openai is not installed. Install with: pip install 'agentic-layer[llm]'"
            ) from exc
        self.model = model
        self._client = AsyncOpenAI(api_key=api_key, timeout=timeout)
        self._max_output_tokens = max_output_tokens

    async def structured(self, request: LLMRequest[T]) -> LLMResponse[T]:
        system, user = render(request.prompt_name, **_render_values(request.context))
        if request.repair_hint:
            user = f"{user}\n\nPrevious attempt was rejected: {request.repair_hint}"
        started = time.perf_counter()
        completion = await self._client.chat.completions.create(
            model=self.model,
            temperature=request.temperature,
            max_tokens=self._max_output_tokens,
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": request.schema.__name__,
                    "strict": False,
                    "schema": request.schema.model_json_schema(),
                },
            },
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        )
        content = completion.choices[0].message.content or ""
        try:
            output = request.schema.model_validate_json(content)
        except ValidationError as exc:
            raise LLMOutputError(f"{request.prompt_name}: {exc.error_count()} schema error(s)") from exc
        except json.JSONDecodeError as exc:
            raise LLMOutputError(f"{request.prompt_name}: invalid JSON") from exc

        usage = completion.usage
        prompt_tokens = getattr(usage, "prompt_tokens", 0) or 0
        completion_tokens = getattr(usage, "completion_tokens", 0) or 0
        return LLMResponse(
            output=output,
            usage=TokenUsage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
                cost_usd=_estimate_cost(self.model, prompt_tokens, completion_tokens),
                llm_calls=1,
            ),
            model=self.model,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )


def build_llm_client(provider: str, *, model: str, **kwargs: Any) -> LLMClient:
    """Factory used by the runtime container."""
    if provider == "stub":
        return StubLLMClient()
    if provider == "openai":
        return OpenAILLMClient(model=model, **kwargs)
    raise ValueError(f"Unknown LLM provider: {provider!r}")


__all__ = [
    "LLMClient",
    "LLMOutputError",
    "LLMRequest",
    "LLMResponse",
    "OpenAILLMClient",
    "StubLLMClient",
    "build_llm_client",
]
