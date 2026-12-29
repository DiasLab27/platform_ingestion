"""Migrations: fresh installs, adoption of pre-Alembic databases, and drift."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import make_url, text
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
    """An empty database: extensions are per database, so a schema is not enough."""
    name = f"migration_{uuid.uuid4().hex}"
    server = create_async_engine(TEST_DATABASE_URL, isolation_level="AUTOCOMMIT")
    async with server.connect() as connection:
        if not await connection.scalar(
            text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
        ):
            await server.dispose()
            pytest.skip("creating databases with pgvector needs a superuser")
        await connection.execute(text(f"CREATE DATABASE {name}"))
    engine = create_async_engine(make_url(TEST_DATABASE_URL).set(database=name))
    try:
        yield engine
    finally:
        await engine.dispose()
        async with server.connect() as connection:
            await connection.execute(text(f"DROP DATABASE {name}"))
        await server.dispose()


async def _create_without_alembic(engine: AsyncEngine) -> None:
    # The tables that existed then; later migrations add the others.
    baseline = [table for table in Base.metadata.sorted_tables if table.name != "document_passages"]
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all, tables=baseline)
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


async def test_missing_permission_for_pgvector_is_explained(engine: AsyncEngine) -> None:
    role = f"limited_{uuid.uuid4().hex}"
    async with engine.begin() as connection:
        await connection.execute(text(f"CREATE ROLE {role}"))
        await connection.execute(text(f"GRANT CREATE ON SCHEMA public TO {role}"))
    limited = create_async_engine(engine.url, connect_args={"server_settings": {"role": role}})
    try:
        with pytest.raises(SchemaError, match="CREATE EXTENSION vector"):
            await upgrade(limited)
        async with engine.begin() as connection:
            assert await connection.scalar(text("SELECT to_regclass('alembic_version')")) is None
            await connection.execute(text("CREATE EXTENSION vector"))
        await upgrade(limited)  # works once an administrator has enabled it
        await verify_current(limited)
    finally:
        await limited.dispose()
        async with engine.begin() as connection:
            await connection.execute(text(f"DROP OWNED BY {role}"))
            await connection.execute(text(f"DROP ROLE {role}"))
