"""Stable/deterministic identifier helpers."""

from __future__ import annotations

import hashlib
import re

from pdf_ingestion.domain.enums.engines import VisualAssetType
from pdf_ingestion.domain.models.common import BoundingBox

_SAFE = re.compile(r"[^a-zA-Z0-9._-]+")


def slug(value: str, *, max_len: int = 64) -> str:
    cleaned = _SAFE.sub("-", value).strip("-").lower()
    return cleaned[:max_len] or "x"


def short_checksum(checksum_sha256: str, *, length: int = 12) -> str:
    return checksum_sha256[:length]


def make_block_id(
    *,
    checksum_sha256: str,
    page_number: int,
    sequence: int,
    block_type: str,
) -> str:
    raw = f"{checksum_sha256}|p{page_number}|s{sequence}|{block_type}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return f"blk-{short_checksum(checksum_sha256)}-p{page_number:04d}-s{sequence:04d}-{digest}"


def make_asset_id(
    *,
    document_id: str,
    checksum_sha256: str,
    page_number: int,
    bounding_box: BoundingBox | None,
    asset_type: VisualAssetType,
    ordinal: int = 1,
) -> str:
    """
    Deterministic asset key:
    document checksum + page + normalized bbox + asset type (+ ordinal for collisions).
    """
    bbox = bounding_box.normalized() if bounding_box else (0.0, 0.0, 0.0, 0.0)
    material = (
        f"{checksum_sha256}|{page_number}|{bbox[0]}|{bbox[1]}|{bbox[2]}|{bbox[3]}|"
        f"{asset_type.value}|{ordinal}"
    )
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()[:10]
    doc_slug = slug(document_id, max_len=24)
    return f"{doc_slug}-p{page_number:03d}-{asset_type.value}-{ordinal:03d}-{digest}"


def make_provenance_id(
    *,
    checksum_sha256: str,
    kind: str,
    page_number: int | None,
    subject_id: str,
) -> str:
    page = page_number or 0
    raw = f"{checksum_sha256}|{kind}|{page}|{subject_id}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return f"prov-{digest}"


def make_quarantine_id(*, document_id: str, processing_run_id: str) -> str:
    raw = f"{document_id}|{processing_run_id}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
    return f"qrn-{digest}"


def asset_filename(asset_id: str, *, extension: str = "png") -> str:
    return f"{asset_id}.{extension.lstrip('.')}"
