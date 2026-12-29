"""Dagster-side handoff: turn a persisted canonical document into an event."""

from agentic_layer.dagster_handoff.emitter import (
    CanonicalizedEventEmitter,
    build_canonicalized_event,
)

__all__ = ["CanonicalizedEventEmitter", "build_canonicalized_event"]
