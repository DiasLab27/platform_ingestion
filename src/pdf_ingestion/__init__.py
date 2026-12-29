"""Deterministic PDF ingestion: PDF -> CanonicalDocument -> Markdown + VisualAssets + Provenance."""

from pdf_ingestion.application.services.pdf_ingestion_processor import PdfIngestionProcessor
from pdf_ingestion.domain.models.canonical import CanonicalDocument
from pdf_ingestion.domain.models.request import PdfIngestionRequest
from pdf_ingestion.domain.models.result import ProcessingResult

__all__ = [
    "CanonicalDocument",
    "PdfIngestionProcessor",
    "PdfIngestionRequest",
    "ProcessingResult",
]

__version__ = "0.1.0"
