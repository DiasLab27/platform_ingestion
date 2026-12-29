"""Tracing helpers.

Everything degrades to a no-op when OpenTelemetry is not installed or disabled,
so nodes can be instrumented unconditionally.

Telemetry rule: attributes carry ids, versions, counts and scores — never raw
document text, secrets or PII samples.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

logger = logging.getLogger(__name__)

_TRACER: Any | None = None
_ENABLED = False

_FORBIDDEN_ATTRIBUTE_HINTS = ("text", "excerpt", "content", "sample", "secret", "password")


def configure_tracing(
    *,
    enabled: bool = False,
    endpoint: str = "http://localhost:6006/v1/traces",
    service_name: str = "agentic-layer",
) -> bool:
    """Wire traces to Phoenix. Returns True when a tracer is active."""
    global _TRACER, _ENABLED
    if not enabled:
        _ENABLED = False
        return False

    try:
        from opentelemetry import trace
    except ImportError:
        logger.warning(
            "Tracing requested but OpenTelemetry is missing. "
            "Install with: pip install 'document-data-platform[observability]'"
        )
        _ENABLED = False
        return False

    try:
        from phoenix.otel import register

        provider = register(
            project_name=service_name,
            endpoint=endpoint,
            batch=False,
            verbose=False,
        )
        # Bind the tracer to THIS provider. LangGraph may later replace the
        # process-global provider; a proxy tracer would then silently drop spans.
        _TRACER = provider.get_tracer("agentic_layer")
        _ENABLED = True
        logger.info("Phoenix tracing enabled -> %s (project=%s)", endpoint, service_name)
        return True
    except Exception as exc:  # noqa: BLE001 - Phoenix SDK raises several types
        logger.warning("phoenix.otel.register failed (%s); falling back to raw OTLP", exc)

    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    except ImportError:
        _ENABLED = False
        return False

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(SimpleSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
    trace.set_tracer_provider(provider)
    _TRACER = trace.get_tracer("agentic_layer")
    _ENABLED = True
    logger.info("OTLP tracing enabled -> %s", endpoint)
    return True


def flush_tracing() -> None:
    """Push buffered spans to Phoenix before the process exits."""
    if not _ENABLED:
        return
    try:
        from opentelemetry import trace

        provider = trace.get_tracer_provider()
        force_flush = getattr(provider, "force_flush", None)
        if callable(force_flush):
            force_flush(timeout_millis=5_000)
    except Exception:  # pragma: no cover - never fail the run for telemetry
        logger.debug("Could not flush traces", exc_info=True)


class _NoopSpan:
    def set_attribute(self, key: str, value: Any) -> None:
        return None

    def record_exception(self, exc: BaseException) -> None:
        return None


def _safe_attributes(attributes: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in attributes.items()
        if not any(hint in key.lower() for hint in _FORBIDDEN_ATTRIBUTE_HINTS)
        and isinstance(value, (str, int, float, bool))
    }


@contextmanager
def span(name: str, **attributes: Any) -> Iterator[Any]:
    """Start a span if tracing is active; otherwise yield a no-op."""
    if not _ENABLED or _TRACER is None:
        yield _NoopSpan()
        return
    with _TRACER.start_as_current_span(name) as active_span:
        for key, value in _safe_attributes(attributes).items():
            active_span.set_attribute(key, value)
        try:
            yield active_span
        except Exception as exc:
            active_span.record_exception(exc)
            raise


__all__ = ["configure_tracing", "flush_tracing", "span"]
