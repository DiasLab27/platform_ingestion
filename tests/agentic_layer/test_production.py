"""Production mode: unsafe settings, signed Inngest requests and secrets in errors."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from agentic_layer.api import server
from agentic_layer.config import ReviewApiKey, Settings
from agentic_layer.events.publisher import EventDeliveryError, InngestEventPublisher
from agentic_layer.events.schemas import DocumentCanonicalizedEvent
from agentic_layer.production import (
    UnsafeSettingsError,
    handoff_problems,
    refuse_demo_in_production,
    require_safe,
    service_problems,
)
from agentic_layer.rate_limit import RateLimiter
from data_platform import cli, inngest_send

ENVIRON = {"OPENAI_API_KEY": "sk-test"}
SIGNING_KEY = "signkey-prod-" + "ab" * 32


def _key(**overrides: Any) -> ReviewApiKey:
    values = {
        "reviewer_id": "jane",
        "tenant_id": "acme",
        "key_sha256": "0" * 64,
        "expires_at": datetime.now(UTC) + timedelta(days=30),
    }
    return ReviewApiKey(**(values | overrides))


def _production(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "environment": "production",
        "database_url": "postgresql+asyncpg://app:long-random-password@db:5432/app?ssl=require",
        "checkpoint_database_url": "postgresql://app:long-random-password@db/app?sslmode=require",
        "llm_provider": "openai",
        "embedding_provider": "hash",
        "inngest_dev": False,
        "inngest_base_url": "https://inn.gs",
        "inngest_event_key": "event-key",
        "inngest_signing_key": SIGNING_KEY,
        "document_root": "s3://bucket/platform",
        "review_api_keys": [_key()],
    }
    return Settings(_env_file=None, **(values | overrides))


def test_safe_settings_are_accepted() -> None:
    settings = _production()
    assert service_problems(settings, ENVIRON) == []
    require_safe(settings, [])


@pytest.mark.parametrize(
    ("overrides", "environ", "expected"),
    [
        ({"database_url": "postgresql+asyncpg://a:short@db/a"}, {}, "AGENTIC_DATABASE_URL has"),
        (
            {"database_url": "postgresql+asyncpg://same-long-name:same-long-name@db/a"},
            {},
            "AGENTIC_DATABASE_URL has",
        ),
        ({"database_url": "not a url"}, {}, "AGENTIC_DATABASE_URL is not"),
        (
            {"checkpoint_database_url": "host=db user=app password=short"},
            {},
            "AGENTIC_CHECKPOINT_DATABASE_URL has",
        ),
        ({"checkpoint_database_url": " "}, {}, "AGENTIC_CHECKPOINT_DATABASE_URL is empty"),
        ({"inngest_dev": True}, {}, "AGENTIC_INNGEST_DEV"),
        ({}, {"INNGEST_DEV": "http://inngest:8288"}, "INNGEST_DEV must not"),
        ({"inngest_base_url": "http://localhost:8288"}, {}, "AGENTIC_INNGEST_BASE_URL"),
        ({"inngest_event_key": ""}, {}, "AGENTIC_INNGEST_EVENT_KEY"),
        ({"inngest_signing_key": "short"}, {}, "AGENTIC_INNGEST_SIGNING_KEY"),
        ({"llm_provider": "stub"}, {}, "AGENTIC_LLM_PROVIDER"),
        ({}, {"OPENAI_API_KEY": ""}, "OPENAI_API_KEY"),
        ({"document_root": "./output"}, {}, "AGENTIC_DOCUMENT_ROOT"),
        ({"review_api_keys": []}, {}, "AGENTIC_REVIEW_API_KEYS is empty"),
        ({"review_api_keys": [_key(expires_at=None)]}, {}, "'jane' has no expires_at"),
    ],
)
def test_each_unsafe_setting_is_reported(
    overrides: dict[str, Any], environ: dict[str, str], expected: str
) -> None:
    problems = service_problems(_production(**overrides), ENVIRON | environ)
    assert len(problems) == 1
    assert expected in problems[0]


def test_a_database_login_without_password_is_accepted() -> None:
    settings = _production(database_url="postgresql+asyncpg://app@db/app")
    assert handoff_problems(settings) == []


def test_an_expired_key_does_not_prevent_a_restart() -> None:
    settings = _production(review_api_keys=[_key(expires_at=datetime(2020, 1, 1, tzinfo=UTC))])
    assert service_problems(settings, ENVIRON) == []


def test_all_problems_are_reported_without_values() -> None:
    settings = Settings(
        _env_file=None,
        environment="production",
        database_url="postgresql+asyncpg://app:hunter2@db/app",
        checkpoint_database_url="postgresql://app:hunter2@db/app",
        inngest_signing_key="tiny-secret",
    )
    with pytest.raises(UnsafeSettingsError) as caught:
        require_safe(settings, service_problems(settings, {}))
    assert len(caught.value.problems) == 9
    assert "hunter2" not in str(caught.value)
    assert "tiny-secret" not in str(caught.value)


def test_local_settings_are_not_checked() -> None:
    settings = Settings(_env_file=None, environment="local")
    require_safe(settings, service_problems(settings, {}))


def test_a_misspelled_environment_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, environment="prod")  # type: ignore[arg-type]


async def test_the_api_refuses_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "get_settings", lambda: _production(inngest_dev=True))
    app = server.create_app()
    with pytest.raises(UnsafeSettingsError, match="AGENTIC_INNGEST_DEV"):
        async with server.lifespan(app):
            pass


async def test_public_routes_reveal_nothing_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server, "get_settings", _production)
    transport = httpx.ASGITransport(app=server.create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        assert (await client.get("/health")).json() == {"status": "ok"}
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert (await client.get(path)).status_code == 404


async def test_unsigned_inngest_requests_are_refused(settings: Settings) -> None:
    pytest.importorskip("inngest")
    from types import SimpleNamespace

    from fastapi import FastAPI
    from inngest._internal.net import sign_request

    signed = settings.model_copy(
        update={
            "inngest_dev": False,
            "inngest_base_url": "https://inngest.example",
            "inngest_signing_key": SIGNING_KEY,
        }
    )
    app = FastAPI()
    server._register_inngest(app, SimpleNamespace(settings=signed))  # type: ignore[arg-type]
    assert app.state.inngest_client.event_api_origin.rstrip("/") == "https://inngest.example"

    call = "/api/inngest?fnId=agentic-layer-agentic-pipeline&stepId=step"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        unsigned = [
            await client.post(call, json={}),
            await client.put("/api/inngest", json={}),
            await client.get("/api/inngest"),
        ]
        assert [response.status_code for response in unsigned] == [401, 401, 401]

        wrong = {"X-Inngest-Signature": str(sign_request(b"{}", "signkey-prod-" + "cd" * 32))}
        assert (await client.post(call, content=b"{}", headers=wrong)).status_code == 401
        right = {"X-Inngest-Signature": str(sign_request(b"{}", SIGNING_KEY))}
        assert (await client.post(call, content=b"{}", headers=right)).status_code != 401


@pytest.mark.parametrize("failure", ["refused", "unreachable"])
async def test_delivery_errors_do_not_reveal_the_event_key(
    failure: str, event: DocumentCanonicalizedEvent, caplog: pytest.LogCaptureFixture
) -> None:
    def _respond(request: httpx.Request) -> httpx.Response:
        if failure == "unreachable":
            raise httpx.ConnectError(f"no route to {request.url}")
        return httpx.Response(401)

    caplog.set_level(logging.INFO)
    async with httpx.AsyncClient(transport=httpx.MockTransport(_respond)) as client:
        publisher = InngestEventPublisher(
            base_url="https://inn.gs", event_key="secret-event-key", client=client
        )
        with pytest.raises(EventDeliveryError) as caught:
            await publisher.publish(event, event_id="id")
    assert "secret-event-key" not in str(caught.value) + caplog.text
    assert caught.value.__cause__ is None


def test_demo_commands_refuse_production(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIC_ENVIRONMENT", "production")
    with pytest.raises(SystemExit, match="simulates the reviewer"):
        cli.main([])
    monkeypatch.setenv("AGENTIC_ENVIRONMENT", "local")
    refuse_demo_in_production("platform-run")


def test_inngest_send_checks_production_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIC_ENVIRONMENT", "production")
    with pytest.raises(SystemExit, match="AGENTIC_INNGEST_BASE_URL"):
        inngest_send.main(["--inngest-url", "http://localhost:8288"])


def test_dagster_ingestion_requires_malware_scanning(monkeypatch: pytest.MonkeyPatch) -> None:
    dagster = pytest.importorskip("dagster")
    pytest.importorskip("docling")
    from agentic_layer import config
    from data_platform import dagster_defs

    monkeypatch.setattr(config, "get_settings", _production)
    monkeypatch.setenv("PDF_INGEST_MALWARE_SCANNER", "none")
    with pytest.raises(UnsafeSettingsError, match="PDF_INGEST_MALWARE_SCANNER"):
        dagster_defs.canonical_pdf_document(dagster.build_op_context())


def test_rate_limiter_refills_steadily_and_separates_callers() -> None:
    now = 0.0
    limiter = RateLimiter(2, clock=lambda: now)
    assert [limiter.retry_after("a") for _ in range(3)] == [None, None, 30]
    assert limiter.retry_after("b") is None

    now = 29.0
    assert limiter.retry_after("a") == 1
    now = 30.0
    assert limiter.retry_after("a") is None
    assert limiter.retry_after("a") == 30

    now = 10_000.0  # never more than one minute's allowance
    assert [limiter.retry_after("a") for _ in range(3)] == [None, None, 30]
