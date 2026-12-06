"""Manifest-backed access to named Parquet and binary resources in a local or hosted release."""

from __future__ import annotations

import contextlib
import json
import os
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

from . import _figshare
from ._hash import file_sha256, normalize_sha256
from ._paths import relative_posix_path

ZENODO_FILES = "https://zenodo.org/api/records/{record}/files/"


def _import_duckdb():
    try:
        import duckdb
    except ImportError as exc:
        raise ImportError(
            "DuckDB is required for Release.table(), Release.register(), and Release.connect(). "
            "Install it with: pip install 'readdata[release]'"
        ) from exc
    return duckdb


def _import_fsspec(message: str | None = None):
    try:
        import fsspec
    except ImportError as exc:
        raise ImportError(
            message
            or "fsspec is required to stream remote Release files. "
            "Install it with: pip install 'readdata[release]' (or 'readdata[http]')"
        ) from exc
    return fsspec


def _import_polars():
    try:
        import polars
    except ImportError as exc:
        raise ImportError(
            "Polars is required for Release.lazyframe(). Install it with: pip install 'readdata[polars]'"
        ) from exc
    return polars


def _matches_group(spec: dict, group: str) -> bool:
    if spec.get("group") == group:
        return True
    groups = spec.get("groups")
    return isinstance(groups, (list, tuple)) and group in groups


