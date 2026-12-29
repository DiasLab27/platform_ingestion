"""Thin Dagster orchestration wrappers around PdfIngestionProcessor."""

from pdf_ingestion.integrations.dagster.assets import build_pdf_ingestion_defs

__all__ = ["build_pdf_ingestion_defs"]
