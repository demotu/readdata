"""Manifest-backed access to named Parquet and binary resources in a local or hosted release."""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

from . import _figshare
from ._paths import relative_posix_path

ZENODO_FILES = "https://zenodo.org/api/records/{record}/files/"


def _import_duckdb():
    try:
        import duckdb
    except ImportError as exc:
        raise ImportError(
            "DuckDB is required for Release.table() and Release.connect(). "
            "Install it with: pip install 'readdata[release]'"
        ) from exc
    return duckdb


def _import_fsspec():
    try:
        import fsspec
    except ImportError as exc:
        raise ImportError(
            "fsspec is required to stream remote Release files. "
            "Install it with: pip install 'readdata[release]' (or 'readdata[http]')"
        ) from exc
    return fsspec


@dataclass(frozen=True)
class Release:
    """A release root with a ``metadata.json`` file declaring resources by name and path.

    Use ``local()``, ``http()``, ``zenodo()``, ``figshare()``, or ``auto()`` to select the
    source. Metadata is fetched on first use. ``connect()`` returns an independent DuckDB
    connection.
    """

    root: Path | str
    suffix: str = ""
    flat: bool = False
    _figshare: tuple[str, str | None] | None = None

    @classmethod
    def local(cls, directory: Path | str) -> Release:
        """Open a directory containing ``metadata.json`` and its release resources."""
        return cls(Path(directory).expanduser().resolve())

    @classmethod
    def http(cls, base: str, *, suffix: str = "", flat: bool = False) -> Release:
        """Open an HTTP(S) directory. Flat servers replace path separators with '_'."""
        url = urlsplit(base)
        if url.scheme not in ("http", "https") or not url.netloc or url.query or url.fragment:
            raise ValueError("Expected an HTTP(S) base directory URL")
        return cls(base.rstrip("/") + "/", suffix, flat)

    @classmethod
    def zenodo(cls, record: int | str) -> Release:
        """Open the public files in a numbered Zenodo record."""
        if not str(record).isascii() or not str(record).isdecimal():
            raise ValueError("Expected a numeric Zenodo record ID")
        return cls.http(ZENODO_FILES.format(record=record), suffix="/content", flat=True)

    @classmethod
    def figshare(cls, article: int | str, *, version: int | str | None = None) -> Release:
        """Open the public files in a numbered Figshare article (optionally pinned to ``version``).

        Resolves filenames (including ``metadata.json`` and byte sizes) via the Figshare v2 API,
        supporting both manifest-backed Parquet releases and direct byte-range streaming via
        :meth:`open_file`.
        """
        article_id, version_id = _figshare.validate_article(article, version)
        return cls(
            _figshare.article_url(article_id, version_id).rstrip("/") + "/",
            flat=True,
            _figshare=(article_id, version_id),
        )

    @classmethod
    def auto(
        cls,
        local: Path | str | Sequence[Path | str] | None = None,
        *,
        env: str | None = None,
        fallback: Release | None = None,
    ) -> Release:
        """Select a local release first (via ``env`` or ``local``), else ``fallback``.

        1. If ``env`` names an environment variable set to a non-blank path, open it with
           :meth:`local`.
        2. Otherwise inspect ``local`` (a directory or sequence of directories) and open the
           first one containing ``metadata.json``.
        3. Otherwise return ``fallback`` (e.g. ``Release.zenodo(...)`` or ``Release.figshare(...)``).
        """
        if fallback is not None and not isinstance(fallback, cls):
            raise TypeError(
                "Expected fallback to be a Release instance (e.g. Release.zenodo(...)), "
                f"got {type(fallback).__name__}"
            )
        if env is not None:
            configured = os.environ.get(env, "").strip()
            if configured:
                return cls.local(configured)
        if local is not None:
            candidates = (local,) if isinstance(local, (str, Path)) else local
            for candidate in candidates:
                directory = Path(candidate).expanduser()
                if (directory / "metadata.json").is_file():
                    return cls.local(directory)
        if fallback is not None:
            return fallback
        raise FileNotFoundError(
            "No local release (metadata.json) found and no fallback Release was provided."
        )

    @cached_property
    def _figshare_files(self) -> dict[str, _figshare.FigshareFile]:
        assert self._figshare is not None
        article_id, version_id = self._figshare
        return _figshare.fetch_files(article_id, version_id)

    def _resolve_figshare(self, path: str | PurePosixPath) -> _figshare.FigshareFile:
        relative = relative_posix_path(path, label="release-relative")
        name = relative.as_posix()
        entry = self._figshare_files.get(name)
        if entry is None and self.flat and "/" in name:
            entry = self._figshare_files.get(name.replace("/", "_"))
        if entry is None:
            assert self._figshare is not None
            article_id, version_id = self._figshare
            suffix = f" v{version_id}" if version_id is not None else ""
            raise FileNotFoundError(f"File {name!r} not found in Figshare article {article_id}{suffix}")
        return entry

    def list_files(self) -> list[str]:
        """Return sorted remote filenames for API-backed sources such as Figshare."""
        if self._figshare is None:
            raise NotImplementedError(
                "list_files() is only supported for API-backed sources such as Figshare"
            )
        return sorted(self._figshare_files)

    def location(self, path: str | PurePosixPath) -> str:
        """Resolve a release-relative POSIX file path to a local path or encoded URL."""
        relative = relative_posix_path(path, label="release-relative")
        if isinstance(self.root, Path):
            nested = self.root / relative
            # Downloading all files from a Zenodo record yields a flat directory.
            if len(relative.parts) > 1 and not nested.is_file():
                flat = self.root / "_".join(relative.parts)
                if flat.is_file():
                    return str(flat)
            return str(nested)
        if self._figshare is not None:
            return self._resolve_figshare(relative).download_url
        name = relative.as_posix()
        if self.flat:
            name = name.replace("/", "_")
        return self.root + quote(name, safe="/") + self.suffix

    def open_file(self, path: str | PurePosixPath, *, size: int | None = None):
        """Open a binary stream. Known byte size permits seeking even with a chunked HTTP HEAD."""
        if self._figshare is not None:
            entry = self._resolve_figshare(path)
            return self._open(entry.download_url, entry.size if size is None else size)
        return self._open(self.location(path), size)

    def _open(self, target: str, size: int | None):
        if isinstance(self.root, Path):
            return open(target, "rb")
        if sys.platform == "emscripten":
            _import_fsspec()
            from ._browser import open_http

            return open_http(target, size)
        fsspec = _import_fsspec()
        http = fsspec.filesystem("http")
        return http.open(target, "rb", block_size=64 * 1024, cache_type="readahead", size=size)

    def open_resource(self, name: str):
        """Open a named resource, using its manifest size for remote byte ranges."""
        spec = self.metadata["resources"][name]
        size = spec.get("bytes")
        if self._figshare is not None:
            entry = self._resolve_figshare(self.resource_path(name))
            return self._open(entry.download_url, entry.size if size is None else size)
        return self._open(self.resource_location(name), size)

    @cached_property
    def metadata(self) -> dict:
        """The decoded ``metadata.json`` document."""
        try:
            with self.open_file("metadata.json") as stream:
                return json.load(stream)
        except FileNotFoundError as exc:
            target = self.root if self._figshare else self.location("metadata.json")
            raise FileNotFoundError(
                f"Release metadata missing at {target}. "
                "Select the directory containing the downloaded metadata.json or configure a hosted release."
            ) from exc

    def resource_path(self, name: str) -> str:
        """Return the named resource's path for the selected source layout."""
        spec = self.metadata["resources"][name]
        path = spec["path"]
        deposit_name = spec.get("zenodo_filename", path.replace("/", "_"))
        if self.flat:
            return deposit_name
        if (
            isinstance(self.root, Path)
            and not (self.root / relative_posix_path(path, label="release-relative")).is_file()
            and (self.root / relative_posix_path(deposit_name, label="release-relative")).is_file()
        ):
            return deposit_name
        return path

    def resource_location(self, name: str) -> str:
        """Resolve a named resource using the paths declared in the manifest."""
        path = self.resource_path(name)
        if isinstance(self.root, Path):
            return str(self.root / relative_posix_path(path, label="release-relative"))
        return self.location(path)

    def table(self, name: str, *, connection=None):
        """Return a lazy DuckDB relation, optionally in an existing SQL session."""
        if PurePosixPath(self.metadata["resources"][name]["path"]).suffix.lower() != ".parquet":
            raise ValueError(f"Resource {name!r} is not a Parquet table")
        duckdb = _import_duckdb()
        con = connection if connection is not None else duckdb.connect()
        if sys.platform == "emscripten" and isinstance(self.root, str):
            _import_fsspec()
            from ._browser import ReleaseFileSystem

            fs = ReleaseFileSystem()
            if not con.filesystem_is_registered(fs.protocol):
                con.register_filesystem(fs)
            size = self.metadata["resources"][name].get("bytes")
            if self._figshare is not None:
                entry = self._resolve_figshare(self.resource_path(name))
                target, size = entry.download_url, (entry.size if size is None else size)
            else:
                target = self.resource_location(name)
            path = fs.resource(target, size)
        else:
            path = self.resource_location(name)
        return con.read_parquet(path, hive_partitioning=False)

    def connect(self, names: str | Iterable[str] | None = None):
        """Open a SQL session with views for the requested (default: all) Parquet resources.

        Use as a context manager or close the connection after your queries.
        """
        if names is None:
            names = [
                name
                for name, spec in self.metadata["resources"].items()
                if PurePosixPath(spec["path"]).suffix.lower() == ".parquet"
            ]
        elif isinstance(names, str):
            names = [names]
        duckdb = _import_duckdb()
        con = duckdb.connect()
        try:
            for name in names:
                self.table(name, connection=con).create_view(name)
        except BaseException:
            con.close()
            raise
        return con
