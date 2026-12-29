"""Status and error code enumerations."""

from enum import StrEnum


class ProcessingStatus(StrEnum):
    RECEIVED = "received"
    RETRIEVED = "retrieved"
    VALIDATED = "validated"
    IDEMPOTENT_HIT = "idempotent_hit"
    INSPECTING = "inspecting"
    PARSING = "parsing"
    OCR = "ocr"
    CANONICALIZING = "canonicalizing"
    RENDERING = "rendering"
    QA = "qa"
    ACCEPTED = "accepted"
    ACCEPTED_WITH_WARNINGS = "accepted_with_warnings"
    REJECTED = "rejected"
    QUARANTINED = "quarantined"
    FAILED = "failed"


class QualityOutcome(StrEnum):
    ACCEPTED = "accepted"
    ACCEPTED_WITH_WARNINGS = "accepted_with_warnings"
    REJECTED = "rejected"


class ErrorCode(StrEnum):
    PERMANENT_VALIDATION_ERROR = "PERMANENT_VALIDATION_ERROR"
    SECURITY_FAILURE = "SECURITY_FAILURE"
    TRANSIENT_INFRASTRUCTURE_ERROR = "TRANSIENT_INFRASTRUCTURE_ERROR"
    PARSER_FAILURE = "PARSER_FAILURE"
    PARSER_UNACCEPTABLE_OUTPUT = "PARSER_UNACCEPTABLE_OUTPUT"
    OCR_FAILURE = "OCR_FAILURE"
    ASSET_EXTRACTION_FAILURE = "ASSET_EXTRACTION_FAILURE"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    INVALID_PDF_SIGNATURE = "INVALID_PDF_SIGNATURE"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    FILE_SIZE_VIOLATION = "FILE_SIZE_VIOLATION"
    UNSUPPORTED_ENCRYPTION = "UNSUPPORTED_ENCRYPTION"
    MALWARE_DETECTED = "MALWARE_DETECTED"
    STRUCTURAL_UNREADABLE = "STRUCTURAL_UNREADABLE"
    QUALITY_REJECTED = "QUALITY_REJECTED"
    TIMEOUT = "TIMEOUT"
    CANCELLED = "CANCELLED"


class AttemptStatus(StrEnum):
    STARTED = "started"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMEOUT = "timeout"
    UNACCEPTABLE = "unacceptable"
    SKIPPED = "skipped"


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    CRITICAL = "critical"
