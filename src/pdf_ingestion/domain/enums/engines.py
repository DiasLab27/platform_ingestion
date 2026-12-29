"""Parser, OCR, block and asset type enumerations."""

from enum import StrEnum


class ParserName(StrEnum):
    DOCLING = "docling"
    PYMUPDF = "pymupdf"
    NONE = "none"


class OcrEngineName(StrEnum):
    PADDLE = "paddleocr"
    TESSERACT = "tesseract"
    NONE = "none"


class OcrPolicy(StrEnum):
    AUTO = "auto"
    FORCE = "force"
    NEVER = "never"
    PAGES = "pages"


class BlockType(StrEnum):
    TITLE = "title"
    HEADING = "heading"
    PARAGRAPH = "paragraph"
    LIST = "list"
    TABLE = "table"
    CODE = "code"
    CAPTION = "caption"
    IMAGE_REFERENCE = "image_reference"
    CHART_REFERENCE = "chart_reference"
    DIAGRAM_REFERENCE = "diagram_reference"
    COMPLEX_TABLE_REFERENCE = "complex_table_reference"
    PAGE_BREAK = "page_break"
    UNKNOWN = "unknown"


class VisualAssetType(StrEnum):
    IMAGE = "image"
    CHART = "chart"
    DIAGRAM = "diagram"
    COMPLEX_TABLE = "complex_table"
    FIGURE = "figure"
    UNKNOWN_VISUAL = "unknown_visual"


class ExtractionMethod(StrEnum):
    NATIVE_TEXT = "native_text"
    DOCLING = "docling"
    PYMUPDF = "pymupdf"
    OCR_PADDLE = "ocr_paddle"
    OCR_TESSERACT = "ocr_tesseract"
    RENDERED_CROP = "rendered_crop"
    DERIVED = "derived"
