"""PaddleOCR engine adapter."""

from __future__ import annotations

import io
import logging

from pdf_ingestion.domain.enums.engines import OcrEngineName
from pdf_ingestion.domain.exceptions.taxonomy import OcrFailure

logger = logging.getLogger(__name__)


class PaddleOcrEngine:
    name = OcrEngineName.PADDLE.value

    def __init__(self, *, lang: str = "en", use_gpu: bool = False) -> None:
        self._lang = lang
        self._use_gpu = use_gpu
        self._ocr = None

    def _client(self):
        if self._ocr is not None:
            return self._ocr
        try:
            from paddleocr import PaddleOCR  # type: ignore
        except ImportError as exc:
            raise OcrFailure(
                "PaddleOCR is not installed. Install with: pip install paddleocr"
            ) from exc
        # API differs across versions; keep kwargs minimal
        try:
            self._ocr = PaddleOCR(use_angle_cls=True, lang=self._lang, use_gpu=self._use_gpu)
        except TypeError:
            self._ocr = PaddleOCR(lang=self._lang)
        return self._ocr

    def ocr_image(self, image_bytes: bytes, *, page_number: int) -> tuple[str, float]:
        try:
            from PIL import Image  # type: ignore
        except ImportError as exc:
            raise OcrFailure("Pillow is required for PaddleOCR adapter") from exc

        try:
            image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
            # Some paddle versions accept numpy arrays / paths only
            import numpy as np  # type: ignore

            arr = np.array(image)
            result = self._client().ocr(arr, cls=True)
            lines: list[str] = []
            confidences: list[float] = []
            # result structure: list[list[[box, (text, conf)], ...]]
            pages = result or []
            for page in pages:
                if not page:
                    continue
                for item in page:
                    if not item or len(item) < 2:
                        continue
                    text_info = item[1]
                    if isinstance(text_info, (list, tuple)) and len(text_info) >= 2:
                        lines.append(str(text_info[0]))
                        try:
                            confidences.append(float(text_info[1]))
                        except (TypeError, ValueError):
                            pass
            text = "\n".join(lines).strip()
            conf = sum(confidences) / len(confidences) if confidences else 0.0
            return text, conf
        except OcrFailure:
            raise
        except Exception as exc:  # noqa: BLE001
            raise OcrFailure(f"PaddleOCR failed on page {page_number}: {exc}") from exc
