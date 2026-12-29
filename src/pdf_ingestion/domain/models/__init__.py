"""Pydantic domain contracts."""

from pdf_ingestion.domain.models.canonical import (
    BoundingBox,
    CanonicalDocument,
    CanonicalMetadata,
    DocumentBlock,
    DocumentPage,
)
from pdf_ingestion.domain.models.events import LifecycleEvent
from pdf_ingestion.domain.models.parsed import ParsedDocument, ParsedPage, ParserAttempt
from pdf_ingestion.domain.models.provenance import ProvenanceRecord
from pdf_ingestion.domain.models.quality import QualityCheckResult, QualityReport
from pdf_ingestion.domain.models.request import PdfIngestionRequest, SourceArtifact
from pdf_ingestion.domain.models.result import ProcessingResult, QuarantineRecord
from pdf_ingestion.domain.models.visual import MarkdownArtifact, VisualAsset

__all__ = [
    "BoundingBox",
    "CanonicalDocument",
    "CanonicalMetadata",
    "DocumentBlock",
    "DocumentPage",
    "LifecycleEvent",
    "MarkdownArtifact",
    "ParsedDocument",
    "ParsedPage",
    "ParserAttempt",
    "PdfIngestionRequest",
    "ProcessingResult",
    "ProvenanceRecord",
    "QualityCheckResult",
    "QualityReport",
    "QuarantineRecord",
    "SourceArtifact",
    "VisualAsset",
]
