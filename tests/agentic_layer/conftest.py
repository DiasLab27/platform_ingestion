"""Shared fixtures. Offline model and local steps, against a real PostgreSQL.

Tests use the same engine as production so JSONB behaviour, constraints and
transaction semantics are exercised for real. Point them at a throwaway
database with AGENTIC_TEST_DATABASE_URL.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import text

from agentic_layer.config import Settings
from agentic_layer.dagster_handoff.emitter import build_canonicalized_event
from agentic_layer.events.publisher import InMemoryEventPublisher
from agentic_layer.events.schemas import DocumentCanonicalizedEvent
from agentic_layer.graph.deps import GraphDeps
from agentic_layer.graph.state import initial_state
from agentic_layer.llm.client import StubLLMClient
from agentic_layer.persistence.database import Database
from agentic_layer.persistence.models import Base
from agentic_layer.tools import Toolbox
from agentic_layer.workflow.container import Container, build_container

SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "sample_canonical.json"


@pytest.fixture
def sample_canonical() -> dict[str, Any]:
    return json.loads(SAMPLE.read_text(encoding="utf-8"))


@pytest.fixture
def canonical_path(tmp_path: Path, sample_canonical: dict[str, Any]) -> Path:
    path = tmp_path / "canonical.json"
    path.write_text(json.dumps(sample_canonical), encoding="utf-8")
    return path


@pytest.fixture
def write_canonical(tmp_path: Path):
    """Factory for building variant canonical documents inside a test."""

    def _write(document: dict[str, Any], name: str = "variant.json") -> Path:
        path = tmp_path / name
        path.write_text(json.dumps(document), encoding="utf-8")
        return path

    return _write


class _TestDatabaseSettings(BaseSettings):
    """Resolves AGENTIC_TEST_DATABASE_URL from the environment or `.env`."""

    model_config = SettingsConfigDict(
        env_prefix="AGENTIC_",
        env_file=Path(__file__).resolve().parents[2] / ".env",
        extra="ignore",
    )

    test_database_url: str = "postgresql+asyncpg://agentic:agentic@localhost:5432/agentic_test"


TEST_DATABASE_URL = _TestDatabaseSettings().test_database_url


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        environment="test",
        database_url=TEST_DATABASE_URL,
        checkpoint_database_url="",
        llm_provider="stub",
        document_root=tmp_path,
        otel_enabled=False,
    )


@pytest.fixture
async def clean_database(settings: Settings) -> AsyncIterator[None]:
    """Give each test an empty database; migrations run only when pending."""
    database = Database(settings.database_url)
    await database.upgrade()
    tables = ", ".join(table.name for table in Base.metadata.sorted_tables)
    async with database.engine.begin() as connection:
        await connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    await database.dispose()
    yield


@pytest.fixture
def llm() -> StubLLMClient:
    return StubLLMClient()


@pytest.fixture
def toolbox(tmp_path: Path) -> Toolbox:
    return Toolbox.build(document_root=tmp_path)


@pytest.fixture
def deps(settings: Settings, llm: StubLLMClient, toolbox: Toolbox) -> GraphDeps:
    return GraphDeps.build(settings=settings, llm=llm, toolbox=toolbox)


@pytest.fixture
def event(canonical_path: Path, sample_canonical: dict[str, Any]) -> DocumentCanonicalizedEvent:
    return build_canonicalized_event(
        canonical=sample_canonical,
        tenant_id="test-tenant",
        canonical_uri=canonical_path.as_uri(),
    )


@pytest.fixture
def state(event: DocumentCanonicalizedEvent):
    return initial_state(
        run_id=event.run_id,
        document_id=event.document_id,
        tenant_id=event.tenant_id,
        canonical_uri=event.canonical_uri,
        deterministic_quality_score=event.deterministic_quality_score,
        source_metadata=dict(event.metadata),
    )


@pytest.fixture
def transport() -> InMemoryEventPublisher:
    return InMemoryEventPublisher()


@pytest.fixture
async def container(
    clean_database: None,
    settings: Settings,
    llm: StubLLMClient,
    toolbox: Toolbox,
    transport: InMemoryEventPublisher,
) -> AsyncIterator[Container]:
    async with build_container(
        settings=settings, llm=llm, toolbox=toolbox, transport=transport
    ) as built:
        yield built
