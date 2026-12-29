"""fsspec-based streaming source adapter (local/S3/ADLS/GCS/HTTP)."""

from __future__ import annotations

import hashlib
import logging
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import fsspec

from pdf_ingestion.domain.exceptions.taxonomy import (
    FileSizeViolationError,
    TransientInfrastructureError,
)
from pdf_ingestion.domain.models.request import SourceArtifact

logger = logging.getLogger(__name__)

_CHUNK = 1024 * 1024  # 1 MiB


class FsspecSourceAdapter:
    """
    Streams remote/local objects to a temporary file while hashing.

    Never loads the full PDF into memory.
    """

    def __init__(self, *, storage_options: dict[str, Any] | None = None, tmp_dir: str | None = None) -> None:
        self._storage_options = storage_options or {}
        self._tmp_dir = tmp_dir

    def retrieve(self, source_uri: str, *, max_bytes: int, document_id: str) -> SourceArtifact:
        retrieved_at = datetime.now(UTC)
        fs, path = self._fs_open_path(source_uri)
        tmp = tempfile.NamedTemporaryFile(
            prefix=f"pdf-{document_id}-",
            suffix=".pdf",
            delete=False,
            dir=self._tmp_dir,
        )
        local_path = Path(tmp.name)
        digest = hashlib.sha256()
        size = 0
        source_metadata: dict[str, Any] = {"scheme": urlparse(source_uri).scheme or "file"}

        try:
            try:
                info = fs.info(path)
                source_metadata["remote_size"] = info.get("size")
                source_metadata["remote_mtime"] = info.get("mtime") or info.get("LastModified")
            except Exception:  # noqa: BLE001
                pass

            with fs.open(path, "rb") as src, tmp:
                while True:
                    chunk = src.read(_CHUNK)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        tmp.close()
                        local_path.unlink(missing_ok=True)
                        raise FileSizeViolationError(
                            f"File exceeds maximum size of {max_bytes} bytes"
                        )
                    digest.update(chunk)
                    tmp.write(chunk)
        except FileSizeViolationError:
            raise
        except Exception as exc:  # noqa: BLE001
            local_path.unlink(missing_ok=True)
            raise TransientInfrastructureError(f"Failed to retrieve {self._safe_uri(source_uri)}: {exc}") from exc

        return SourceArtifact(
            document_id=document_id,
            source_uri=source_uri,
            local_path=local_path,
            checksum_sha256=digest.hexdigest(),
            size_bytes=size,
            retrieved_at=retrieved_at,
            source_metadata=source_metadata,
        )

    def cleanup(self, artifact: SourceArtifact) -> None:
        try:
            artifact.local_path.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            logger.warning("Failed to delete temp file %s", artifact.local_path)

    def _fs_open_path(self, source_uri: str) -> tuple[Any, str]:
        # Support bare local paths
        if "://" not in source_uri:
            source_uri = Path(source_uri).expanduser().resolve().as_uri()
        fs, paths = fsspec.core.url_to_fs(source_uri, **self._storage_options)
        path = paths if isinstance(paths, str) else paths[0]
        return fs, path

    @staticmethod
    def _safe_uri(uri: str) -> str:
        """Strip query credentials from URIs for logs/errors."""
        parsed = urlparse(uri)
        if not parsed.query and not parsed.password:
            return uri
        netloc = parsed.hostname or ""
        if parsed.port:
            netloc = f"{netloc}:{parsed.port}"
        if parsed.username:
            netloc = f"{parsed.username}:***@{netloc}"
        return parsed._replace(netloc=netloc, query="").geturl()
