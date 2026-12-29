"""Inngest bindings (optional dependency)."""

__all__ = ["build_inngest_client", "register_functions"]


def __getattr__(name: str):  # pragma: no cover - lazy optional import
    if name == "build_inngest_client":
        from agentic_layer.inngest_app.client import build_inngest_client

        return build_inngest_client
    if name == "register_functions":
        from agentic_layer.inngest_app.functions import register_functions

        return register_functions
    raise AttributeError(name)
