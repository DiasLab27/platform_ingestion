"""Canonical documents are read from disk or from below the configured remote root."""

from __future__ import annotations

import json
from pathlib import Path

import fsspec
import pytest

from agentic_layer.config import Settings
from agentic_layer.graph.deps import GraphDeps
from agentic_layer.tools.document_store import CanonicalDocumentStore, read_canonical

ROOT = "memory://documents/canonical"


@pytest.fixture(autouse=True)
def _remote_documents():
    fs = fsspec.filesystem("memory")
    fs.pipe_file("/documents/canonical/a.json", json.dumps({"document_id": "a"}).encode())
    fs.pipe_file("/documents/private/b.json", json.dumps({"document_id": "b"}).encode())
    yield
    fs.rm("/documents", recursive=True)


async def test_settings_reach_the_document_store() -> None:
    settings = Settings(environment="test", document_root=ROOT, llm_provider="stub")
    store = GraphDeps.build(settings=settings).toolbox.document_store

    assert (await store.aload(f"{ROOT}/a.json")).document_id == "a"


@pytest.mark.parametrize(
    "uri",
    [
        "memory://documents/private/b.json",
        "memory://documents/canonical-other/b.json",
        f"{ROOT}/../private/b.json",
        f"{ROOT}/a.json::memory://documents/private/b.json",
        "http://169.254.169.254/latest/meta-data",
    ],
)
def test_remote_uris_outside_the_root_are_refused(uri: str) -> None:
    with pytest.raises(ValueError, match="outside the configured document root"):
        CanonicalDocumentStore(root=ROOT).load(uri)


def test_remote_uris_are_refused_with_a_local_root(tmp_path: Path) -> None:
    for root in (None, tmp_path):
        with pytest.raises(ValueError, match="outside the configured document root"):
            read_canonical(f"{ROOT}/a.json", root=root)


def test_missing_documents_are_reported_alike(tmp_path: Path) -> None:
    for uri, root in ((f"{ROOT}/missing.json", ROOT), ("missing.json", tmp_path)):
        with pytest.raises(FileNotFoundError, match="Canonical document not found"):
            read_canonical(uri, root=root)
