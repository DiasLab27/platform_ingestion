"""Agentic Intelligence Layer.

Ownership invariant enforced by this package:

    Dagster   -> deterministic data processing (canonicalization) + handoff event
    Inngest   -> distributed/business workflow (retries, waits, approvals, fan-out)
    LangGraph -> bounded AI reasoning (classification .. enrichment)

Every retry, pause, side effect and state transition has exactly one owner.
"""

from agentic_layer.versions import VERSIONS

__all__ = ["VERSIONS"]
