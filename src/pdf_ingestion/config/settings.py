"""Application configuration (Pydantic settings + YAML overlay)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BeforeValidator, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from pdf_ingestion.domain.models.common import LimitsConfig, RetryConfig


class IngestionSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="PDF_INGEST_", env_nested_delimiter="__")

    # A local directory or an object storage URI such as s3://bucket/prefix.
    output_dir: Annotated[str, BeforeValidator(str)] = "./output"
    output_storage_options: dict[str, Any] = Field(default_factory=dict)
    tmp_dir: Path | None = None
    max_file_bytes: int = 100 * 1024 * 1024
    contract_version: str = "1.0.0"
    parser_policy_version: str = "1.0.0"

    retry_max_attempts: int = 3
    retry_initial_delay_seconds: float = 0.05
    retry_max_delay_seconds: float = 2.0
    retry_multiplier: float = 2.0
    retry_jitter: float = 0.1

    max_concurrent_ocr_pages: int = 2
    page_render_dpi: int = 200
    min_text_chars_for_usable_page: int = 20
    min_doc_text_chars: int = 50
    min_ocr_confidence: float = 0.35
    max_empty_page_ratio: float = 0.85
    max_failed_page_ratio: float = 0.5

    kafka_bootstrap_servers: str | None = None
    kafka_topic: str = "document.lifecycle"
    openmetadata_host: str | None = None
    openmetadata_jwt: str | None = None
    delta_table_uri: str | None = None

    malware_scanner: Literal["none", "clamd"] = "none"
    clamd_host: str = "localhost"
    clamd_port: int = 3310
    clamd_timeout_seconds: float = 120.0

    # Options for reading source documents.
    fsspec_storage_options: dict[str, Any] = Field(default_factory=dict)

    def limits(self) -> LimitsConfig:
        return LimitsConfig(
            max_file_bytes=self.max_file_bytes,
            max_concurrent_ocr_pages=self.max_concurrent_ocr_pages,
            page_render_dpi=self.page_render_dpi,
            min_text_chars_for_usable_page=self.min_text_chars_for_usable_page,
            min_doc_text_chars=self.min_doc_text_chars,
            min_ocr_confidence=self.min_ocr_confidence,
            max_empty_page_ratio=self.max_empty_page_ratio,
            max_failed_page_ratio=self.max_failed_page_ratio,
        )

    def retry(self) -> RetryConfig:
        return RetryConfig(
            max_attempts=self.retry_max_attempts,
            initial_delay_seconds=self.retry_initial_delay_seconds,
            max_delay_seconds=self.retry_max_delay_seconds,
            multiplier=self.retry_multiplier,
            jitter=self.retry_jitter,
        )


def load_settings(path: str | Path | None = None) -> IngestionSettings:
    """Read the YAML file, if any; environment variables take precedence over it."""
    data: dict[str, Any] = {}
    if path is not None:
        raw = Path(path).read_text(encoding="utf-8")
        loaded = yaml.safe_load(raw) or {}
        if not isinstance(loaded, dict):
            raise ValueError("Config root must be a mapping")
        from_environment = IngestionSettings().model_fields_set
        data = {key: value for key, value in loaded.items() if key not in from_environment}
    return IngestionSettings(**data)
