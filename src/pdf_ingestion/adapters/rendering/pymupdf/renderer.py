"""Render PDF pages (and optional crops) to PNG bytes via PyMuPDF."""

from __future__ import annotations

from pathlib import Path

from pdf_ingestion.domain.exceptions.taxonomy import TransientInfrastructureError
from pdf_ingestion.domain.models.common import BoundingBox


class PyMuPdfPageRenderer:
    def render_page(self, path: Path, page_number: int, *, dpi: int) -> bytes:
        return self.render_region(path, page_number, dpi=dpi, bounding_box=None)

    def render_region(
        self,
        path: Path,
        page_number: int,
        *,
        dpi: int,
        bounding_box: BoundingBox | None = None,
    ) -> bytes:
        try:
            import fitz  # type: ignore
        except ImportError as exc:
            raise TransientInfrastructureError("PyMuPDF required for page rendering") from exc

        if page_number < 1:
            raise ValueError("page_number is 1-indexed")

        doc = fitz.open(path)
        try:
            if page_number > doc.page_count:
                raise TransientInfrastructureError(
                    f"Page {page_number} out of range (page_count={doc.page_count})"
                )
            page = doc.load_page(page_number - 1)
            zoom = dpi / 72.0
            matrix = fitz.Matrix(zoom, zoom)
            clip = None
            if bounding_box is not None:
                rect = page.rect
                x0 = max(rect.x0, min(rect.x1, bounding_box.x0))
                x1 = max(rect.x0, min(rect.x1, bounding_box.x1))
                y0 = max(rect.y0, min(rect.y1, bounding_box.y0))
                y1 = max(rect.y0, min(rect.y1, bounding_box.y1))
                if x1 > x0 and y1 > y0:
                    clip = fitz.Rect(x0, y0, x1, y1)
            pix = page.get_pixmap(matrix=matrix, alpha=False, clip=clip)
            return pix.tobytes("png")
        finally:
            doc.close()
