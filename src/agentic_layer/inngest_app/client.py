"""Inngest client construction."""

from __future__ import annotations

from typing import Any

from agentic_layer.config import Settings, get_settings


def build_inngest_client(settings: Settings | None = None) -> Any:
    """Create the Inngest client. Requires: pip install 'document-data-platform[inngest]'."""
    try:
        import inngest
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "inngest is not installed. Install with: pip install 'document-data-platform[inngest]'"
        ) from exc

    resolved = settings or get_settings()
    return inngest.Inngest(
        app_id=resolved.inngest_app_id,
        is_production=not resolved.inngest_dev,
        event_key=resolved.inngest_event_key or None,
        signing_key=resolved.inngest_signing_key or None,
        # Workflow steps must send events to the same place as InngestEventPublisher.
        event_api_base_url=None if resolved.inngest_dev else resolved.inngest_base_url,
    )


__all__ = ["build_inngest_client"]
