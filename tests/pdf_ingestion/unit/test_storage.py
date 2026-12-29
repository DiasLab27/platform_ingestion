"""Artifact stores behave the same on local disk, in memory, on S3 and on Azure."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from urllib.parse import urlparse

import fsspec
import pytest
from pydantic import ValidationError

from pdf_ingestion.adapters.storage import (
    ArtifactRoot,
    FsspecCanonicalDocumentStore,
    FsspecIdempotencyRepository,
    FsspecVisualAssetStore,
)
from pdf_ingestion.adapters.storage.artifact_root import location_uri, resolve_location
from pdf_ingestion.config.settings import load_settings
from pdf_ingestion.domain.enums.codes import ProcessingStatus
from pdf_ingestion.domain.exceptions.taxonomy import TransientInfrastructureError
from pdf_ingestion.domain.models.request import PdfIngestionRequest
from tests.pdf_ingestion.fakes import write_fake_pdf


@pytest.fixture(params=["local", "memory", "s3", "azure"])
def output(request: pytest.FixtureRequest, tmp_path: Path) -> str:
    if request.param == "local":
        return str(tmp_path / "artifacts")
    if request.param == "memory":
        return f"memory://{uuid.uuid4().hex}"
    variable, module = {
        "s3": ("PDF_INGEST_TEST_S3_ROOT", "s3fs"),
        "azure": ("PDF_INGEST_TEST_AZURE_ROOT", "adlfs"),
    }[request.param]
    root = os.environ.get(variable)
    if not root:
        pytest.skip(f"{variable} is not set")
    pytest.importorskip(module)
    if request.param == "azure":
        fsspec.filesystem("abfs").mkdir(urlparse(root).netloc, exist_ok=True)
    return f"{root.rstrip('/')}/{uuid.uuid4().hex}"


@pytest.fixture
def process(output: str, tmp_path: Path, processor_factory):
    """Process one PDF the way a new process would: no state but the storage."""

    def _process(document_id: str = "report", *, body: bytes = b"one", force: bool = False):
        root = ArtifactRoot(output)
        canonical = FsspecCanonicalDocumentStore(root)
        processor, _ = processor_factory(
            output=root,
            idempotency=FsspecIdempotencyRepository(root, canonical_store=canonical),
        )
        pdf = write_fake_pdf(tmp_path / "source.pdf", body=body)
        return processor.process(
            PdfIngestionRequest(
                document_id=document_id, source_uri=str(pdf), force_reprocess=force
            )
        )

    return _process


def test_artifacts_are_stored_below_the_root(output, process):
    result = process()

    assert result.status == ProcessingStatus.ACCEPTED
    assert result.canonical_document_location == f"{output}/canonical/report.v1.canonical.json"
    root = ArtifactRoot(output)
    assert json.loads(root.read("canonical/report.v1.canonical.json"))["document_id"] == "report"
    assert root.read("markdown/report.md")
    assert root.names("tables/report") == ["report.tables.json"]
    assert root.read("canonical/missing.json") is None
    assert root.names("missing") == []
    assert root.keys("tables") == [
        f"tables/report/{name}" for name in root.names("tables/report")
    ]
    assert root.keys("missing") == []


def test_replay_survives_a_restart(process):
    first, second = process(), process()

    assert second.idempotent_replay
    assert second.canonical_document_location == first.canonical_document_location
    assert second.page_count == first.page_count


def test_new_content_never_overwrites_an_earlier_version(output, process):
    process()
    original = ArtifactRoot(output).read("canonical/report.v1.canonical.json")

    assert process(body=b"two").execution_version == 2
    assert process(body=b"two", force=True).execution_version == 3
    assert ArtifactRoot(output).read("canonical/report.v1.canonical.json") == original


def test_same_pdf_under_another_id_is_its_own_document(process):
    process("first")
    other = process("second")

    assert not other.idempotent_replay
    assert other.canonical_document_location.endswith("canonical/second.v1.canonical.json")


def test_replay_needs_the_stored_document(output, process):
    process()
    ArtifactRoot(output).delete("canonical/report.v1.canonical.json")

    assert not process().idempotent_replay


def test_versions_are_ordered_as_numbers_and_per_document(output):
    root = ArtifactRoot(output)
    for name in ("a.v2", "a.v10", "a.v1.v99", "ab.v50"):
        root.write(f"canonical/{name}.canonical.json", "{}")
    store = FsspecCanonicalDocumentStore(root)

    assert store.latest_version("a") == 10
    assert store.latest_location("a") == f"{output}/canonical/a.v10.canonical.json"
    assert store.latest_location("missing") is None


def test_a_version_can_only_be_written_once(output):
    root = ArtifactRoot(output)
    root.write("canonical/a.json", "first", overwrite=False)

    with pytest.raises(TransientInfrastructureError, match="already written"):
        root.write("canonical/a.json", "second", overwrite=False)
    assert root.read("canonical/a.json") == b"first"


def test_pruning_leaves_other_documents_alone(output):
    root = ArtifactRoot(output)
    names = [
        "report-p001-image-001-aaaaaaaaaa.png",
        "report-p002-image-001-bbbbbbbbbb.png",
        "report-2-p001-image-001-cccccccccc.png",
    ]
    for name in names:
        root.write(f"assets/{name}", b"png")

    FsspecVisualAssetStore(root).prune_document("report", {Path(names[0]).stem})

    assert root.names("assets") == sorted([names[0], names[2]])


def test_locations(tmp_path: Path):
    assert resolve_location("s3://bucket/a b") == "s3://bucket/a b"
    assert location_uri("s3://bucket/key") == "s3://bucket/key"
    spaced = tmp_path / "a b.json"
    assert resolve_location(spaced.as_uri()) == str(spaced)
    assert location_uri(spaced) == spaced.as_uri()


@pytest.mark.parametrize("document_id", ["../other", "a/b", "a\\b", ".."])
def test_document_id_cannot_be_a_path(document_id: str):
    with pytest.raises(ValidationError):
        PdfIngestionRequest(document_id=document_id, source_uri="x.pdf")


def test_environment_overrides_the_yaml_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    config = tmp_path / "config.yaml"
    config.write_text("output_dir: ./from-yaml\npage_render_dpi: 99\n", encoding="utf-8")
    monkeypatch.setenv("PDF_INGEST_OUTPUT_DIR", "s3://bucket/prefix")

    settings = load_settings(config)

    assert settings.output_dir == "s3://bucket/prefix"
    assert settings.page_render_dpi == 99
