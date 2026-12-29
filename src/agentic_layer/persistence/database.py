"""Async engine/session management."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from agentic_layer.persistence import migrate
from agentic_layer.persistence.models import Base


class Database:
    """Owns one engine and hands out sessions."""

    def __init__(self, url: str, *, echo: bool = False) -> None:
        self.url = url
        self._engine: AsyncEngine = create_async_engine(
            url,
            echo=echo,
            future=True,
            hide_parameters=True,  # they hold document text, which must not reach logs
        )
        self._sessionmaker = async_sessionmaker(
            self._engine, expire_on_commit=False, class_=AsyncSession
        )

    @property
    def engine(self) -> AsyncEngine:
        return self._engine

    async def upgrade(self) -> None:
        """Apply pending migrations."""
        await migrate.upgrade(self._engine)

    async def verify_schema(self) -> None:
        """Raise migrate.SchemaError unless every migration has been applied."""
        await migrate.verify_current(self._engine)

    async def drop_all(self) -> None:
        async with self._engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)
            await connection.execute(text(f"DROP TABLE IF EXISTS {migrate.VERSION_TABLE}"))

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        async with self._sessionmaker() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def dispose(self) -> None:
        await self._engine.dispose()


__all__ = ["Database"]
