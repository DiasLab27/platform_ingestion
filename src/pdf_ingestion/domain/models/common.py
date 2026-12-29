"""Shared value objects."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


def utc_now() -> datetime:
    return datetime.now(UTC)


class StrictModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=False,
        validate_assignment=True,
        str_strip_whitespace=True,
    )


class BoundingBox(StrictModel):
    """Axis-aligned box in PDF page coordinates (points)."""

    x0: float
    y0: float
    x1: float
    y1: float

    def normalized(self, *, decimals: int = 2) -> tuple[float, float, float, float]:
        return (
            round(self.x0, decimals),
            round(self.y0, decimals),
            round(self.x1, decimals),
            round(self.y1, decimals),
        )

    def area(self) -> float:
        return max(0.0, self.x1 - self.x0) * max(0.0, self.y1 - self.y0)


class RetryConfig(StrictModel):
    max_attempts: int = Field(default=3, ge=1, le=20)
    initial_delay_seconds: float = Field(default=0.5, ge=0.0)
    max_delay_seconds: float = Field(default=30.0, ge=0.0)
    multiplier: float = Field(default=2.0, ge=1.0)
    jitter: float = Field(default=0.2, ge=0.0, le=1.0)


class LimitsConfig(StrictModel):
    max_file_bytes: int = Field(default=100 * 1024 * 1024, ge=1)
    max_pages: int = Field(default=5_000, ge=1)
    max_blocks: int = Field(default=100_000, ge=1)
    max_text_chars_per_block: int = Field(default=50_000, ge=1)
    max_visual_assets: int = Field(default=10_000, ge=1)
    max_concurrent_ocr_pages: int = Field(default=2, ge=1, le=64)
    page_render_dpi: int = Field(default=200, ge=72, le=600)
    min_text_chars_for_usable_page: int = Field(default=20, ge=0)
    min_doc_text_chars: int = Field(default=50, ge=0)
    min_parser_confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    min_ocr_confidence: float = Field(default=0.35, ge=0.0, le=1.0)
    max_empty_page_ratio: float = Field(default=0.85, ge=0.0, le=1.0)
    max_failed_page_ratio: float = Field(default=0.5, ge=0.0, le=1.0)


class MetadataDict(StrictModel):
    """Bounded optional metadata bag (string keys only)."""

    values: dict[str, Any] = Field(default_factory=dict)

    def get(self, key: str, default: Any = None) -> Any:
        return self.values.get(key, default)
