"""
Thin Dagster integration.

Dagster owns schedules/sensors/partitions/retries/concurrency/asset checks.
It does NOT own parser selection, OCR decisions, or normalization logic.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from typing import Any

from pdf_ingestion.application.services.pdf_ingestion_processor import PdfIngestionProcessor
from pdf_ingestion.domain.models.request import PdfIngestionRequest


def process_with_processor(
    processor: PdfIngestionProcessor,
    request: PdfIngestionRequest,
) -> dict[str, Any]:
    """Single orchestration hook — no business logic beyond calling the service."""
    result = processor.process(request)
    return result.dagster_metadata()


def build_pdf_ingestion_defs(
    *,
    processor_factory: Callable[[], PdfIngestionProcessor],
) -> Any:
    """
    Build Dagster Definitions when dagster is installed.

    Preferred pattern:
      Dagster Asset -> PdfIngestionProcessor.process(request) -> ProcessingResult
    """
    try:
        from dagster import (
            AssetCheckResult,
            AssetCheckSeverity,
            Definitions,
            MetadataValue,
            asset,
            asset_check,
            define_asset_job,
        )
    except ImportError:
        return {
            "note": "dagster not installed",
            "process": lambda request: process_with_processor(processor_factory(), request),
        }

    @asset(name="canonical_pdf_document", group_name="pdf_ingestion")
    def canonical_pdf_document(context: Any) -> dict[str, Any]:
        """
        Materialize one document from run config.

        Expected config keys: document_id, source_uri, contract_version,
        parser_policy_version, force_reprocess, ocr_policy.
        """
        cfg = getattr(context, "op_config", None) or {}
        run_id = str(getattr(context, "run_id", "") or getattr(getattr(context, "run", None), "run_id", ""))
        request = PdfIngestionRequest(
            document_id=cfg.get("document_id") or getattr(context, "partition_key", None) or "unknown",
            source_uri=cfg["source_uri"],
            contract_version=cfg.get("contract_version", "1.0.0"),
            parser_policy_version=cfg.get("parser_policy_version", "1.0.0"),
            force_reprocess=bool(cfg.get("force_reprocess", False)),
            ocr_policy=cfg.get("ocr_policy", "auto"),
            orchestration_run_id=run_id or None,
            correlation_id=cfg.get("correlation_id") or run_id or "dagster",
            metadata={"partition_key": getattr(context, "partition_key", None)},
        )
        # CRITICAL: no parser/OCR business logic in Dagster layer
        meta = process_with_processor(processor_factory(), request)
        context.add_output_metadata(
            {
                k: MetadataValue.int(v)
                if isinstance(v, int)
                else MetadataValue.bool(v)
                if isinstance(v, bool)
                else MetadataValue.text("" if v is None else str(v))
                for k, v in meta.items()
            }
        )
        return meta

    @asset_check(asset=canonical_pdf_document, name="quality_accepted")
    def quality_accepted(canonical_pdf_document: dict[str, Any]) -> Any:
        outcome = canonical_pdf_document.get("quality_outcome")
        passed = outcome in {"accepted", "accepted_with_warnings"}
        return AssetCheckResult(
            passed=passed,
            severity=AssetCheckSeverity.ERROR if not passed else AssetCheckSeverity.WARN,
            metadata={"quality_outcome": str(outcome)},
        )

    job = define_asset_job("pdf_ingestion_job", selection=[canonical_pdf_document])
    return Definitions(assets=[canonical_pdf_document], asset_checks=[quality_accepted], jobs=[job])


def banned_business_logic_tokens_in_orchestration_hooks() -> list[str]:
    """Unit-test helper: orchestration hooks must not embed parser/OCR decisions."""
    source = inspect.getsource(process_with_processor) + "\n" + inspect.getsource(build_pdf_ingestion_defs)
    banned = [
        "DoclingParser(",
        "PaddleOcrEngine(",
        "TesseractOcrEngine(",
        "pages_requiring_ocr(",
        "ParserFallbackPolicy(",
        "is_acceptable(",
    ]
    return [token for token in banned if token in source]
