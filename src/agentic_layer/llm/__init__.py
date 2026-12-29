"""Model abstraction: one narrow interface, two implementations."""

from agentic_layer.llm.client import (
    LLMClient,
    LLMOutputError,
    LLMRequest,
    LLMResponse,
    StubLLMClient,
    build_llm_client,
)

__all__ = [
    "LLMClient",
    "LLMOutputError",
    "LLMRequest",
    "LLMResponse",
    "StubLLMClient",
    "build_llm_client",
]
