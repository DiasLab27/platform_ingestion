"""Main application service: deterministic PDF ingestion stages 2.1–2.3 + canonicalize."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from pdf_ingestion.application.policies.ocr_policy import OcrDecisionPolicy
from pdf_ingestion.application.policies.parser_fallback import ParserFallbackPolicy
from pdf_ingestion.application.policies.retry import RetryPolicy
from pdf_ingestion.application.ports.contracts import (
    AuditRepository,
    CanonicalDocumentStore,
    DocumentParser,
    EventPublisher,
    GovernancePublisher,
    IdempotencyRepository,
    MalwareScanner,
    MarkdownArtifactStore,
    MarkdownRenderer,
    MediaDetector,
    OcrEngine,
    PageRenderer,
    QuarantineStore,
    SourceAdapter,
    TableCsvArtifactStore,
    VisualAssetStore,
)
from pdf_ingestion.application.services.canonicalizer import Canonicalizer
from pdf_ingestion.application.services.table_csv_exporter import TableCsvExporter
from pdf_ingestion.application.services.table_structure_enricher import TableStructureEnricher
from pdf_ingestion.application.services.visual_extractor import VisualAssetExtractor
from pdf_ingestion.domain.enums.codes import (
    AttemptStatus,
    ErrorCode,
    ProcessingStatus,
    QualityOutcome,
)
from pdf_ingestion.domain.enums.engines import (
    BlockType,
    ExtractionMethod,
    OcrEngineName,
    ParserName,
)
from pdf_ingestion.domain.exceptions.taxonomy import (
    FileSizeViolationError,
    InvalidPdfSignatureError,
    OcrFailure,
    ParserFailure,
    ParserUnacceptableOutput,
    PdfIngestionError,
    PermanentValidationError,
    QualityRejectedError,
    SecurityFailure,
    StructuralUnreadableError,
    TransientInfrastructureError,
    UnsupportedEncryptionError,
    UnsupportedMediaTypeError,
)
from pdf_ingestion.domain.ids import make_quarantine_id
from pdf_ingestion.domain.models.common import LimitsConfig, RetryConfig, utc_now
from pdf_ingestion.domain.models.context import ParsingContext
from pdf_ingestion.domain.models.events import (
    DOCUMENT_CANONICALIZED,
    DOCUMENT_MARKDOWN_RENDERED,
    DOCUMENT_OCR_COMPLETED,
    DOCUMENT_OCR_STARTED,
    DOCUMENT_PARSE_STARTED,
    DOCUMENT_PARSED,
    DOCUMENT_QA_PASSED,
    DOCUMENT_QA_WARNING,
    DOCUMENT_RECEIVED,
    DOCUMENT_REJECTED,
    DOCUMENT_RETRIEVED,
    DOCUMENT_TABLES_EXPORTED,
    DOCUMENT_VALIDATED,
    DOCUMENT_VISUAL_ASSETS_EXTRACTED,
    LifecycleEvent,
)
from pdf_ingestion.domain.models.parsed import (
    ParsedBlock,
    ParsedDocument,
    ParsedPage,
    ParserAttempt,
    PdfInspectionReport,
)
from pdf_ingestion.domain.models.request import IdempotencyKey, PdfIngestionRequest, SourceArtifact
from pdf_ingestion.domain.models.result import ProcessingResult, QuarantineRecord
from pdf_ingestion.domain.quality.engine import QualityRuleEngine

logger = logging.getLogger(__name__)


class PdfIngestionProcessor:
    """
    Framework-neutral deterministic processor.

    Owns: retrieval decisions, validation, parser selection/fallback,
    OCR decisions, normalization, quality rules, CanonicalDocument,
    Markdown rendering decisions.

    Does NOT own: Dagster schedules/sensors, OpenMetadata catalog logic.
    """

    def __init__(
        self,
        *,
        source_adapter: SourceAdapter,
        media_detector: MediaDetector,
        malware_scanner: MalwareScanner,
        docling_parser: DocumentParser,
        pymupdf_parser: DocumentParser,
        page_renderer: PageRenderer,
        paddle_ocr: OcrEngine,
        tesseract_ocr: OcrEngine,
        visual_asset_store: VisualAssetStore,
        canonical_store: CanonicalDocumentStore,
        markdown_store: MarkdownArtifactStore,
        quarantine_store: QuarantineStore,
        idempotency_repository: IdempotencyRepository,
        markdown_renderer: MarkdownRenderer,
        table_csv_store: TableCsvArtifactStore | None = None,
        event_publisher: EventPublisher | None = None,
        governance_publisher: GovernancePublisher | None = None,
        audit_repository: AuditRepository | None = None,
        limits: LimitsConfig | None = None,
        retry_config: RetryConfig | None = None,
    ) -> None:
        self._source = source_adapter
        self._media = media_detector
        self._malware = malware_scanner
        self._parsers = {
            ParserName.DOCLING: docling_parser,
            ParserName.PYMUPDF: pymupdf_parser,
        }
        self._renderer = page_renderer
        self._paddle = paddle_ocr
        self._tesseract = tesseract_ocr
        self._visual_store = visual_asset_store
        self._canonical_store = canonical_store
        self._markdown_store = markdown_store
        self._quarantine_store = quarantine_store
        self._idempotency = idempotency_repository
        self._markdown_renderer = markdown_renderer
        self._table_csv_store = table_csv_store
        self._table_csv_exporter = TableCsvExporter()
        self._table_enricher = TableStructureEnricher()
        self._events = event_publisher
        self._governance = governance_publisher
        self._audit = audit_repository
        self._limits = limits or LimitsConfig()
        self._retry = RetryPolicy(retry_config or RetryConfig())
        self._parser_policy = ParserFallbackPolicy(self._limits)
        self._ocr_policy = OcrDecisionPolicy(self._limits)
        self._quality = QualityRuleEngine(self._limits)
        self._canonicalizer = Canonicalizer(self._limits)
        self._visual_extractor = VisualAssetExtractor(
            store=visual_asset_store,
            renderer=page_renderer,
            limits=self._limits,
        )

    def process(self, request: PdfIngestionRequest) -> ProcessingResult:
        context = ParsingContext.from_request(
            request, limits=self._limits, retry=self._retry.config
        )
        started = utc_now()
        artifact: SourceArtifact | None = None
        self._emit(DOCUMENT_RECEIVED, context)

        try:
            # Retrieve first so temp cleanup in `finally` always has an artifact handle,
            # even when validation raises a permanent error.
            artifact = self._retrieve(context)
            context.source_artifact = artifact
            context.local_pdf_path = artifact.local_path
            context.checksum_sha256 = artifact.checksum_sha256
            self._validate_artifact(context, artifact)

            idem = IdempotencyKey.compute(
                checksum_sha256=artifact.checksum_sha256,
                contract_version=request.contract_version,
                parser_policy_version=request.parser_policy_version,
            )
            context.idempotency_key = idem.value

            replay = self._maybe_idempotent_replay(context)
            if replay is not None:
                return replay

            context.execution_version = self._idempotency.next_execution_version(request.document_id)

            inspection = self._inspect(artifact.local_path)
            context.inspection = inspection
            if not inspection.is_structurally_readable:
                raise StructuralUnreadableError()
            if inspection.is_encrypted and not inspection.encryption_supported:
                raise UnsupportedEncryptionError()

            parsed = self._parse_and_ocr(context, artifact.local_path, inspection)
            # Recover digital/scanned tables missed or flattened by OCR.
            parsed = self._table_enricher.enrich(parsed, pdf_path=artifact.local_path)
            assets, ref_blocks = self._visual_extractor.extract(
                parsed, context=context, pdf_path=artifact.local_path
            )
            prune = getattr(self._visual_store, "prune_document", None)
            if callable(prune):
                prune(context.request.document_id, {a.asset_id for a in assets})
            self._emit(
                DOCUMENT_VISUAL_ASSETS_EXTRACTED,
                context,
                attributes={"visual_asset_count": len(assets)},
            )

            canonical = self._canonicalizer.canonicalize(
                parsed, context=context, visual_assets=assets
            )
            if ref_blocks:
                merged = self._merge_visual_reference_blocks(canonical.blocks, ref_blocks)
                canonical = canonical.model_copy(update={"blocks": merged})

            self._emit(DOCUMENT_CANONICALIZED, context, attributes={"page_count": canonical.page_count})

            # Persist canonical before markdown so markdown can be regenerated later
            canonical_location = self._canonical_store.save(canonical)

            quality = self._quality.evaluate(canonical)
            canonical.quality_report = quality

            if quality.outcome == QualityOutcome.REJECTED:
                raise QualityRejectedError(quality.summary)

            markdown = self._markdown_renderer.render(canonical)
            markdown_location = self._markdown_store.save(markdown)
            self._emit(
                DOCUMENT_MARKDOWN_RENDERED,
                context,
                attributes={"markdown_location": markdown_location},
            )

            table_export = self._table_csv_exporter.export(canonical)
            tables_location: str | None = None
            tables_metadata_location: str | None = None
            if self._table_csv_store is not None:
                table_export = self._table_csv_store.save(table_export)
                tables_location = table_export.tables_location
                tables_metadata_location = table_export.metadata_location
            self._emit(
                DOCUMENT_TABLES_EXPORTED,
                context,
                attributes={
                    "table_csv_count": table_export.table_count,
                    "tables_location": tables_location,
                },
            )

            status = (
                ProcessingStatus.ACCEPTED_WITH_WARNINGS
                if quality.outcome == QualityOutcome.ACCEPTED_WITH_WARNINGS
                else ProcessingStatus.ACCEPTED
            )
            event_type = (
                DOCUMENT_QA_WARNING
                if status == ProcessingStatus.ACCEPTED_WITH_WARNINGS
                else DOCUMENT_QA_PASSED
            )
            self._emit(event_type, context, attributes={"quality_outcome": quality.outcome.value})

            completed = utc_now()
            result = ProcessingResult(
                document_id=request.document_id,
                correlation_id=request.correlation_id,
                processing_run_id=context.processing_run_id,
                status=status,
                quality_outcome=quality.outcome,
                idempotency_key=context.idempotency_key,
                force_reprocessed=request.force_reprocess,
                execution_version=context.execution_version,
                checksum_sha256=artifact.checksum_sha256,
                page_count=canonical.page_count,
                parser_used=canonical.primary_parser,
                ocr_page_count=len(canonical.ocr_page_numbers),
                visual_asset_count=len(assets),
                table_csv_count=table_export.table_count,
                contract_version=request.contract_version,
                parser_policy_version=request.parser_policy_version,
                canonical_document=canonical,
                markdown_artifact=markdown,
                visual_assets=assets,
                table_csv_artifacts=table_export.tables,
                quality_report=quality,
                canonical_document_location=canonical_location,
                markdown_location=markdown_location,
                visual_assets_location="assets/",
                tables_location=tables_location,
                tables_metadata_location=tables_metadata_location,
                processing_duration_ms=int((completed - started).total_seconds() * 1000),
                started_at=started,
                completed_at=completed,
            )

            self._idempotency.put(
                request.document_id,
                context.idempotency_key,
                {
                    "document_id": request.document_id,
                    "processing_run_id": context.processing_run_id,
                    "execution_version": context.execution_version,
                    "canonical_location": canonical_location,
                    "markdown_location": markdown_location,
                    "tables_location": tables_location,
                    "table_csv_count": table_export.table_count,
                    "status": status.value,
                    "quality_outcome": quality.outcome.value,
                },
            )
            self._publish_governance(result)
            return result

        except (PermanentValidationError, SecurityFailure, QualityRejectedError) as exc:
            return self._fail(
                context,
                started=started,
                artifact=artifact,
                error=exc,
                status=ProcessingStatus.REJECTED,
                quarantine=True,
            )
        except PdfIngestionError as exc:
            return self._fail(
                context,
                started=started,
                artifact=artifact,
                error=exc,
                status=ProcessingStatus.FAILED,
                quarantine=True,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Unhandled ingestion error")
            wrapped = PdfIngestionError(str(exc)[:500], error_code=ErrorCode.INTERNAL_ERROR)
            return self._fail(
                context,
                started=started,
                artifact=artifact,
                error=wrapped,
                status=ProcessingStatus.FAILED,
                quarantine=True,
            )
        finally:
            if artifact is not None:
                try:
                    self._source.cleanup(artifact)
                except Exception:  # noqa: BLE001
                    logger.warning("Temp cleanup failed for %s", artifact.local_path)

    # ------------------------------------------------------------------
    # 2.1 Retrieve & validate
    # ------------------------------------------------------------------
    def _retrieve(self, context: ParsingContext) -> SourceArtifact:
        request = context.request

        def retrieve() -> SourceArtifact:
            try:
                return self._source.retrieve(
                    request.source_uri,
                    max_bytes=self._limits.max_file_bytes,
                    document_id=request.document_id,
                )
            except FileSizeViolationError:
                raise
            except PermanentValidationError:
                raise
            except Exception as exc:  # noqa: BLE001
                raise TransientInfrastructureError(f"Retrieval failed: {exc}") from exc

        artifact = self._retry.run(retrieve)
        self._emit(
            DOCUMENT_RETRIEVED,
            context,
            attributes={"size_bytes": artifact.size_bytes, "checksum": artifact.checksum_sha256},
        )
        return artifact

    def _validate_artifact(self, context: ParsingContext, artifact: SourceArtifact) -> None:
        if not self._media.has_pdf_signature(artifact.local_path):
            raise InvalidPdfSignatureError()
        media_type = self._media.detect(artifact.local_path)
        if media_type not in {"application/pdf", "application/x-pdf"}:
            raise UnsupportedMediaTypeError(f"Detected media type: {media_type}")
        artifact.media_type = media_type

        try:
            self._retry.run(lambda: self._malware.scan(artifact.local_path))
        except SecurityFailure:
            raise
        except Exception as exc:  # noqa: BLE001
            raise TransientInfrastructureError(f"Malware scan failed: {exc}") from exc

        if artifact.is_encrypted and not artifact.encryption_supported:
            raise UnsupportedEncryptionError()

        self._emit(
            DOCUMENT_VALIDATED,
            context,
            attributes={
                "media_type": media_type,
                "malware_scanner": type(self._malware).__name__,
            },
        )

    def _maybe_idempotent_replay(self, context: ParsingContext) -> ProcessingResult | None:
        assert context.idempotency_key
        document_id = context.request.document_id
        existing = self._idempotency.get(document_id, context.idempotency_key)
        if existing is None:
            return None
        if context.request.force_reprocess:
            # Forced reprocessing creates a new execution version but reuses
            # the same idempotency key material without duplicating the canonical identity.
            return None

        canonical = self._canonical_store.get(
            document_id, execution_version=int(existing["execution_version"])
        )
        if canonical is None:
            return None  # the stored result is gone: process the document again
        completed = utc_now()
        outcome = existing.get("quality_outcome")
        status_raw = existing.get("status", ProcessingStatus.ACCEPTED.value)
        result = ProcessingResult(
            document_id=context.request.document_id,
            correlation_id=context.request.correlation_id,
            processing_run_id=context.processing_run_id,
            status=ProcessingStatus(status_raw),
            quality_outcome=QualityOutcome(outcome) if outcome else None,
            idempotency_key=context.idempotency_key,
            idempotent_replay=True,
            execution_version=int(existing.get("execution_version", 1)),
            checksum_sha256=context.checksum_sha256,
            page_count=canonical.page_count,
            parser_used=canonical.primary_parser,
            ocr_page_count=len(canonical.ocr_page_numbers),
            visual_asset_count=canonical.visual_asset_count,
            table_csv_count=int(existing.get("table_csv_count", 0)),
            contract_version=context.request.contract_version,
            parser_policy_version=context.request.parser_policy_version,
            canonical_document=canonical,
            canonical_document_location=existing.get("canonical_location"),
            markdown_location=existing.get("markdown_location"),
            tables_location=existing.get("tables_location"),
            processing_duration_ms=0,
            started_at=context.started_at,
            completed_at=completed,
            metadata={"idempotent_hit": True},
        )
        self._emit(
            DOCUMENT_VALIDATED,
            context,
            attributes={"idempotent_replay": True},
        )
        return result

    # ------------------------------------------------------------------
    # 2.2 Parse & extract (+ inspection)
    # ------------------------------------------------------------------
    def _inspect(self, path: Path) -> PdfInspectionReport:
        # Prefer PyMuPDF for lightweight inspection
        inspector = self._parsers[ParserName.PYMUPDF]
        try:
            return inspector.inspect(path)
        except Exception as exc:  # noqa: BLE001
            raise StructuralUnreadableError(str(exc)[:500]) from exc

    def _parse_and_ocr(
        self,
        context: ParsingContext,
        path: Path,
        inspection: PdfInspectionReport,
    ) -> ParsedDocument:
        self._emit(DOCUMENT_PARSE_STARTED, context)

        if self._parser_policy.should_skip_to_ocr(inspection):
            parsed = self._empty_parsed_from_inspection(context, inspection)
            ocr_pages = self._ocr_policy.pages_requiring_ocr(
                request=context.request, parsed=parsed, inspection=inspection
            )
            return self._run_ocr(context, path, parsed, ocr_pages)

        parsed = self._parse_with_fallback(context, path, inspection)
        self._emit(
            DOCUMENT_PARSED,
            context,
            attributes={
                "parser_used": parsed.parser_name.value,
                "total_characters": parsed.total_characters,
            },
        )

        ocr_pages = self._ocr_policy.pages_requiring_ocr(
            request=context.request, parsed=parsed, inspection=inspection
        )
        if ocr_pages:
            parsed = self._run_ocr(context, path, parsed, ocr_pages)
        return parsed

    @staticmethod
    def _merge_visual_reference_blocks(blocks: list, ref_blocks: list) -> list:
        visual_types = {
            BlockType.IMAGE_REFERENCE,
            BlockType.CHART_REFERENCE,
            BlockType.DIAGRAM_REFERENCE,
            BlockType.COMPLEX_TABLE_REFERENCE,
        }
        merged = list(blocks)
        by_id = {b.block_id: idx for idx, b in enumerate(merged)}
        by_page_seq = {(b.page_number, b.sequence): idx for idx, b in enumerate(merged)}
        for rb in ref_blocks:
            idx = by_id.get(rb.block_id)
            if idx is None:
                seq_idx = by_page_seq.get((rb.page_number, rb.sequence))
                if seq_idx is not None:
                    existing = merged[seq_idx]
                    if existing.block_type in visual_types or not (existing.text or "").strip():
                        idx = seq_idx
            if idx is None:
                merged.append(rb)
                by_id[rb.block_id] = len(merged) - 1
                by_page_seq[(rb.page_number, rb.sequence)] = len(merged) - 1
                continue
            existing = merged[idx]
            updates: dict[str, Any] = {}
            if rb.source_asset_id and not existing.source_asset_id:
                updates["source_asset_id"] = rb.source_asset_id
            if existing.block_type not in visual_types and (
                not (existing.text or "").strip() or existing.block_type == BlockType.UNKNOWN
            ):
                updates["block_type"] = rb.block_type
                updates["source_asset_id"] = rb.source_asset_id or existing.source_asset_id
                if not (existing.text or "").strip():
                    updates["text"] = rb.text
            if updates:
                merged[idx] = existing.model_copy(update=updates)
        return sorted(merged, key=lambda b: (b.page_number, b.sequence, b.block_id))

    def _parse_with_fallback(
        self,
        context: ParsingContext,
        path: Path,
        inspection: PdfInspectionReport,
    ) -> ParsedDocument:
        current: ParserName | None = None
        last_error: Exception | None = None
        last_parsed: ParsedDocument | None = None

        while True:
            nxt = self._parser_policy.next_parser(current, inspection=inspection)
            if nxt is None:
                break
            current = nxt
            parser = self._parsers[current]
            try:
                parsed = self._parse_with_retries(parser, path, context)
                last_parsed = parsed
                if self._parser_policy.is_acceptable(parsed):
                    return parsed
                last_error = self._parser_policy.classify_failure(parsed, None)
                # Unacceptable output -> fallback (not another retry loop alone)
                context.attempts.extend(parsed.attempts)
                continue
            except ParserFailure as exc:
                last_error = exc
                context.attempts.append(
                    ParserAttempt(
                        parser_or_engine_name=parser.name,
                        attempt_number=len(context.attempts) + 1,
                        status=AttemptStatus.FAILED,
                        retryable=True,
                        error_code=exc.error_code,
                        sanitised_error_message=exc.sanitised_message(),
                    ).complete(
                        status=AttemptStatus.FAILED,
                        retryable=True,
                        error_code=exc.error_code,
                        sanitised_error_message=exc.sanitised_message(),
                    )
                )
                continue

        if last_parsed is not None and self._parser_policy.is_acceptable(last_parsed):
            return last_parsed
        raise self._parser_policy.classify_failure(last_parsed, last_error)

    def _parse_with_retries(
        self,
        parser: DocumentParser,
        path: Path,
        context: ParsingContext,
    ) -> ParsedDocument:
        attempt_no = 0

        def op() -> ParsedDocument:
            nonlocal attempt_no
            attempt_no += 1
            attempt = ParserAttempt(
                parser_or_engine_name=parser.name,
                attempt_number=attempt_no,
            )
            try:
                parsed = parser.parse(
                    path,
                    document_id=context.request.document_id,
                    checksum_sha256=context.checksum_sha256 or "",
                )
                attempt = attempt.complete(
                    status=AttemptStatus.SUCCEEDED,
                    extracted_page_count=parsed.page_count,
                    extracted_character_count=parsed.total_characters,
                    confidence=parsed.confidence,
                )
                parsed.attempts.append(attempt)
                return parsed
            except ParserUnacceptableOutput:
                raise
            except Exception as exc:  # noqa: BLE001
                err = ParserFailure(str(exc)[:500])
                attempt = attempt.complete(
                    status=AttemptStatus.FAILED,
                    retryable=True,
                    error_code=err.error_code,
                    sanitised_error_message=err.sanitised_message(),
                )
                context.attempts.append(attempt)
                raise err from exc

        return self._retry.run(op)

    # ------------------------------------------------------------------
    # 2.3 Page-level OCR
    # ------------------------------------------------------------------
    def _run_ocr(
        self,
        context: ParsingContext,
        path: Path,
        parsed: ParsedDocument,
        page_numbers: list[int],
    ) -> ParsedDocument:
        if not page_numbers:
            return parsed
        self._emit(
            DOCUMENT_OCR_STARTED,
            context,
            attributes={"ocr_pages": page_numbers},
        )

        page_map = {p.page_number: p for p in parsed.pages}
        for n in page_numbers:
            if n not in page_map:
                page_map[n] = ParsedPage(page_number=n)

        def ocr_one(page_number: int) -> tuple[int, ParsedPage, list[ParserAttempt]]:
            return page_number, *self._ocr_page(path, page_number, context)

        max_workers = min(self._limits.max_concurrent_ocr_pages, max(1, len(page_numbers)))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(ocr_one, n): n for n in page_numbers}
            for fut in as_completed(futures):
                page_number, page, attempts = fut.result()
                previous = page_map.get(page_number)
                if previous is not None and (page.width is None or page.height is None):
                    page = page.model_copy(
                        update={
                            "width": page.width or previous.width,
                            "height": page.height or previous.height,
                        }
                    )
                page_map[page_number] = page
                context.attempts.extend(attempts)
                # Preserve structured blocks (tables/figures/captions). OCR should
                # only replace free-text paragraphs for the page.
                preserved = [
                    b
                    for b in parsed.blocks
                    if b.page_number != page_number
                    or b.block_type
                    in {
                        "table",
                        "complex_table_reference",
                        "image_reference",
                        "chart_reference",
                        "diagram_reference",
                        "caption",
                        "code",
                        "list",
                        "heading",
                        "title",
                    }
                ]
                parsed.blocks = preserved
                if page.text:
                    # Leave sequence 0 free for a full-page image crop on OCR pages.
                    next_seq = max(
                        (b.sequence for b in preserved if b.page_number == page_number),
                        default=0,
                    ) + 1
                    parsed.blocks.append(
                        ParsedBlock(
                            page_number=page_number,
                            sequence=next_seq,
                            block_type="paragraph",
                            text=page.text,
                            confidence=page.confidence,
                            extraction_method=(
                                ExtractionMethod.OCR_PADDLE
                                if page.ocr_engine == OcrEngineName.PADDLE
                                else ExtractionMethod.OCR_TESSERACT
                            ),
                            parser_or_engine=page.ocr_engine.value if page.ocr_engine else "ocr",
                        )
                    )

        pages = sorted(page_map.values(), key=lambda p: p.page_number)
        total_chars = sum(p.char_count for p in pages)
        parsed = parsed.model_copy(
            update={
                "pages": pages,
                "page_count": len(pages),
                "total_characters": total_chars,
                "blocks": sorted(parsed.blocks, key=lambda b: (b.page_number, b.sequence)),
            }
        )
        self._emit(
            DOCUMENT_OCR_COMPLETED,
            context,
            attributes={"ocr_pages": page_numbers, "total_characters": total_chars},
        )
        return parsed

    def _ocr_page(
        self,
        path: Path,
        page_number: int,
        context: ParsingContext,
    ) -> tuple[ParsedPage, list[ParserAttempt]]:
        attempts: list[ParserAttempt] = []
        image = self._renderer.render_page(path, page_number, dpi=self._limits.page_render_dpi)

        text, conf, engine, page_attempts = self._ocr_with_fallback(image, page_number)
        attempts.extend(page_attempts)

        ok = self._ocr_policy.accept_ocr_result(text, conf)
        page = ParsedPage(
            page_number=page_number,
            text=text,
            char_count=len(text),
            has_usable_text=ok,
            is_image_only=False,
            is_likely_scanned=True,
            confidence=conf,
            ocr_engine=engine,
            ocr_required=False,
            failed=not ok and not text,
            failure_message=None if ok or text else "OCR produced unacceptable output",
        )
        return page, attempts

    def _ocr_with_fallback(
        self,
        image: bytes,
        page_number: int,
    ) -> tuple[str, float, OcrEngineName, list[ParserAttempt]]:
        attempts: list[ParserAttempt] = []

        def run_engine(engine: OcrEngine, name: OcrEngineName) -> tuple[str, float]:
            attempt_no = 0

            def op() -> tuple[str, float]:
                nonlocal attempt_no
                attempt_no += 1
                attempt = ParserAttempt(
                    parser_or_engine_name=name.value,
                    attempt_number=attempt_no,
                    page_number=page_number,
                )
                try:
                    text, conf = engine.ocr_image(image, page_number=page_number)
                    attempts.append(
                        attempt.complete(
                            status=AttemptStatus.SUCCEEDED,
                            extracted_page_count=1,
                            extracted_character_count=len(text),
                            confidence=conf,
                        )
                    )
                    return text, conf
                except Exception as exc:  # noqa: BLE001
                    err = OcrFailure(str(exc)[:500])
                    attempts.append(
                        attempt.complete(
                            status=AttemptStatus.FAILED,
                            retryable=True,
                            error_code=err.error_code,
                            sanitised_error_message=err.sanitised_message(),
                        )
                    )
                    raise err from exc

            return self._retry.run(op)

        try:
            text, conf = run_engine(self._paddle, OcrEngineName.PADDLE)
            if self._ocr_policy.accept_ocr_result(text, conf):
                return text, conf, OcrEngineName.PADDLE, attempts
            # Unacceptable -> Tesseract for this page only
        except OcrFailure:
            pass

        text, conf = run_engine(self._tesseract, OcrEngineName.TESSERACT)
        return text, conf, OcrEngineName.TESSERACT, attempts

    def _empty_parsed_from_inspection(
        self,
        context: ParsingContext,
        inspection: PdfInspectionReport,
    ) -> ParsedDocument:
        pages = [
            ParsedPage(
                page_number=i,
                width=inspection.page_dimensions[i - 1][0]
                if i - 1 < len(inspection.page_dimensions)
                else None,
                height=inspection.page_dimensions[i - 1][1]
                if i - 1 < len(inspection.page_dimensions)
                else None,
                is_image_only=True,
                is_likely_scanned=True,
                ocr_required=True,
            )
            for i in range(1, inspection.page_count + 1)
        ]
        return ParsedDocument(
            document_id=context.request.document_id,
            checksum_sha256=context.checksum_sha256 or "",
            page_count=inspection.page_count,
            pages=pages,
            parser_name=ParserName.NONE,
            inspection=inspection,
        )

    # ------------------------------------------------------------------
    # Failure / events / governance
    # ------------------------------------------------------------------
    def _fail(
        self,
        context: ParsingContext,
        *,
        started: Any,
        artifact: SourceArtifact | None,
        error: PdfIngestionError,
        status: ProcessingStatus,
        quarantine: bool,
    ) -> ProcessingResult:
        completed = utc_now()
        qrec: QuarantineRecord | None = None
        if quarantine:
            qrec = QuarantineRecord(
                quarantine_id=make_quarantine_id(
                    document_id=context.request.document_id,
                    processing_run_id=context.processing_run_id,
                ),
                document_id=context.request.document_id,
                correlation_id=context.request.correlation_id,
                processing_run_id=context.processing_run_id,
                error_code=error.error_code,
                sanitised_message=error.sanitised_message(),
                source_uri=context.request.source_uri,
                checksum_sha256=context.checksum_sha256 or (artifact.checksum_sha256 if artifact else None),
                stage=status.value,
            )
            try:
                self._quarantine_store.save(qrec)
            except Exception:  # noqa: BLE001
                logger.warning("Failed to persist quarantine record")

        self._emit(
            DOCUMENT_REJECTED,
            context,
            attributes={
                "error_code": error.error_code.value,
                "message": error.sanitised_message(),
            },
        )
        result = ProcessingResult(
            document_id=context.request.document_id,
            correlation_id=context.request.correlation_id,
            processing_run_id=context.processing_run_id,
            status=status,
            quality_outcome=QualityOutcome.REJECTED
            if status == ProcessingStatus.REJECTED
            else None,
            idempotency_key=context.idempotency_key,
            force_reprocessed=context.request.force_reprocess,
            execution_version=context.execution_version,
            checksum_sha256=context.checksum_sha256,
            contract_version=context.request.contract_version,
            parser_policy_version=context.request.parser_policy_version,
            quarantine=qrec,
            processing_duration_ms=int((completed - started).total_seconds() * 1000),
            error_code=error.error_code,
            sanitised_error_message=error.sanitised_message(),
            started_at=started,
            completed_at=completed,
        )
        # Governance sync is best-effort and must not affect failure path
        self._publish_governance(result)
        return result

    def _emit(
        self,
        event_type: str,
        context: ParsingContext,
        *,
        attributes: dict[str, Any] | None = None,
    ) -> None:
        event = LifecycleEvent(
            event_type=event_type,
            document_id=context.request.document_id,
            correlation_id=context.request.correlation_id,
            processing_run_id=context.processing_run_id,
            contract_version=context.request.contract_version,
            parser_policy_version=context.request.parser_policy_version,
            checksum_sha256=context.checksum_sha256,
            orchestration_run_id=context.request.orchestration_run_id,
            attributes=attributes or {},
        )
        if self._events is not None:
            try:
                self._events.publish(event)
            except Exception:  # noqa: BLE001
                logger.warning("Event publish failed for %s", event_type)
        if self._audit is not None:
            try:
                self._audit.append(event_type, event.to_json_dict())
            except Exception:  # noqa: BLE001
                logger.warning("Audit append failed for %s", event_type)

    def _publish_governance(self, result: ProcessingResult) -> None:
        if self._governance is None:
            return
        try:
            self._governance.publish_ingestion_result(result)
        except Exception:  # noqa: BLE001
            # OpenMetadata failure must not fail parsing success
            logger.warning(
                "Governance publish failed for document_id=%s", result.document_id
            )
