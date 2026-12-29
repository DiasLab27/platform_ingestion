"""The unattended ingest command: which files it takes, and what a run reports."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentic_layer.config import Settings
from agentic_layer.events import publisher as event_publisher
from agentic_layer.events.publisher import EventDeliveryError
from agentic_layer.production import UnsafeSettingsError
from data_platform import ingest
from pdf_ingestion.adapters.security import PatternMalwareScanner
from pdf_ingestion.adapters.sources.fsspec.adapter import FsspecSourceAdapter
from pdf_ingestion.adapters.storage import (
    ArtifactRoot,
    FsspecCanonicalDocumentStore,
    FsspecIdempotencyRepository,
)
from pdf_ingestion.config.settings import IngestionSettings
from tests.agentic_layer.conftest import TEST_DATABASE_URL, clean_database  # noqa: F401
from tests.pdf_ingestion.fakes import processor_factory, tmp_output, write_fake_pdf  # noqa: F401

INFECTED = b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        environment="test", database_url=TEST_DATABASE_URL, document_root=str(tmp_path / "root")
    )


@pytest.fixture
def inbox(settings: Settings) -> Path:
    return Path(settings.document_root) / ingest.INBOX


@pytest.fixture
def add(inbox: Path):
    def _add(name: str, body: bytes = b"content") -> Path:
        path = inbox / name
        path.parent.mkdir(parents=True, exist_ok=True)
        return write_fake_pdf(path, body=body)

    return _add


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list:
    """Events that reach Inngest."""
    events: list = []

    async def _publish(self, event, *, event_id: str) -> None:
        events.append(event)

    monkeypatch.setattr(event_publisher.InngestEventPublisher, "publish", _publish)
    return events


@pytest.fixture
def run(settings: Settings, monkeypatch: pytest.MonkeyPatch, processor_factory, clean_database):  # noqa: F811
    """Runs the command with fake parsers, but real storage, database and handoff."""
    root = ArtifactRoot(settings.document_root)
    canonical = FsspecCanonicalDocumentStore(root)
    processor, _ = processor_factory(
        source=FsspecSourceAdapter(),
        malware=PatternMalwareScanner(),
        output=root,
        idempotency=FsspecIdempotencyRepository(root, canonical_store=canonical),
    )
    monkeypatch.setattr(ingest, "build_processor", lambda _: processor)
    return lambda: ingest.ingest_waiting(settings, IngestionSettings())


def test_files_are_found_by_tenant_and_name(settings: Settings, add) -> None:
    add("acme/Report 2024.pdf")
    add("acme/a.report.PDF")
    add("beta/a.report.pdf")
    add("acme/deeper/file.pdf")
    add("Acme/file.pdf")
    add("no-tenant.pdf")
    add("acme/notes.txt")

    waiting, unusable = ingest.find_waiting(ArtifactRoot(settings.document_root))

    assert [(pdf.tenant, pdf.document_id) for pdf in waiting] == [
        ("acme", "acme.a.report"),
        ("beta", "beta.a.report"),
    ]
    assert sorted(problem.partition(":")[0] for problem in unusable) == [
        "incoming/Acme/file.pdf",
        "incoming/acme/Report 2024.pdf",
        "incoming/acme/deeper/file.pdf",
        "incoming/acme/notes.txt",
        "incoming/no-tenant.pdf",
    ]


def test_two_spellings_of_a_name_are_not_two_documents(settings: Settings, add) -> None:
    add("acme/Report.pdf")
    add("acme/report.pdf")

    waiting, unusable = ingest.find_waiting(ArtifactRoot(settings.document_root))

    assert [pdf.key for pdf in waiting] == ["incoming/acme/Report.pdf"]
    assert unusable == ["incoming/acme/report.pdf: same document ID as incoming/acme/Report.pdf"]


def test_an_empty_inbox_is_not_an_error(run, sent, capsys) -> None:
    assert run() == 0
    assert "0 succeeded, 0 failed, 0 skipped" in capsys.readouterr().out


def test_each_document_is_sent_once_for_its_tenant(run, add, sent, capsys) -> None:
    add("acme/one.pdf", b"one")
    add("beta/one.pdf", b"two")

    assert run() == 0
    assert run() == 0

    assert [(event.tenant_id, event.document_id) for event in sent] == [
        ("acme", "acme.one"),
        ("beta", "beta.one"),
    ]
    assert capsys.readouterr().out.count("unchanged") == 2

    add("acme/one.pdf", b"changed")
    assert run() == 0
    assert [event.document_id for event in sent[2:]] == ["acme.one"]


def test_one_bad_file_does_not_stop_the_others(run, add, sent, capsys) -> None:
    add("acme/a-infected.pdf", INFECTED)
    add("acme/b-clean.pdf")

    assert run() == 1

    assert [event.document_id for event in sent] == ["acme.b-clean"]
    output = capsys.readouterr().out
    assert "FAILED  incoming/acme/a-infected.pdf: rejected (MALWARE_DETECTED)" in output
    assert "1 succeeded, 1 failed, 0 skipped" in output


def test_a_failed_handoff_is_tried_again_by_the_next_run(
    run, add, sent, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    add("acme/one.pdf")

    async def _refuse(self, event, *, event_id: str) -> None:
        raise EventDeliveryError("Inngest refused the event: HTTP 503")

    with monkeypatch.context() as patch:
        patch.setattr(event_publisher.InngestEventPublisher, "publish", _refuse)
        assert run() == 1
    assert "not sent to the workflow: Inngest refused the event: HTTP 503" in capsys.readouterr().out

    assert run() == 0
    assert [event.document_id for event in sent] == ["acme.one"]


def test_production_refuses_to_run_without_a_scanner(settings: Settings) -> None:
    production = settings.model_copy(update={"environment": "production"})
    with pytest.raises(UnsafeSettingsError, match="PDFs would not be scanned"):
        ingest.ingest_waiting(production, IngestionSettings())


@pytest.mark.parametrize("ready", [True, False])
def test_the_scanner_is_stopped_even_when_the_run_fails(
    ready: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def _wait(self, timeout: float) -> None:
        calls.append("wait")
        if not ready:
            raise ingest.TransientInfrastructureError("clamd was not ready")

    def _run(*_) -> int:
        calls.append("run")
        raise UnsafeSettingsError(["something"])

    monkeypatch.setenv("PDF_INGEST_MALWARE_SCANNER", "clamd")
    monkeypatch.setattr(ingest.ClamdMalwareScanner, "wait_until_ready", _wait)
    monkeypatch.setattr(
        ingest.ClamdMalwareScanner, "shut_down", lambda self: calls.append("stop")
    )
    monkeypatch.setattr(ingest, "ingest_waiting", _run)

    assert ingest.main(["--stop-scanner"]) == 1
    assert calls == (["wait", "run", "stop"] if ready else ["wait", "stop"])
