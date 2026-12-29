"""Migrations: fresh installs, adoption of pre-Alembic databases, and drift."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from agentic_layer.persistence.migrate import (
    SchemaError,
    schema_differences,
    upgrade,
    verify_current,
)
from agentic_layer.persistence.models import Base
from tests.agentic_layer.conftest import TEST_DATABASE_URL


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    """An empty PostgreSQL schema, isolated from the tables other tests use."""
    schema = f"migration_{uuid.uuid4().hex}"
    engine = create_async_engine(
        TEST_DATABASE_URL, connect_args={"server_settings": {"search_path": schema}}
    )
    async with engine.begin() as connection:
        await connection.execute(text(f"CREATE SCHEMA {schema}"))
    yield engine
    async with engine.begin() as connection:
        await connection.execute(text(f"DROP SCHEMA {schema} CASCADE"))
    await engine.dispose()


async def _create_without_alembic(engine: AsyncEngine) -> None:
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
        await connection.execute(
            text("INSERT INTO emitted_events VALUES ('event-1', 'name', 'run-1', now())")
        )


async def test_fresh_database_matches_the_models(engine: AsyncEngine) -> None:
    """Fails when a model changes without a matching migration."""
    await upgrade(engine)
    await upgrade(engine)  # repeat runs are harmless
    await verify_current(engine)
    async with engine.connect() as connection:
        assert await connection.run_sync(schema_differences) == []


async def test_concurrent_upgrades_are_serialised(engine: AsyncEngine) -> None:
    await asyncio.gather(upgrade(engine), upgrade(engine), upgrade(engine))
    await verify_current(engine)


async def test_existing_database_is_adopted_with_its_data(engine: AsyncEngine) -> None:
    await _create_without_alembic(engine)
    with pytest.raises(SchemaError, match="platform-initdb"):
        await verify_current(engine)

    await upgrade(engine)

    await verify_current(engine)
    async with engine.connect() as connection:
        assert await connection.scalar(text("SELECT count(*) FROM emitted_events")) == 1


async def test_mismatched_existing_database_is_left_untouched(engine: AsyncEngine) -> None:
    await _create_without_alembic(engine)
    async with engine.begin() as connection:
        await connection.execute(text("ALTER TABLE review_tasks DROP COLUMN notes"))

    with pytest.raises(SchemaError, match="notes"):
        await upgrade(engine)

    async with engine.connect() as connection:
        assert await connection.scalar(text("SELECT to_regclass('alembic_version')")) is None


async def test_unknown_newer_version_is_refused(engine: AsyncEngine) -> None:
    await upgrade(engine)
    async with engine.begin() as connection:
        await connection.execute(text("UPDATE alembic_version SET version_num = '9999'"))
    with pytest.raises(SchemaError, match="9999"):
        await verify_current(engine)
