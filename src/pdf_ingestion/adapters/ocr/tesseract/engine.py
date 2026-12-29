"""Tesseract OCR fallback adapter."""

from __future__ import annotations

import io
import logging

from pdf_ingestion.domain.enums.engines import OcrEngineName
from pdf_ingestion.domain.exceptions.taxonomy import OcrFailure

logger = logging.getLogger(__name__)


class TesseractOcrEngine:
    name = OcrEngineName.TESSERACT.value

    def __init__(self, *, lang: str = "eng") -> None:
        self._lang = lang

    def ocr_image(self, image_bytes: bytes, *, page_number: int) -> tuple[str, float]:
        try:
            import pytesseract  # type: ignore
            from PIL import Image  # type: ignore
        except ImportError as exc:
            raise OcrFailure(
                "pytesseract and Pillow are required for Tesseract adapter"
            ) from exc

        try:
            image = Image.open(io.BytesIO(image_bytes))
            text = pytesseract.image_to_string(image, lang=self._lang) or ""
            # pytesseract confidence via image_to_data when available
            conf = 0.5
            try:
                data = pytesseract.image_to_data(image, lang=self._lang, output_type=pytesseract.Output.DICT)
                confs = [float(c) for c in data.get("conf", []) if str(c).lstrip("-").isdigit() and float(c) >= 0]
                if confs:
                    conf = (sum(confs) / len(confs)) / 100.0
            except Exception:  # noqa: BLE001
                pass
            return text.strip(), conf
        except Exception as exc:  # noqa: BLE001
            raise OcrFailure(f"Tesseract failed on page {page_number}: {exc}") from exc
