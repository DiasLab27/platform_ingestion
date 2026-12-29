"""Versioned identities recorded on every persisted row and telemetry span.

Bump the relevant constant whenever behaviour changes; downstream reprocessing and
evaluation comparisons rely on these being accurate.
"""

from __future__ import annotations

from pydantic import BaseModel

PIPELINE_VERSION = "1.0.0"
"""Deterministic ingestion contract this layer consumes (Dagster side)."""

GRAPH_VERSION = "1.0.0"
"""LangGraph topology version."""

AGENT_VERSION = "1.0.0"
"""Node implementation version."""

PROMPT_VERSION = "1.0.0"
"""Prompt template version."""

POLICY_VERSION = "1.0.0"
"""Deterministic review/compliance policy version."""

TAXONOMY_VERSION = "2024.1"
"""Enterprise taxonomy snapshot version."""

SCHEMA_VERSION = "1.0.0"
"""Event and result schema version."""


class VersionSet(BaseModel):
    """Immutable bundle of versions stamped onto runs, results and spans."""

    pipeline_version: str = PIPELINE_VERSION
    graph_version: str = GRAPH_VERSION
    agent_version: str = AGENT_VERSION
    prompt_version: str = PROMPT_VERSION
    policy_version: str = POLICY_VERSION
    taxonomy_version: str = TAXONOMY_VERSION
    schema_version: str = SCHEMA_VERSION


VERSIONS = VersionSet()

__all__ = [
    "AGENT_VERSION",
    "GRAPH_VERSION",
    "PIPELINE_VERSION",
    "POLICY_VERSION",
    "PROMPT_VERSION",
    "SCHEMA_VERSION",
    "TAXONOMY_VERSION",
    "VERSIONS",
    "VersionSet",
]
