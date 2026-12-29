"""Typed exception taxonomy for permanent vs transient failures."""

from pdf_ingestion.domain.exceptions.taxonomy import (
    AssetExtractionError,
    InternalError,
    OcrFailure,
    ParserFailure,
    ParserUnacceptableOutput,
    PdfIngestionError,
    PermanentValidationError,
    SecurityFailure,
    TransientInfrastructureError,
)

__all__ = [
    "AssetExtractionError",
    "InternalError",
    "OcrFailure",
    "ParserFailure",
    "ParserUnacceptableOutput",
    "PermanentValidationError",
    "PdfIngestionError",
    "SecurityFailure",
    "TransientInfrastructureError",
]
