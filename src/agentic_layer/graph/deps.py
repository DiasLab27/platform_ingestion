"""Dependencies injected into every node.

Explicit constructor injection instead of globals keeps nodes unit-testable with
a stub model and an in-memory toolbox.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from agentic_layer.config import Settings, get_settings
from agentic_layer.graph.state import DocumentState
from agentic_layer.llm.client import LLMClient, StubLLMClient, build_llm_client
from agentic_layer.policy.review_policy import ReviewPolicy
from agentic_layer.tools import Toolbox
from agentic_layer.tools.base import ToolContext
from agentic_layer.tools.document_store import CanonicalDocumentStore


def _default_llm(settings: Settings) -> LLMClient:
    if settings.llm_provider == "stub":
        return StubLLMClient()
    return build_llm_client(
        settings.llm_provider,
        model=settings.llm_model,
        timeout=settings.llm_timeout_seconds,
        max_output_tokens=settings.llm_max_output_tokens,
    )


@dataclass(slots=True)
class GraphDeps:
    llm: LLMClient
    toolbox: Toolbox
    policy: ReviewPolicy
    settings: Settings = field(default_factory=get_settings)

    @classmethod
    def build(
        cls,
        *,
        settings: Settings | None = None,
        llm: LLMClient | None = None,
        toolbox: Toolbox | None = None,
        document_store: CanonicalDocumentStore | None = None,
    ) -> GraphDeps:
        resolved = settings or get_settings()
        return cls(
            llm=llm if llm is not None else _default_llm(resolved),
            toolbox=toolbox
            or Toolbox.build(
                document_root=resolved.document_root,
                storage_options=resolved.storage_options,
                document_store=document_store,
            ),
            policy=ReviewPolicy(resolved.thresholds),
            settings=resolved,
        )

    def tool_context(self, state: DocumentState) -> ToolContext:
        """Per-run identity handed to every tool call."""
        return ToolContext(
            tenant_id=state.get("tenant_id", "default"),
            run_id=state.get("run_id", ""),
            document_id=state.get("document_id", ""),
            canonical_uri=state.get("canonical_uri"),
            text_uri=state.get("text_uri"),
            timeout_seconds=self.settings.tool_timeout_seconds,
        )


__all__ = ["GraphDeps"]
