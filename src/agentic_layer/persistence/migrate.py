"""Apply and verify database migrations.

Migrations run only through `upgrade` (the `platform-initdb` command). Services
call `verify_current` at startup and refuse to run on any other schema version.
LangGraph creates and versions its own `checkpoint*` tables.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, inspect, text
from sqlalchemy.ext.asyncio import AsyncEngine

from agentic_layer.persistence.models import Base

BASELINE = "0001"  # the schema `create_all` produced before migrations existed
VERSION_TABLE = "alembic_version"
_LOCK_ID = 7_201_544_310  # serialises concurrent `platform-initdb` runs


class SchemaError(RuntimeError):
    """The database schema cannot be used or migrated as it is."""


def include_name(name: str | None, type_: str, parent_names: Any) -> bool:
    return not (type_ == "table" and name is not None and name.startswith("checkpoint"))


def _config(connection: Connection | None = None) -> Config:
    config = Config()
    location = str(Path(__file__).parent / "migrations")
    config.set_main_option("script_location", location.replace("%", "%%"))
    config.attributes["connection"] = connection
    return config


def _heads(connection: Connection) -> tuple[set[str], set[str]]:
    """(revisions in the database, revisions this code expects)."""
    actual = set(MigrationContext.configure(connection).get_current_heads())
    return actual, set(ScriptDirectory.from_config(_config()).get_heads())


def schema_differences(connection: Connection) -> list[Any]:
    """Model/database differences, ignoring tables the models do not own."""
    context = MigrationContext.configure(connection, opts={"include_name": include_name})
    return [
        change
        for change in compare_metadata(context, Base.metadata)
        if not (isinstance(change, tuple) and change[0] == "remove_table")
        and not (
            isinstance(change, tuple)
            and change[0] == "remove_index"
            and change[1].table.name not in Base.metadata.tables
        )
    ]


def _upgrade(connection: Connection) -> None:
    connection.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": _LOCK_ID})
    config = _config(connection)
    existing = set(inspect(connection).get_table_names())
    adopting = VERSION_TABLE not in existing and bool(existing & set(Base.metadata.tables))
    if adopting:
        command.stamp(config, BASELINE)
    command.upgrade(config, "head")
    if adopting and (differences := schema_differences(connection)):
        # Raising rolls back the whole transaction, including the stamp.
        raise SchemaError(
            "Existing tables do not match the expected schema; nothing was changed. "
            f"Differences: {differences}"
        )


def _verify(connection: Connection) -> None:
    actual, expected = _heads(connection)
    if actual != expected:
        raise SchemaError(
            f"Database schema is at {sorted(actual) or 'no version'}, but this code needs "
            f"{sorted(expected)}. Run platform-initdb with the current code."
        )


async def upgrade(engine: AsyncEngine) -> None:
    """Migrate to the latest version in one transaction. Safe to run repeatedly."""
    async with engine.begin() as connection:
        await connection.run_sync(_upgrade)


async def verify_current(engine: AsyncEngine) -> None:
    """Raise SchemaError unless the database is at the version this code expects."""
    async with engine.connect() as connection:
        await connection.run_sync(_verify)


__all__ = ["SchemaError", "schema_differences", "upgrade", "verify_current"]
