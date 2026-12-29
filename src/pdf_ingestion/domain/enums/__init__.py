"""Shared enumerations and value objects."""

from pdf_ingestion.domain.enums.codes import ErrorCode, ProcessingStatus, QualityOutcome
from pdf_ingestion.domain.enums.engines import (
    BlockType,
    ExtractionMethod,
    OcrEngineName,
    OcrPolicy,
    ParserName,
    VisualAssetType,
)

__all__ = [
    "BlockType",
    "ErrorCode",
    "ExtractionMethod",
    "OcrEngineName",
    "OcrPolicy",
    "ParserName",
    "ProcessingStatus",
    "QualityOutcome",
    "VisualAssetType",
]
