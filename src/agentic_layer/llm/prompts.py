"""Versioned prompt templates.

Prompt text is data, not code: bump `PROMPT_VERSION` when any template changes so
persisted results and evaluations stay comparable.
"""

from __future__ import annotations

from enum import StrEnum

from agentic_layer.versions import PROMPT_VERSION


class PromptName(StrEnum):
    CLASSIFICATION = "classification"
    METADATA = "metadata"
    METADATA_REPAIR = "metadata_repair"
    QUALITY = "quality"
    COMPLIANCE = "compliance"
    ENRICHMENT = "enrichment"


CLASSIFICATION_SYSTEM = """You classify enterprise documents.
You may only use document types from the approved taxonomy provided to you.
If none fit, answer with document_type "unknown" and a low confidence.
Return JSON matching the requested schema. Cite short verbatim evidence spans."""

CLASSIFICATION_USER = """Approved taxonomy:
{taxonomy}

Taxonomy search hits for this document:
{taxonomy_hits}

Document excerpt (may be truncated):
---
{excerpt}
---

Classify the document."""

METADATA_SYSTEM = """You extract business metadata from enterprise documents.
Only state values supported by the text. Use null rather than guessing.
Return JSON matching the requested schema."""

METADATA_USER = """Document type: {document_type}
Detected sections: {sections}

Document excerpt (may be truncated):
---
{excerpt}
---

Extract the business metadata."""

METADATA_REPAIR_SYSTEM = """You repair previously extracted document metadata.
Fix only the listed issues. Preserve every value that was not flagged.
Return JSON matching the requested schema."""

METADATA_REPAIR_USER = """Previous extraction:
{previous}

Validation issues to fix:
{issues}

Entity resolution results:
{resolutions}

Document excerpt:
---
{excerpt}
---

Return the corrected metadata."""

QUALITY_SYSTEM = """You assess whether a document was extracted correctly.
You are given deterministic ingestion metrics plus an excerpt of the extracted text.
If parsing or OCR is fundamentally broken, recommend REPROCESS.
Return JSON matching the requested schema."""

QUALITY_USER = """Deterministic ingestion metrics:
{metrics}

Extracted text excerpt:
---
{excerpt}
---

Assess extraction quality."""

COMPLIANCE_SYSTEM = """You review candidate PII/secret findings produced by deterministic scanners.
Judge whether each candidate is a true positive in context, and flag sensitive
content the scanners may have missed. Never repeat raw sensitive values.
Return JSON matching the requested schema."""

COMPLIANCE_USER = """Candidate findings from deterministic scanners:
{candidates}

Document type: {document_type}

Document excerpt:
---
{excerpt}
---

Return the contextual assessment."""

ENRICHMENT_SYSTEM = """You enrich a document record using retrieved enterprise context.
Never invent entity identifiers: only use ids provided in the context.
Return JSON matching the requested schema."""

ENRICHMENT_USER = """Classification: {classification}
Extracted metadata: {metadata}
Resolved entities: {resolved_entities}
Related documents: {related}

Document excerpt:
---
{excerpt}
---

Produce the enrichment."""

TEMPLATES: dict[str, tuple[str, str]] = {
    PromptName.CLASSIFICATION.value: (CLASSIFICATION_SYSTEM, CLASSIFICATION_USER),
    PromptName.METADATA.value: (METADATA_SYSTEM, METADATA_USER),
    PromptName.METADATA_REPAIR.value: (METADATA_REPAIR_SYSTEM, METADATA_REPAIR_USER),
    PromptName.QUALITY.value: (QUALITY_SYSTEM, QUALITY_USER),
    PromptName.COMPLIANCE.value: (COMPLIANCE_SYSTEM, COMPLIANCE_USER),
    PromptName.ENRICHMENT.value: (ENRICHMENT_SYSTEM, ENRICHMENT_USER),
}


def render(prompt_name: str, **values: object) -> tuple[str, str]:
    """Return (system, user) for a prompt name."""
    system, user = TEMPLATES[prompt_name]
    return system, user.format(**values)


__all__ = ["PROMPT_VERSION", "TEMPLATES", "PromptName", "render"]
