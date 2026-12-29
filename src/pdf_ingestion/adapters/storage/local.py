"""Filesystem / in-memory stores for local runs and unit tests."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pdf_ingestion.domain.ids import slug
from pdf_ingestion.domain.models.canonical import CanonicalDocument
from pdf_ingestion.domain.models.result import QuarantineRecord
from pdf_ingestion.domain.models.tables import TableCsvArtifact, TableCsvExportResult
from pdf_ingestion.domain.models.visual import MarkdownArtifact, VisualAsset


class LocalVisualAssetStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "assets").mkdir(exist_ok=True)

    def save(self, asset: VisualAsset, content: bytes) -> VisualAsset:
        filename = Path(asset.content_location).name
        path = self.root / "assets" / filename
        path.write_bytes(content)
        return asset.model_copy(update={"content_location": str(path)})

    def load(self, asset_id: str) -> bytes:
        matches = list((self.root / "assets").glob(f"{asset_id}.*"))
        if not matches:
            raise FileNotFoundError(asset_id)
        return matches[0].read_bytes()

    def prune_document(self, document_id: str, keep_ids: set[str]) -> None:
        """Drop stale crops for this document so Markdown ../assets/ links stay accurate."""
        prefix = f"{slug(document_id)}-"
        assets_dir = self.root / "assets"
        if not assets_dir.exists():
            return
        for path in assets_dir.glob(f"{prefix}*"):
            if path.stem not in keep_ids:
                path.unlink(missing_ok=True)


class LocalCanonicalDocumentStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._by_idempotency: dict[str, str] = {}

    def save(self, document: CanonicalDocument) -> str:
        path = self.root / f"{document.document_id}.v{document.execution_version}.canonical.json"
        path.write_text(document.model_dump_json(indent=2), encoding="utf-8")
        # Also maintain latest pointer for the checksum+policy identity
        if document.idempotency_key:
            self._by_idempotency[document.idempotency_key] = str(path)
            idx = self.root / "idempotency_index.json"
            idx.write_text(json.dumps(self._by_idempotency, indent=2), encoding="utf-8")
        return str(path)

    def get(self, document_id: str, *, execution_version: int | None = None) -> CanonicalDocument | None:
        if execution_version is not None:
            path = self.root / f"{document_id}.v{execution_version}.canonical.json"
            if not path.exists():
                return None
            return CanonicalDocument.model_validate_json(path.read_text(encoding="utf-8"))
        matches = sorted(self.root.glob(f"{document_id}.v*.canonical.json"))
        if not matches:
            return None
        return CanonicalDocument.model_validate_json(matches[-1].read_text(encoding="utf-8"))

    def get_by_idempotency_key(self, idempotency_key: str) -> CanonicalDocument | None:
        self._load_index()
        path = self._by_idempotency.get(idempotency_key)
        if not path:
            return None
        p = Path(path)
        if not p.exists():
            return None
        return CanonicalDocument.model_validate_json(p.read_text(encoding="utf-8"))

    def _load_index(self) -> None:
        idx = self.root / "idempotency_index.json"
        if idx.exists():
            self._by_idempotency = json.loads(idx.read_text(encoding="utf-8"))


class LocalMarkdownArtifactStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, artifact: MarkdownArtifact) -> str:
        path = self.root / f"{artifact.document_id}.md"
        path.write_text(artifact.content, encoding="utf-8")
        updated = artifact.model_copy(update={"content_location": str(path)})
        meta = self.root / f"{artifact.document_id}.markdown.json"
        meta.write_text(updated.model_dump_json(indent=2), encoding="utf-8")
        return str(path)


class LocalQuarantineStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, record: QuarantineRecord) -> str:
        path = self.root / f"{record.quarantine_id}.json"
        path.write_text(record.model_dump_json(indent=2), encoding="utf-8")
        return str(path)


class LocalTableCsvStore:
    """Persist extracted tables as CSV files plus a metadata index JSON."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, export: TableCsvExportResult) -> TableCsvExportResult:
        doc_dir = self.root / export.document_id
        if doc_dir.exists():
            for stale in doc_dir.glob("*.csv"):
                stale.unlink(missing_ok=True)
            meta_stale = doc_dir / f"{export.document_id}.tables.json"
            meta_stale.unlink(missing_ok=True)
        doc_dir.mkdir(parents=True, exist_ok=True)

        saved: list[TableCsvArtifact] = []
        for artifact in export.tables:
            csv_path = doc_dir / f"{artifact.table_id}.csv"
            csv_path.write_text(artifact.csv_content, encoding="utf-8")
            saved.append(
                artifact.model_copy(
                    update={
                        "content_location": str(csv_path),
                        "relative_path": f"{export.document_id}/{artifact.table_id}.csv",
                    }
                )
            )

        index = {
            "document_id": export.document_id,
            "table_count": len(saved),
            "tables_location": str(doc_dir),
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
        meta_path = doc_dir / f"{export.document_id}.tables.json"
        meta_path.write_text(json.dumps(index, indent=2), encoding="utf-8")
        return export.model_copy(
            update={
                "tables": saved,
                "tables_location": str(doc_dir),
                "metadata_location": str(meta_path),
            }
        )


class InMemoryIdempotencyRepository:
    def __init__(self) -> None:
        self._records: dict[str, dict[str, Any]] = {}
        self._versions: dict[str, int] = {}

    def get(self, idempotency_key: str) -> dict[str, Any] | None:
        return self._records.get(idempotency_key)

    def put(self, idempotency_key: str, record: dict[str, Any]) -> None:
        self._records[idempotency_key] = record

    def next_execution_version(self, document_id: str) -> int:
        current = self._versions.get(document_id, 0) + 1
        self._versions[document_id] = current
        return current


class InMemoryAuditRepository:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def append(self, event_type: str, payload: dict[str, Any]) -> None:
        self.events.append((event_type, payload))
