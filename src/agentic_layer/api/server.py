"""FastAPI application.

Serves three things:

* `/api/inngest`  - the Inngest function endpoint (registered when the SDK is installed)
* `/api/reviews`  - the human review API
* `/api/search`   - search over approved documents

Run with:  uvicorn agentic_layer.api.server:app --reload
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from fastapi import FastAPI

from agentic_layer.api.review_api import router as review_router
from agentic_layer.api.search_api import router as search_router
from agentic_layer.config import get_settings
from agentic_layer.workflow.container import Container, build_container

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Hold one container (engine, graph, checkpointer) for the process lifetime."""
    async with AsyncExitStack() as stack:
        container: Container = await stack.enter_async_context(build_container())
        app.state.container = container
        if not container.settings.review_api_keys:
            logger.warning(
                "AGENTIC_REVIEW_API_KEYS is empty: the review API refuses every request. "
                "Create a key with agentic-create-key."
            )
        _register_inngest(app, container)
        logger.info("Agentic layer ready (env=%s)", container.settings.environment)
        yield
    app.state.container = None


def _register_inngest(app: FastAPI, container: Container) -> None:
    """Attach Inngest functions if the optional dependency is present."""
    try:
        import inngest.fast_api

        from agentic_layer.inngest_app.client import build_inngest_client
        from agentic_layer.inngest_app.functions import register_functions
    except ImportError:
        logger.warning(
            "Inngest SDK not installed - only the review API is served. "
            "Install with: pip install 'document-data-platform[inngest]'"
        )
        return

    client = build_inngest_client(container.settings)
    functions = register_functions(client, lambda: app.state.container)
    inngest.fast_api.serve(app, client, functions)
    app.state.inngest_client = client
    logger.info("Registered %s Inngest functions", len(functions))


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="Agentic Intelligence Layer",
        version="0.1.0",
        description="Dagster handoff -> Inngest workflow -> LangGraph reasoning",
        lifespan=lifespan,
    )
    app.include_router(review_router)
    app.include_router(search_router)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "environment": settings.environment,
            "llm_provider": settings.llm_provider,
        }

    return app


app = create_app()

__all__ = ["app", "create_app"]
