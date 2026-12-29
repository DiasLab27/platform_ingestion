"""LangGraph checkpointing.

Postgres in production (durable, resumable, inspectable); in-memory when no
checkpoint URL is configured so tests and the demo need no services.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from agentic_layer.config import Settings

logger = logging.getLogger(__name__)


@asynccontextmanager
async def checkpointer_context(settings: Settings) -> AsyncIterator[Any]:
    """Yield a checkpointer, setting up Postgres tables on first use."""
    url = settings.checkpoint_database_url.strip()
    if not url:
        from langgraph.checkpoint.memory import MemorySaver

        logger.info("Using in-memory LangGraph checkpointer")
        yield MemorySaver()
        return

    try:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "Postgres checkpointing requires langgraph-checkpoint-postgres; "
            "reinstall the package: pip install -e ."
        ) from exc

    async with AsyncPostgresSaver.from_conn_string(url) as checkpointer:
        await checkpointer.setup()
        logger.info("Using Postgres LangGraph checkpointer")
        yield checkpointer


__all__ = ["checkpointer_context"]
