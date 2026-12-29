"""
Delta Lake persistence contracts and adapters.

CanonicalDocument is persisted independently of Markdown so Markdown can be
regenerated without reparsing the PDF.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from pdf_ingestion.domain.models.canonical import CanonicalDocument
from pdf_ingestion.domain.models.result import QuarantineRecord
from pdf_ingestion.domain.models.visual import VisualAsset

logger = logging.getLogger(__name__)


def delta_table_contracts() -> dict[str, list[tuple[str, str]]]:
    """Logical schemas for separate Delta tables."""
    return {
        "documents": [
            ("document_id", "string"),
            ("source_checksum_sha256", "string"),
            ("contract_version", "string"),
            ("parser_policy_version", "string"),
            ("processing_run_id", "string"),
            ("execution_version", "int"),
            ("idempotency_key", "string"),
            ("primary_parser", "string"),
            ("page_count", "int"),
            ("quality_outcome", "string"),
            ("canonical_json", "string"),
            ("created_at", "timestamp"),
        ],
        "document_blocks": [
            ("document_id", "string"),
            ("block_id", "string"),
            ("page_number", "int"),
            ("sequence", "int"),
            ("block_type", "string"),
            ("text", "string"),
            ("bounding_box_json", "string"),
            ("confidence", "double"),
            ("extraction_method", "string"),
            ("parser_or_engine", "string"),
            ("source_asset_id", "string"),
            ("processing_run_id", "string"),
        ],
        "extracted_fields": [
            ("document_id", "string"),
            ("field_name", "string"),
            ("field_value", "string"),
            ("page_number", "int"),
            ("confidence", "double"),
            ("processing_run_id", "string"),
        ],
        "visual_assets": [
            ("asset_id", "string"),
            ("document_id", "string"),
            ("page_number", "int"),
            ("asset_type", "string"),
            ("content_location", "string"),
            ("checksum_sha256", "string"),
            ("caption", "string"),
            ("surrounding_text", "string"),
            ("bounding_box_json", "string"),
            ("processing_run_id", "string"),
        ],
        "processing_attempts": [
            ("document_id", "string"),
            ("processing_run_id", "string"),
            ("parser_or_engine_name", "string"),
            ("attempt_number", "int"),
            ("page_number", "int"),
            ("status", "string"),
            ("duration_ms", "int"),
            ("error_code", "string"),
            ("sanitised_error_message", "string"),
        ],
        "quality_results": [
            ("document_id", "string"),
            ("processing_run_id", "string"),
            ("rule_id", "string"),
            ("severity", "string"),
            ("passed", "boolean"),
            ("measured_value", "string"),
            ("threshold", "string"),
            ("diagnostic_message", "string"),
            ("outcome", "string"),
        ],
        "quarantine": [
            ("quarantine_id", "string"),
            ("document_id", "string"),
            ("error_code", "string"),
            ("sanitised_message", "string"),
            ("stage", "string"),
            ("checksum_sha256", "string"),
            ("details_json", "string"),
            ("created_at", "timestamp"),
        ],
    }


class DeltaCanonicalDocumentStore:
    """
    Writes CanonicalDocument rows to a Delta table path.

    Falls back to JSON files when deltalake is unavailable (dev/test).
    """

    def __init__(self, table_uri: str, *, fallback_dir: Path | None = None) -> None:
        self.table_uri = table_uri
        self.fallback_dir = fallback_dir or Path(table_uri)
        self.fallback_dir.mkdir(parents=True, exist_ok=True)
        self._idempotency: dict[str, str] = {}

    def save(self, document: CanonicalDocument) -> str:
        record = {
            "document_id": document.document_id,
            "source_checksum_sha256": document.source_checksum_sha256,
            "contract_version": document.contract_version,
            "parser_policy_version": document.parser_policy_version,
            "processing_run_id": document.processing_run_id,
            "execution_version": document.execution_version,
            "idempotency_key": document.idempotency_key,
            "primary_parser": document.primary_parser.value,
            "page_count": document.page_count,
            "quality_outcome": document.quality_report.outcome.value
            if document.quality_report
            else None,
            "canonical_json": document.model_dump_json(),
            "created_at": document.created_at.isoformat(),
        }
        location = self._write_documents([record])
        # Persist blocks independently for analytics
        block_rows = [
            {
                "document_id": document.document_id,
                "block_id": b.block_id,
                "page_number": b.page_number,
                "sequence": b.sequence,
                "block_type": b.block_type.value,
                "text": b.text,
                "bounding_box_json": b.bounding_box.model_dump_json() if b.bounding_box else None,
                "confidence": b.confidence,
                "extraction_method": b.extraction_method.value,
                "parser_or_engine": b.parser_or_engine,
                "source_asset_id": b.source_asset_id,
                "processing_run_id": document.processing_run_id,
            }
            for b in document.blocks
        ]
        self._write_side("document_blocks", block_rows)
        if document.idempotency_key:
            self._idempotency[document.idempotency_key] = str(
                self.fallback_dir / f"{document.document_id}.v{document.execution_version}.json"
            )
        return location

    def get(self, document_id: str, *, execution_version: int | None = None) -> CanonicalDocument | None:
        pattern = (
            f"{document_id}.v{execution_version}.json"
            if execution_version is not None
            else f"{document_id}.v*.json"
        )
        matches = sorted(self.fallback_dir.glob(pattern))
        if not matches:
            return None
        payload = json.loads(matches[-1].read_text(encoding="utf-8"))
        return CanonicalDocument.model_validate_json(payload["canonical_json"])

    def get_by_idempotency_key(self, idempotency_key: str) -> CanonicalDocument | None:
        path = self._idempotency.get(idempotency_key)
        if not path:
            # scan
            for file in self.fallback_dir.glob("*.json"):
                try:
                    payload = json.loads(file.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    continue
                if payload.get("idempotency_key") == idempotency_key:
                    return CanonicalDocument.model_validate_json(payload["canonical_json"])
            return None
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        return CanonicalDocument.model_validate_json(payload["canonical_json"])

    def _write_documents(self, rows: list[dict[str, Any]]) -> str:
        if self._try_delta("documents", rows):
            return f"{self.table_uri}/documents"
        # fallback JSON
        row = rows[0]
        path = self.fallback_dir / f"{row['document_id']}.v{row['execution_version']}.json"
        path.write_text(json.dumps(row, indent=2), encoding="utf-8")
        return str(path)

    def _write_side(self, table: str, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        if self._try_delta(table, rows):
            return
        side = self.fallback_dir / table
        side.mkdir(exist_ok=True)
        for row in rows:
            key = row.get("block_id") or row.get("asset_id") or row.get("rule_id") or "row"
            path = side / f"{row.get('document_id')}-{key}.json"
            path.write_text(json.dumps(row, indent=2), encoding="utf-8")

    def _try_delta(self, table: str, rows: list[dict[str, Any]]) -> bool:
        try:
            import pyarrow as pa  # type: ignore
            from deltalake import write_deltalake  # type: ignore
        except ImportError:
            return False
        try:
            table_path = f"{self.table_uri.rstrip('/')}/{table}"
            write_deltalake(table_path, pa.Table.from_pylist(rows), mode="append")
            return True
        except Exception:  # noqa: BLE001
            logger.warning("Delta write failed for %s; using JSON fallback", table)
            return False


class DeltaVisualAssetStore:
    def __init__(self, table_uri: str, *, blob_root: Path) -> None:
        self.table_uri = table_uri
        self.blob_root = blob_root
        self.blob_root.mkdir(parents=True, exist_ok=True)
        (self.blob_root / "assets").mkdir(exist_ok=True)
        self._doc_store = DeltaCanonicalDocumentStore(table_uri)

    def save(self, asset: VisualAsset, content: bytes) -> VisualAsset:
        filename = Path(asset.content_location).name
        path = self.blob_root / "assets" / filename
        path.write_bytes(content)
        updated = asset.model_copy(update={"content_location": str(path)})
        row = {
            "asset_id": updated.asset_id,
            "document_id": updated.document_id,
            "page_number": updated.page_number,
            "asset_type": updated.asset_type.value,
            "content_location": updated.content_location,
            "checksum_sha256": updated.checksum_sha256,
            "caption": updated.caption,
            "surrounding_text": updated.surrounding_text,
            "bounding_box_json": updated.bounding_box.model_dump_json() if updated.bounding_box else None,
            "processing_run_id": updated.provenance.processing_run_id if updated.provenance else None,
        }
        self._doc_store._write_side("visual_assets", [row])
        return updated

    def load(self, asset_id: str) -> bytes:
        matches = list((self.blob_root / "assets").glob(f"{asset_id}.*"))
        if not matches:
            raise FileNotFoundError(asset_id)
        return matches[0].read_bytes()


class DeltaQuarantineStore:
    def __init__(self, table_uri: str) -> None:
        self._doc_store = DeltaCanonicalDocumentStore(table_uri)

    def save(self, record: QuarantineRecord) -> str:
        row = {
            "quarantine_id": record.quarantine_id,
            "document_id": record.document_id,
            "error_code": record.error_code.value,
            "sanitised_message": record.sanitised_message,
            "stage": record.stage,
            "checksum_sha256": record.checksum_sha256,
            "details_json": json.dumps(record.details),
            "created_at": record.created_at.isoformat(),
        }
        self._doc_store._write_side("quarantine", [row])
        return f"{self._doc_store.table_uri}/quarantine/{record.quarantine_id}"
