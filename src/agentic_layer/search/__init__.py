"""Search over approved documents, stored in PostgreSQL with pgvector."""

from agentic_layer.search.embeddings import Embedder, HashEmbedder, build_embedder
from agentic_layer.search.vector_index import PgVectorIndex

__all__ = ["Embedder", "HashEmbedder", "PgVectorIndex", "build_embedder"]
