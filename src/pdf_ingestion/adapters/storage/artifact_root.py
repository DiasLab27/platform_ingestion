"""One output location: a local directory or an object storage prefix."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import fsspec

from pdf_ingestion.domain.exceptions.taxonomy import TransientInfrastructureError


def is_remote(location: str | Path) -> bool:
    """True for URIs such as `s3://bucket/prefix`; false for paths and `file://` URIs."""
    text = str(location)
    return "://" in text and not text.startswith("file://")


def resolve_location(location: str | Path) -> str:
    """Make a local path absolute; leave a remote URI as it is."""
    if is_remote(location):
        return str(location)
    return str(_local_path(location).expanduser().resolve())


def location_uri(location: str | Path) -> str:
    """The URI that identifies a stored file in events."""
    return str(location) if is_remote(location) else Path(resolve_location(location)).as_uri()


def _local_path(location: str | Path) -> Path:
    text = str(location)
    return Path(unquote(urlparse(text).path)) if text.startswith("file://") else Path(text)


class ArtifactRoot:
    """Reads and writes files by key below a root, through fsspec."""

    def __init__(
        self, root: str | Path, *, storage_options: dict[str, Any] | None = None
    ) -> None:
        if is_remote(root):
            self.root = str(root).rstrip("/")
            self._fs, self._base = fsspec.core.url_to_fs(self.root, **(storage_options or {}))
        else:
            self.root = str(_local_path(root))
            self._fs = fsspec.filesystem("file", auto_mkdir=True)
            self._base = str(Path(self.root).absolute())

    def location(self, key: str) -> str:
        """Path or URI of a key, as recorded in results and events."""
        return f"{self.root}/{key}"

    def write(self, key: str, content: str | bytes, *, overwrite: bool = True) -> str:
        data = content.encode("utf-8") if isinstance(content, str) else content
        try:
            self._fs.pipe_file(
                self._path(key), data, mode="overwrite" if overwrite else "create"
            )
        except Exception as exc:  # noqa: BLE001
            # Backends disagree on the error for a refused overwrite, so look at the key.
            if not overwrite and self.read(key) is not None:
                raise TransientInfrastructureError(
                    f"{self.location(key)} was already written by another run"
                ) from exc
            raise TransientInfrastructureError(
                f"Could not write {self.location(key)}: {exc}"
            ) from exc
        return self.location(key)

    def read(self, key: str) -> bytes | None:
        """Content of a key, or None when it does not exist."""
        try:
            return self._fs.cat_file(self._path(key))
        except FileNotFoundError:
            return None
        except Exception as exc:  # noqa: BLE001
            raise TransientInfrastructureError(
                f"Could not read {self.location(key)}: {exc}"
            ) from exc

    def names(self, folder: str, *, prefix: str = "") -> list[str]:
        """Sorted names of the files directly below a folder that start with a prefix."""
        entries = self._find(folder, prefix=prefix)
        parent = self._path(folder).strip("/")
        return sorted(
            name
            for folder_path, _, name in (entry.rpartition("/") for entry in entries)
            if name.startswith(prefix) and folder_path.strip("/") == parent
        )

    def keys(self, folder: str) -> list[str]:
        """Sorted keys of all files below a folder, at any depth."""
        base = f"{self._path(folder).strip('/')}/"
        return sorted(
            f"{folder}/{entry.strip('/').removeprefix(base)}" for entry in self._find(folder)
        )

    def _find(self, folder: str, *, prefix: str = "") -> list[str]:
        path = self._path(folder)
        # Other processes write here too, so never trust a cached listing.
        self._fs.invalidate_cache(path)
        try:
            # Object stores filter by prefix themselves; the others ignore the argument.
            return self._fs.find(path, prefix=prefix)
        except FileNotFoundError:
            return []
        except Exception as exc:  # noqa: BLE001
            raise TransientInfrastructureError(
                f"Could not list {self.location(folder)}: {exc}"
            ) from exc

    def delete(self, key: str) -> None:
        try:
            self._fs.rm_file(self._path(key))
        except FileNotFoundError:
            pass

    def _path(self, key: str) -> str:
        return f"{self._base.rstrip('/')}/{key}"
