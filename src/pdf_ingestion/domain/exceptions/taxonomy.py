"""Explicit error classification used by retry and quarantine policies."""

from __future__ import annotations

from pdf_ingestion.domain.enums.codes import ErrorCode


class PdfIngestionError(Exception):
    """Base error for the PDF ingestion domain."""

    error_code: ErrorCode = ErrorCode.INTERNAL_ERROR
    retryable: bool = False

    def __init__(self, message: str, *, error_code: ErrorCode | None = None) -> None:
        super().__init__(message)
        if error_code is not None:
            self.error_code = error_code
        self.message = message

    def sanitised_message(self) -> str:
        """Return a message safe for events/audit (no secrets)."""
        return self.message[:500]


class PermanentValidationError(PdfIngestionError):
    error_code = ErrorCode.PERMANENT_VALIDATION_ERROR
    retryable = False


class SecurityFailure(PdfIngestionError):
    error_code = ErrorCode.SECURITY_FAILURE
    retryable = False


class TransientInfrastructureError(PdfIngestionError):
    error_code = ErrorCode.TRANSIENT_INFRASTRUCTURE_ERROR
    retryable = True


class ParserFailure(PdfIngestionError):
    error_code = ErrorCode.PARSER_FAILURE
    retryable = True


class ParserUnacceptableOutput(PdfIngestionError):
    error_code = ErrorCode.PARSER_UNACCEPTABLE_OUTPUT
    retryable = False


class OcrFailure(PdfIngestionError):
    error_code = ErrorCode.OCR_FAILURE
    retryable = True


class AssetExtractionError(PdfIngestionError):
    error_code = ErrorCode.ASSET_EXTRACTION_FAILURE
    retryable = False


class InternalError(PdfIngestionError):
    error_code = ErrorCode.INTERNAL_ERROR
    retryable = False


class InvalidPdfSignatureError(PermanentValidationError):
    def __init__(self, message: str = "Invalid PDF signature/magic bytes") -> None:
        super().__init__(message, error_code=ErrorCode.INVALID_PDF_SIGNATURE)


class UnsupportedMediaTypeError(PermanentValidationError):
    def __init__(self, message: str = "Unsupported media type") -> None:
        super().__init__(message, error_code=ErrorCode.UNSUPPORTED_MEDIA_TYPE)


class FileSizeViolationError(PermanentValidationError):
    def __init__(self, message: str = "File exceeds configured maximum size") -> None:
        super().__init__(message, error_code=ErrorCode.FILE_SIZE_VIOLATION)


class UnsupportedEncryptionError(PermanentValidationError):
    def __init__(self, message: str = "Unsupported PDF encryption") -> None:
        super().__init__(message, error_code=ErrorCode.UNSUPPORTED_ENCRYPTION)


class MalwareDetectedError(SecurityFailure):
    def __init__(self, message: str = "Malware detected") -> None:
        super().__init__(message, error_code=ErrorCode.MALWARE_DETECTED)


class StructuralUnreadableError(PermanentValidationError):
    def __init__(self, message: str = "PDF is structurally unreadable") -> None:
        super().__init__(message, error_code=ErrorCode.STRUCTURAL_UNREADABLE)


class QualityRejectedError(PermanentValidationError):
    def __init__(self, message: str = "Document rejected by quality rules") -> None:
        super().__init__(message, error_code=ErrorCode.QUALITY_REJECTED)
