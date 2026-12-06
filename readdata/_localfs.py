"""Read local Parquet files through DuckDB without glob expansion."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, unquote

from fsspec import AbstractFileSystem


class LiteralLocalFileSystem(AbstractFileSystem):
    """Expose literal local file paths to DuckDB without interpreting *, ?, or [ as globs."""

    protocol = "readdatalocal"
    cachable = False

    @classmethod
    def resource(cls, path: str | Path) -> str:
        return f"{cls.protocol}://{quote(str(path), safe='')}"

    def _real_path(self, path: str) -> Path:
        return Path(unquote(self._strip_protocol(path)))

    def ls(self, path: str, detail: bool = True, **kwargs):
        real = self._real_path(path)
        if not real.is_file():
            raise FileNotFoundError(str(real))
        entry = self.info(path)
        return [entry] if detail else [entry["name"]]

    def info(self, path: str, **kwargs):
        real = self._real_path(path)
        if not real.is_file():
            raise FileNotFoundError(str(real))
        return {"name": self._strip_protocol(path), "size": real.stat().st_size, "type": "file"}

    def exists(self, path: str, **kwargs) -> bool:
        return self._real_path(path).is_file()

    def glob(self, path: str, **kwargs):
        name = self._strip_protocol(path)
        return [name] if self._real_path(path).is_file() else []

    def modified(self, path: str):
        real = self._real_path(path)
        if not real.is_file():
            raise FileNotFoundError(str(real))
        return datetime.fromtimestamp(real.stat().st_mtime, tz=timezone.utc)

    def _open(self, path: str, mode: str = "rb", **kwargs):
        if mode != "rb":
            raise ValueError("Release files are read-only")
        return open(self._real_path(path), "rb")
