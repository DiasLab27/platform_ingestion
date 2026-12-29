"""
OpenMetadata governance publisher.

Synchronization is idempotent, independently retryable, and MUST NOT fail
successful PDF ingestion when OpenMetadata is unavailable.
"""

from __future__ import annotations

import logging
from typing import Any

from pdf_ingestion.domain.models.result import ProcessingResult

logger = logging.getLogger(__name__)


class LoggingGovernancePublisher:
    """Dev/test publisher that records intended catalog payloads."""

    def __init__(self) -> None:
        self.published: list[dict[str, Any]] = []

    def publish_ingestion_result(self, result: ProcessingResult) -> None:
        self.published.append(OpenMetadataPublisher.build_payload(result))


class OpenMetadataPublisher:
    def __init__(
        self,
        *,
        host: str,
        jwt_token: str | None = None,
        client: Any | None = None,
        raise_on_error: bool = False,
    ) -> None:
        self.host = host.rstrip("/")
        self.jwt_token = jwt_token
        self._client = client
        self.raise_on_error = raise_on_error

    def publish_ingestion_result(self, result: ProcessingResult) -> None:
        payload = self.build_payload(result)
        try:
            self._upsert(payload)
        except Exception:
            logger.exception(
                "OpenMetadata sync failed for document_id=%s (ingestion remains successful)",
                result.document_id,
            )
            if self.raise_on_error:
                raise

    def _upsert(self, payload: dict[str, Any]) -> None:
        if self._client is not None:
            self._client.upsert_assets(payload)
            return
        # Optional real client — keep import local
        try:
            import urllib.request

            req = urllib.request.Request(
                f"{self.host}/api/v1/governance/pdf-ingestion",
                data=json_bytes(payload),
                headers={
                    "Content-Type": "application/json",
                    **({"Authorization": f"Bearer {self.jwt_token}"} if self.jwt_token else {}),
                },
                method="PUT",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310 - configured host
                resp.read()
        except Exception as exc:  # noqa: BLE001
            # Soft-fail by default
            raise RuntimeError(f"OpenMetadata upsert failed: {exc}") from exc

    @staticmethod
    def build_payload(result: ProcessingResult) -> dict[str, Any]:
        """
        Lineage:
          source PDF -> CanonicalDocument -> MarkdownArtifact
                                         -> VisualAssets
        """
        assets = [
            {
                "asset_id": a.asset_id,
                "asset_type": a.asset_type.value,
                "page_number": a.page_number,
                "content_location": a.content_location,
            }
            for a in result.visual_assets
        ]
        return {
            "source_pdf": {
                "document_id": result.document_id,
                "checksum": result.checksum_sha256,
            },
            "canonical_document": {
                "document_id": result.document_id,
                "location": result.canonical_document_location,
                "contract_version": result.contract_version,
                "parser_policy_version": result.parser_policy_version,
                "quality_status": result.quality_outcome.value if result.quality_outcome else None,
                "page_count": result.page_count,
                "parser_used": result.parser_used.value,
            },
            "markdown_artifact": {
                "location": result.markdown_location,
            },
            "visual_assets": assets,
            "lineage": [
                {"from": "source_pdf", "to": "canonical_document"},
                {"from": "canonical_document", "to": "markdown_artifact"},
                {"from": "canonical_document", "to": "visual_assets"},
            ],
            "ownership": {
                "domain": "document-intelligence",
                "owner": "data-platform",
            },
            "classifications": ["Confidential"] if result.status.value.startswith("accepted") else ["Quarantine"],
            "tags": [
                f"contract:{result.contract_version}",
                f"parser_policy:{result.parser_policy_version}",
                f"parser:{result.parser_used.value}",
            ],
            "processing": {
                "processing_run_id": result.processing_run_id,
                "correlation_id": result.correlation_id,
                "duration_ms": result.processing_duration_ms,
                "status": result.status.value,
            },
        }


def json_bytes(payload: dict[str, Any]) -> bytes:
    import json

    return json.dumps(payload).encode("utf-8")
