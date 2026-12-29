"""Artifact stores over fsspec: the same layout on local disk and object storage."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from pdf_ingestion.adapters.storage.artifact_root import ArtifactRoot
from pdf_ingestion.domain.ids import slug
from pdf_ingestion.domain.models.canonical import CanonicalDocument
from pdf_ingestion.domain.models.result import QuarantineRecord
from pdf_ingestion.domain.models.tables import TableCsvArtifact, TableCsvExportResult
from pdf_ingestion.domain.models.visual import MarkdownArtifact, VisualAsset

# Length of the document slug inside asset ids, see `make_asset_id`.
_ASSET_SLUG_LENGTH = 24


class FsspecVisualAssetStore:
    def __init__(self, root: ArtifactRoot) -> None:
        self._root = root

    def save(self, asset: VisualAsset, content: bytes) -> VisualAsset:
        filename = Path(asset.content_location).name
        location = self._root.write(f"assets/{filename}", content)
        return asset.model_copy(update={"content_location": location})

    def load(self, asset_id: str) -> bytes:
        for name in self._root.names("assets", prefix=f"{asset_id}."):
            if Path(name).stem == asset_id:
                content = self._root.read(f"assets/{name}")
                if content is not None:
                    return content
        raise FileNotFoundError(asset_id)

    def prune_document(self, document_id: str, keep_ids: set[str]) -> None:
        """Drop stale crops for this document so Markdown ../assets/ links stay accurate."""
        prefix = slug(document_id)
        if len(prefix) > _ASSET_SLUG_LENGTH:
            return  # asset ids hold a shortened slug that other documents may share
        own_asset = re.compile(rf"{re.escape(prefix)}-p\d{{3,}}-")
        for name in self._root.names("assets", prefix=f"{prefix}-p"):
            if own_asset.match(name) and Path(name).stem not in keep_ids:
                self._root.delete(f"assets/{name}")


class FsspecCanonicalDocumentStore:
    """Canonical JSON, one immutable file per document and execution version."""

    def __init__(self, root: ArtifactRoot) -> None:
        self._root = root

    def save(self, document: CanonicalDocument) -> str:
        return self._root.write(
            self._key(document.document_id, document.execution_version),
            document.model_dump_json(indent=2),
            overwrite=False,
        )

    def get(
        self, document_id: str, *, execution_version: int | None = None
    ) -> CanonicalDocument | None:
        version = execution_version or self.latest_version(document_id)
        if version is None:
            return None
        content = self._root.read(self._key(document_id, version))
        return None if content is None else CanonicalDocument.model_validate_json(content)

    def latest_version(self, document_id: str) -> int | None:
        pattern = re.compile(rf"{re.escape(document_id)}\.v(\d+)\.canonical\.json")
        matches = map(pattern.fullmatch, self._root.names("canonical", prefix=f"{document_id}.v"))
        return max((int(match[1]) for match in matches if match), default=None)

    def latest_location(self, document_id: str) -> str | None:
        version = self.latest_version(document_id)
        return None if version is None else self._root.location(self._key(document_id, version))

    @staticmethod
    def _key(document_id: str, version: int) -> str:
        return f"canonical/{document_id}.v{version}.canonical.json"


class FsspecIdempotencyRepository:
    """Remembers accepted runs next to the artifacts, so replays survive restarts."""

    def __init__(self, root: ArtifactRoot, *, canonical_store: FsspecCanonicalDocumentStore) -> None:
        self._root = root
        self._canonical = canonical_store

    def get(self, document_id: str, idempotency_key: str) -> dict[str, Any] | None:
        content = self._root.read(self._key(document_id, idempotency_key))
        return None if content is None else json.loads(content)

    def put(self, document_id: str, idempotency_key: str, record: dict[str, Any]) -> None:
        self._root.write(self._key(document_id, idempotency_key), json.dumps(record, indent=2))

    def next_execution_version(self, document_id: str) -> int:
        return (self._canonical.latest_version(document_id) or 0) + 1

    @staticmethod
    def _key(document_id: str, idempotency_key: str) -> str:
        digest = hashlib.sha256(f"{document_id}|{idempotency_key}".encode()).hexdigest()
        return f"idempotency/{digest}.json"


class FsspecMarkdownArtifactStore:
    def __init__(self, root: ArtifactRoot) -> None:
        self._root = root

    def save(self, artifact: MarkdownArtifact) -> str:
        location = self._root.write(f"markdown/{artifact.document_id}.md", artifact.content)
        updated = artifact.model_copy(update={"content_location": location})
        self._root.write(
            f"markdown/{artifact.document_id}.markdown.json", updated.model_dump_json(indent=2)
        )
        return location


class FsspecQuarantineStore:
    def __init__(self, root: ArtifactRoot) -> None:
        self._root = root

    def save(self, record: QuarantineRecord) -> str:
        return self._root.write(
            f"quarantine/{record.quarantine_id}.json", record.model_dump_json(indent=2)
        )


class FsspecTableCsvStore:
    """Persist extracted tables as CSV files plus a metadata index JSON."""

    def __init__(self, root: ArtifactRoot) -> None:
        self._root = root

    def save(self, export: TableCsvExportResult) -> TableCsvExportResult:
        folder = f"tables/{export.document_id}"
        for name in self._root.names(folder):
            if name.endswith((".csv", ".tables.json")):
                self._root.delete(f"{folder}/{name}")

        saved: list[TableCsvArtifact] = []
        for artifact in export.tables:
            csv_location = self._root.write(
                f"{folder}/{artifact.table_id}.csv", artifact.csv_content
            )
            saved.append(
                artifact.model_copy(
                    update={
                        "content_location": csv_location,
                        "relative_path": f"{export.document_id}/{artifact.table_id}.csv",
                    }
                )
            )

        index = {
            "document_id": export.document_id,
            "table_count": len(saved),
            "tables_location": self._root.location(folder),
            "tables": [
                {
                    "table_id": t.table_id,
                    "block_id": t.block_id,
                    "page_number": t.page_number,
                    "sequence": t.sequence,
                    "block_type": t.block_type,
                    "ordinal": t.ordinal,
                    "csv_path": t.content_location,
                    "relative_path": t.relative_path,
                    "checksum_sha256": t.checksum_sha256,
                    "row_count": t.row_count,
                    "column_count": t.column_count,
                    "headers": t.headers,
                    "bounding_box": t.bounding_box.model_dump() if t.bounding_box else None,
                    "source_asset_id": t.source_asset_id,
                    "metadata": t.metadata,
                    "created_at": t.created_at.isoformat(),
                }
                for t in saved
            ],
        }
        metadata_location = self._root.write(
            f"{folder}/{export.document_id}.tables.json", json.dumps(index, indent=2)
        )
        return export.model_copy(
            update={
                "tables": saved,
                "tables_location": self._root.location(folder),
                "metadata_location": metadata_location,
            }
        )
