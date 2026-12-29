"""Tool guardrails.

Agents never touch SQL, shells or arbitrary HTTP. They call narrow, typed tools
that run under a `ToolContext` carrying identity, tenant and authorization, with
enforced timeouts and audit logging.
"""

from __future__ import annotations

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agentic_layer.events.schemas import utc_now

logger = logging.getLogger(__name__)


class ToolError(RuntimeError):
    """Raised for denied, timed-out or failed tool invocations."""


class ToolContext(BaseModel):
    """Identity and scope for a single graph run. Passed to every tool call."""

    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    run_id: str
    document_id: str
    principal: str = "agentic-layer"
    canonical_uri: str | None = None
    text_uri: str | None = None
    permissions: frozenset[str] = frozenset({"document:read", "catalog:read", "search:read"})
    timeout_seconds: float = 15.0

    def require(self, permission: str) -> None:
        if permission not in self.permissions:
            raise ToolError(f"Permission denied: {permission} (principal={self.principal})")


class ToolCallRecord(BaseModel):
    """One audit entry. Arguments are summarized, never dumped verbatim."""

    model_config = ConfigDict(extra="forbid")

    tool: str
    tenant_id: str
    run_id: str
    document_id: str
    duration_ms: int
    ok: bool
    error: str | None = None
    argument_keys: list[str] = Field(default_factory=list)
    at: Any = Field(default_factory=utc_now)


class AuditLog:
    """In-process audit sink; swap for a durable sink in production."""

    def __init__(self) -> None:
        self.records: list[ToolCallRecord] = []

    def record(self, entry: ToolCallRecord) -> None:
        self.records.append(entry)
        logger.info(
            "tool.call tool=%s ok=%s duration_ms=%s tenant=%s",
            entry.tool,
            entry.ok,
            entry.duration_ms,
            entry.tenant_id,
        )

    def calls_for(self, tool: str) -> list[ToolCallRecord]:
        return [record for record in self.records if record.tool == tool]

    @property
    def call_count(self) -> int:
        return len(self.records)


class Tool[TIn: BaseModel, TOut: BaseModel](ABC):
    """Narrow capability with structured input and structured output."""

    name: str = "tool"
    description: str = ""
    required_permission: str = "document:read"
    input_model: type[BaseModel]
    output_model: type[BaseModel]

    def __init__(self, *, audit_log: AuditLog | None = None) -> None:
        self.audit_log = audit_log or AuditLog()

    @abstractmethod
    async def _run(self, ctx: ToolContext, payload: TIn) -> TOut:
        """Implement the capability. Never called without validation/guardrails."""

    async def call(self, ctx: ToolContext, **kwargs: Any) -> TOut:
        ctx.require(self.required_permission)
        started = time.perf_counter()
        error: str | None = None
        try:
            payload = self.input_model.model_validate(kwargs)
        except ValidationError as exc:
            error = f"invalid tool input: {exc.error_count()} error(s)"
            self._audit(ctx, list(kwargs), started, ok=False, error=error)
            raise ToolError(error) from exc
        try:
            result = await asyncio.wait_for(
                self._run(ctx, payload),  # type: ignore[arg-type]
                timeout=ctx.timeout_seconds,
            )
        except TimeoutError as exc:
            error = f"tool timeout after {ctx.timeout_seconds}s"
            self._audit(ctx, list(kwargs), started, ok=False, error=error)
            raise ToolError(error) from exc
        except ToolError:
            self._audit(ctx, list(kwargs), started, ok=False, error="tool error")
            raise
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            self._audit(ctx, list(kwargs), started, ok=False, error=error)
            raise ToolError(error) from exc
        validated = self.output_model.model_validate(
            result.model_dump() if isinstance(result, BaseModel) else result
        )
        self._audit(ctx, list(kwargs), started, ok=True, error=None)
        return validated  # type: ignore[return-value]

    def _audit(
        self,
        ctx: ToolContext,
        argument_keys: list[str],
        started: float,
        *,
        ok: bool,
        error: str | None,
    ) -> None:
        self.audit_log.record(
            ToolCallRecord(
                tool=self.name,
                tenant_id=ctx.tenant_id,
                run_id=ctx.run_id,
                document_id=ctx.document_id,
                duration_ms=int((time.perf_counter() - started) * 1000),
                ok=ok,
                error=error,
                argument_keys=argument_keys,
            )
        )


__all__ = ["AuditLog", "Tool", "ToolCallRecord", "ToolContext", "ToolError"]
