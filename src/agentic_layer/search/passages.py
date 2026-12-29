"""Split a canonical document into passages that are safe to index."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from agentic_layer.tools.document_store import CanonicalView
from agentic_layer.tools.pii_scanner import mask_sensitive

MAX_PASSAGE_CHARS = 1500
_PADDING = re.compile(r"[ \t]{2,}|([.\-_])\1{3,}")  # table cells, dotted leaders, rules
_WORD = re.compile(r"\w{2}")


@dataclass(frozen=True, slots=True)
class Passage:
    page_number: int
    text: str


def split_document(view: CanonicalView) -> list[Passage]:
    """Passages never cross a page, so each search hit can cite one."""
    passages: list[Passage] = []
    for page_number in sorted({block.page_number for block in view.blocks}):
        # Mask the whole page first: a passage boundary could cut a secret in two.
        text = mask_sensitive(view.page_text(page_number).replace("\x00", ""))
        text = _PADDING.sub(lambda match: (match[1] or "") * 3 or " ", text)
        passages.extend(
            Passage(page_number, part) for part in _split(text) if _WORD.search(part)
        )
    return passages


def _split(text: str) -> Iterator[str]:
    """Pack paragraphs up to the limit; break longer ones between words."""
    current = ""
    for paragraph in re.split(r"\n\s*\n", text):
        paragraph = paragraph.strip()
        if current and len(current) + len(paragraph) + 2 > MAX_PASSAGE_CHARS:
            yield current
            current = ""
        while len(paragraph) > MAX_PASSAGE_CHARS:
            cut = max(paragraph.rfind(space, 1, MAX_PASSAGE_CHARS) for space in " \n")
            cut = cut if cut > 0 else MAX_PASSAGE_CHARS
            yield paragraph[:cut].strip()
            paragraph = paragraph[cut:].strip()
        if paragraph:
            current = f"{current}\n\n{paragraph}" if current else paragraph
    if current:
        yield current


__all__ = ["MAX_PASSAGE_CHARS", "Passage", "split_document"]
