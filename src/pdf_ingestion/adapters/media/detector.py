"""Content-based media detection (PDF magic bytes)."""

from __future__ import annotations

from pathlib import Path

PDF_MAGIC = b"%PDF-"


class MagicMediaDetector:
    def has_pdf_signature(self, path: Path) -> bool:
        with path.open("rb") as fh:
            header = fh.read(8)
        return header.startswith(PDF_MAGIC)

    def detect(self, path: Path) -> str:
        if self.has_pdf_signature(path):
            return "application/pdf"
        # Minimal sniffing without loading whole file
        with path.open("rb") as fh:
            head = fh.read(16)
        if head.startswith(b"\x89PNG"):
            return "image/png"
        if head.startswith(b"\xff\xd8\xff"):
            return "image/jpeg"
        return "application/octet-stream"