@dataclass(frozen=True)
class Release:
    """A release root with a ``metadata.json`` file declaring resources by name and path.

    Use ``local()``, ``http()``, ``zenodo()``, ``figshare()``, or ``auto()`` to select the
    source. Metadata is fetched on first use. ``connect()`` returns an independent DuckDB
    connection, and ``lazyframe()`` returns a Polars ``LazyFrame`` for Parquet resources.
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
        record_str = str(record).strip()
        if not record_str or not record_str.isascii() or not record_str.isdecimal() or int(record_str) < 1:
            raise ValueError("Expected a positive numeric Zenodo record ID")
        return cls.http(ZENODO_FILES.format(record=record_str), suffix="/content", flat=True)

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
    def _figshare_files(self) -> dict[str, tuple[_figshare.FigshareFile, ...]]:
        assert self._figshare is not None
        article_id, version_id = self._figshare
        return _figshare.fetch_files(article_id, version_id)

    def _resolve_figshare(self, path: str | PurePosixPath) -> _figshare.FigshareFile:
        relative = relative_posix_path(path, label="release-relative")
        assert self._figshare is not None
        article_id, version_id = self._figshare
        return _figshare.find_file(
            self._figshare_files, relative.as_posix(), article=article_id, version=version_id
        )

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
            return Path(target).open("rb")
        if sys.platform == "emscripten":
            _import_fsspec()
            from ._browser import open_http

            return open_http(target, size)
        fsspec = _import_fsspec()
        http = fsspec.filesystem("http")
        return http.open(target, "rb", block_size=64 * 1024, cache_type="readahead", size=size)

    def _resource_entries(self, name: str) -> list[dict]:
        """Normalize a single-file ('path') or multi-file ('paths') resource spec into entry dicts."""
        spec = self.metadata["resources"][name]
        has_path = "path" in spec
        has_paths = "paths" in spec
        if has_path and has_paths:
            raise ValueError(f"Resource {name!r} cannot declare both 'path' and 'paths'")
        if has_path:
            if not isinstance(spec["path"], str):
                raise ValueError(f"Resource {name!r} 'path' must be a string")
            return [spec]
        if has_paths:
            raw_paths = spec["paths"]
            if not isinstance(raw_paths, (list, tuple)) or not raw_paths:
                raise ValueError(f"Resource {name!r} 'paths' must be a non-empty list")
            entries = []
            for item in raw_paths:
                if isinstance(item, str):
                    entries.append({"path": item})
                elif isinstance(item, dict) and isinstance(item.get("path"), str):
                    entries.append(item)
                else:
                    raise ValueError(
                        f"Resource {name!r} 'paths' entries must be strings or dicts with a 'path' string"
                    )
            return entries
        raise ValueError(f"Resource {name!r} must declare 'path' or 'paths'")

    def _entry_path(self, entry: dict) -> str:
        path = relative_posix_path(entry["path"], label="release-relative").as_posix()
        raw_deposit = entry.get("zenodo_filename")
        if raw_deposit is None:
            deposit_name = path.replace("/", "_")
        elif isinstance(raw_deposit, str):
            deposit_name = relative_posix_path(raw_deposit, label="release-relative").as_posix()
        else:
            raise ValueError(f"Expected 'zenodo_filename' to be a string, got {raw_deposit!r}")
        if self.flat:
            return deposit_name
        if (
            isinstance(self.root, Path)
            and not (self.root / relative_posix_path(path, label="release-relative")).is_file()
            and (self.root / relative_posix_path(deposit_name, label="release-relative")).is_file()
        ):
            return deposit_name
        return path

    def _entry_location(self, entry: dict) -> str:
        path = self._entry_path(entry)
        if isinstance(self.root, Path):
            return str(self.root / relative_posix_path(path, label="release-relative"))
        return self.location(path)

    def _is_parquet_resource(self, name: str) -> bool:
        entries = self._resource_entries(name)
        return all(PurePosixPath(entry["path"]).suffix.lower() == ".parquet" for entry in entries)

    def _select_resources(
        self,
        names: str | Iterable[str] | None,
        group: str | None,
        *,
        parquet_only: bool,
    ) -> list[str]:
        if names is not None and group is not None:
            raise ValueError("Pass either 'names' or 'group', not both")
        if names is not None:
            return [names] if isinstance(names, str) else list(names)
        selected = [
            name
            for name, spec in self.metadata["resources"].items()
            if (group is None or _matches_group(spec, group))
            and (not parquet_only or self._is_parquet_resource(name))
        ]
        if group is not None and not selected:
            kind = "Parquet resources" if parquet_only else "resources"
            raise LookupError(f"No {kind} found for group {group!r}")
        return selected

    def open_resource(self, name: str):
        """Open a single-file named resource, using its manifest size for remote byte ranges."""
        entries = self._resource_entries(name)
        if len(entries) != 1:
            raise ValueError(
                f"Resource {name!r} has {len(entries)} files; open individual files with open_file()"
            )
        entry = entries[0]
        size = entry.get("bytes")
        if self._figshare is not None:
            resolved = self._resolve_figshare(self._entry_path(entry))
            return self._open(resolved.download_url, resolved.size if size is None else size)
        return self._open(self._entry_location(entry), size)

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

    def table_names(self, *, group: str | None = None) -> list[str]:
        """List Parquet table names declared in ``metadata.json`` without opening any files."""
        return [
            name
            for name, spec in self.metadata["resources"].items()
            if (group is None or _matches_group(spec, group)) and self._is_parquet_resource(name)
        ]

    def resource_paths(self, name: str) -> list[str]:
        """Return all file paths for a single-file or multi-file resource in the active layout."""
        return [self._entry_path(entry) for entry in self._resource_entries(name)]

    def resource_path(self, name: str) -> str:
        """Return a single-file resource's path for the selected source layout."""
        paths = self.resource_paths(name)
        if len(paths) != 1:
            raise ValueError(f"Resource {name!r} has {len(paths)} files; use resource_paths()")
        return paths[0]

    def resource_locations(self, name: str) -> list[str]:
        """Resolve all files of a resource to local paths or URLs."""
        return [self._entry_location(entry) for entry in self._resource_entries(name)]

    def resource_location(self, name: str) -> str:
        """Resolve a single-file resource using the paths declared in the manifest."""
        locations = self.resource_locations(name)
        if len(locations) != 1:
            raise ValueError(f"Resource {name!r} has {len(locations)} files; use resource_locations()")
        return locations[0]

    def table(self, name: str, *, connection=None, union_by_name: bool | None = None):
        """Return a lazy DuckDB relation for a single-file or multi-file Parquet resource."""
        if not self._is_parquet_resource(name):
            raise ValueError(f"Resource {name!r} is not a Parquet table")
        duckdb = _import_duckdb()
        con = connection if connection is not None else duckdb.connect()
        entries = self._resource_entries(name)
        if sys.platform == "emscripten" and isinstance(self.root, str):
            _import_fsspec()
            from ._browser import ReleaseFileSystem

            fs = ReleaseFileSystem()
            if not con.filesystem_is_registered(fs.protocol):
                con.register_filesystem(fs)
            paths = []
            for entry in entries:
                size = entry.get("bytes")
                if self._figshare is not None:
                    resolved = self._resolve_figshare(self._entry_path(entry))
                    target, size = resolved.download_url, (resolved.size if size is None else size)
                else:
                    target = self._entry_location(entry)
                paths.append(fs.resource(target, size))
        else:
            paths = [self._entry_location(entry) for entry in entries]
            if isinstance(self.root, Path) and any(ch in path for path in paths for ch in "*?["):
                _import_fsspec(
                    "fsspec is required to read local Parquet files whose paths contain glob "
                    "characters (*, ?, [). Install it with: pip install 'readdata[release]'"
                )
                from ._localfs import LiteralLocalFileSystem

                fs = LiteralLocalFileSystem()
                if not con.filesystem_is_registered(fs.protocol):
                    con.register_filesystem(fs)
                paths = [fs.resource(path) for path in paths]
        source: str | list[str] = paths[0] if len(paths) == 1 else paths
        spec = self.metadata["resources"][name]
        use_union = bool(spec.get("union_by_name", False)) if union_by_name is None else bool(union_by_name)
        if use_union:
            return con.read_parquet(source, hive_partitioning=False, union_by_name=True)
        return con.read_parquet(source, hive_partitioning=False)

    def register(
        self,
        connection,
        names: str | Iterable[str] | None = None,
        *,
        group: str | None = None,
    ) -> list[str]:
        """Register DuckDB views for the selected Parquet resources on an existing connection."""
        selected = self._select_resources(names, group, parquet_only=True)
        for name in selected:
            self.table(name, connection=connection).create_view(name)
        return selected

    def connect(
        self,
        names: str | Iterable[str] | None = None,
        *,
        group: str | None = None,
    ):
        """Open a DuckDB session with views for the requested Parquet resources.

        Pass ``names`` (including ``()`` for an empty session to register views on demand with
        :meth:`register`) or ``group`` to avoid eagerly inspecting unrelated remote tables.
        Use as a context manager or close the connection after your queries.
        """
        selected = self._select_resources(names, group, parquet_only=True)
        duckdb = _import_duckdb()
        con = duckdb.connect()
        try:
            if isinstance(self.root, str) and sys.platform != "emscripten":
                with contextlib.suppress(Exception):
                    con.execute("SET enable_http_metadata_cache = true")
            for name in selected:
                self.table(name, connection=con).create_view(name)
        except BaseException:
            con.close()
            raise
        return con

    def lazyframe(self, name: str, *, union_by_name: bool | None = None, **kwargs):
        """Return a Polars ``LazyFrame`` scanning a single-file or multi-file Parquet resource.

        Works for local releases and HTTP(S) servers supporting standard range requests.
        For remote Zenodo or browser (Pyodide/WebAssembly) queries, prefer :meth:`table` or
        :meth:`connect`.
        """
        if not self._is_parquet_resource(name):
            raise ValueError(f"Resource {name!r} is not a Parquet table")
        if sys.platform == "emscripten" and isinstance(self.root, str):
            raise NotImplementedError(
                "Remote Release.lazyframe() is not supported in Pyodide/WebAssembly; "
                "use Release.table() or Release.connect()"
            )
        pl = _import_polars()
        locations = self.resource_locations(name)
        spec = self.metadata["resources"][name]
        use_union = bool(spec.get("union_by_name", False)) if union_by_name is None else bool(union_by_name)
        scan_kwargs = {"hive_partitioning": False, **kwargs}
        if isinstance(self.root, Path):
            scan_kwargs.setdefault("glob", False)
        if len(locations) == 1:
            return pl.scan_parquet(locations[0], **scan_kwargs)
        if use_union:
            return pl.concat(
                [pl.scan_parquet(loc, **scan_kwargs) for loc in locations],
                how="diagonal_relaxed",
            )
        return pl.scan_parquet(locations, **scan_kwargs)

    def verify(
        self,
        names: str | Iterable[str] | None = None,
        *,
        group: str | None = None,
        check_hash: bool = True,
        require_hash: bool = False,
    ) -> dict[str, list[Path]]:
        """Verify local release files against manifest existence, ``bytes``, and ``sha256``.

        Raises ``FileNotFoundError`` for missing files and ``ValueError`` for size or digest
        mismatches (or missing ``sha256`` when ``require_hash=True``).
        """
        if not isinstance(self.root, Path):
            raise ValueError("Release.verify() only supports local releases")
        if require_hash and not check_hash:
            raise ValueError("Cannot set require_hash=True when check_hash=False")
        selected = self._select_resources(names, group, parquet_only=False)
        verified: dict[str, list[Path]] = {}
        for name in selected:
            files: list[Path] = []
            for entry in self._resource_entries(name):
                file_path = Path(self._entry_location(entry))
                if not file_path.is_file():
                    raise FileNotFoundError(f"Missing file for resource {name!r}: {file_path}")
                expected_bytes = entry.get("bytes")
                if expected_bytes is not None:
                    if (
                        isinstance(expected_bytes, bool)
                        or not isinstance(expected_bytes, int)
                        or expected_bytes < 0
                    ):
                        raise ValueError(
                            f"Invalid byte size for resource {name!r} ({file_path}): "
                            f"expected non-negative int, got {expected_bytes!r}"
                        )
                    actual_bytes = file_path.stat().st_size
                    if actual_bytes != expected_bytes:
                        raise ValueError(
                            f"Size mismatch for resource {name!r} ({file_path}): "
                            f"expected {expected_bytes} bytes, got {actual_bytes}"
                        )
                if check_hash:
                    declared_hash = entry.get("sha256")
                    if declared_hash is not None:
                        expected_hash = normalize_sha256(declared_hash)
                        actual_hash = file_sha256(file_path)
                        if actual_hash != expected_hash:
                            raise ValueError(
                                f"SHA-256 mismatch for resource {name!r} ({file_path}): "
                                f"expected {expected_hash}, got {actual_hash}"
                            )
                    elif require_hash:
                        raise ValueError(
                            f"Resource {name!r} ({file_path.name}) does not declare a sha256 digest"
                        )
                files.append(file_path)
            verified[name] = files
        return verified
