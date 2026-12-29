"""The combined pipeline, from canonical JSON to an approved record."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from agentic_layer.persistence.database import Database
from data_platform import cli, inngest_send
from data_platform.pipeline import PipelineOptions, run_platform
from tests.agentic_layer.conftest import TEST_DATABASE_URL

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"


def test_cli_defaults_point_at_versioned_files() -> None:
    assert cli.DEFAULT_PDF.is_file()
    assert cli.DEFAULT_CONFIG.is_file()


async def test_skip_ingest_reaches_a_final_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    database = Database(TEST_DATABASE_URL)
    await database.upgrade()
    await database.dispose()
    monkeypatch.setenv("AGENTIC_CHECKPOINT_DATABASE_URL", "")
    canonical = EXAMPLES / "sample_canonical.json"
    document_id = json.loads(canonical.read_text(encoding="utf-8"))["document_id"]
    target = tmp_path / "canonical" / f"{document_id}.v1.canonical.json"
    target.parent.mkdir()
    shutil.copy(canonical, target)

    exit_code = await run_platform(
        PipelineOptions(
            pdf=str(cli.DEFAULT_PDF),
            document_id=document_id,
            tenant="test",
            output_dir=str(tmp_path),
            config=None,
            force_reprocess=False,
            skip_ingest=True,
            database_url=TEST_DATABASE_URL,
            llm_provider="stub",
            otel_enabled=False,
            review_decision="APPROVED",
            reviewer_id="tester",
            human_edits=None,
        )
    )

    assert exit_code == 0
    assert "status        : APPROVED" in capsys.readouterr().out


def test_inngest_send_defaults_to_the_latest_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(inngest_send, "DEFAULT_OUTPUT", tmp_path)
    (tmp_path / "canonical").mkdir()
    for version in (1, 2, 10):
        shutil.copy(
            EXAMPLES / "sample_canonical.json",
            tmp_path / "canonical" / f"sample-report.v{version}.canonical.json",
        )

    assert inngest_send.main(["--print-only"]) == 0
    assert "sample-report.v10.canonical.json" in capsys.readouterr().out
