"""Text embeddings.

* `HashEmbedder`   - deterministic and offline. Matches shared words, not meaning.
* `OpenAIEmbedder` - semantic, but sends the text to OpenAI, so it is opt-in.

Vectors from different models cannot be compared. The index stores the model name
with every vector and only searches vectors of the current model.
"""

from __future__ import annotations

import hashlib
import math
import re
import struct
import unicodedata
from collections import Counter
from collections.abc import Sequence
from typing import Protocol

from agentic_layer.config import Settings
from agentic_layer.persistence.models import EMBEDDING_DIMENSIONS

_WORD = re.compile(r"\w{2,}")
_BATCH_SIZE = 100
_SLOTS_PER_WORD = 4

# English and French words that say nothing about the topic, without accents.
_STOPWORDS = frozenset(
    """
    about after all also an and any are as at be been but by can could did do does for from
    had has have he her his how if in into is it its may more most my no nor not of on or
    other our she should so some such than that the their them then there these they this
    those to under was we were what when where which while who why will with would you your
    au aux avec ce ces cette comme dans de des du elle elles en est et etre eux il ils je la
    le les leur leurs lui ma mais mes meme moi mon ne nos notre nous on ont ou par pas plus
    pour qu que qui sa sans se ses si son sont sur ta te tes toi ton tu un une vos votre vous
    """.split()
)


class Embedder(Protocol):
    model: str

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """One vector of EMBEDDING_DIMENSIONS per text, in the same order."""
        ...


class HashEmbedder:
    """Word counts hashed into a fixed number of dimensions.

    Each word adds to several signed slots. Two different words may share one slot, but
    hardly ever all of them, so an accidental match stays much weaker than a real one.
    """

    model = "hash-v1"

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed(text) for text in texts]

    @staticmethod
    def _embed(text: str) -> list[float]:
        # Fold case and accents, so "Sécurité" matches "securite".
        decomposed = unicodedata.normalize("NFKD", text.casefold())
        folded = "".join(char for char in decomposed if not unicodedata.combining(char))
        vector = [0.0] * EMBEDDING_DIMENSIONS
        words = Counter(word for word in _WORD.findall(folded) if word not in _STOPWORDS)
        for word, count in words.items():
            weight = 1.0 + math.log(count)  # the tenth mention adds less than the first
            digest = hashlib.blake2b(word.encode("utf-8"), digest_size=4 * _SLOTS_PER_WORD)
            for (value,) in struct.iter_unpack(">I", digest.digest()):
                sign = 1.0 if value & 1 else -1.0
                vector[(value >> 1) % EMBEDDING_DIMENSIONS] += sign * weight
        norm = math.sqrt(sum(value * value for value in vector))
        return [value / norm for value in vector] if norm else vector


class OpenAIEmbedder:
    def __init__(self, *, model: str, timeout: float = 60.0) -> None:
        try:
            from openai import AsyncOpenAI
        except ImportError as exc:  # pragma: no cover
            raise ImportError("openai is not installed. Run: uv sync --extra llm") from exc
        self.model = model
        self._client = AsyncOpenAI(timeout=timeout)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), _BATCH_SIZE):
            response = await self._client.embeddings.create(
                model=self.model,
                input=list(texts[start : start + _BATCH_SIZE]),
                dimensions=EMBEDDING_DIMENSIONS,
            )
            vectors.extend(item.embedding for item in response.data)
        return vectors


def build_embedder(settings: Settings) -> Embedder:
    if settings.embedding_provider == "openai":
        return OpenAIEmbedder(
            model=settings.embedding_model, timeout=settings.llm_timeout_seconds
        )
    return HashEmbedder()


__all__ = ["Embedder", "HashEmbedder", "OpenAIEmbedder", "build_embedder"]
