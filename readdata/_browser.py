"""Seekable HTTP reads in a Pyodide worker, including DuckDB's Python filesystem."""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timezone
from functools import lru_cache
from io import BytesIO
from urllib.parse import quote, unquote

from fsspec import AbstractFileSystem
from fsspec.spec import AbstractBufferedFile

BLOCK_SIZE = 512 * 1024
# Cap cached full-file fallbacks so non-Range mirrors cannot exhaust WASM memory.
MAX_FULL_FILE_BYTES = 32 * 1024 * 1024
# At most 24 MiB shared across short-lived DuckDB connections in this worker.
_blocks: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()
# A mirror that ignores Range returns whole files. Keep the latest one (up to
# MAX_FULL_FILE_BYTES) so new DuckDB handles do not download it again.
_full_files: dict[tuple[str, int], bytes] = {}


def _request(url: str, start: int | None = None, stop: int | None = None) -> tuple[int, bytes]:
    # The marimo kernel runs in a Web Worker. A synchronous request here gives
    # DuckDB and zipfile their normal seek/read interface without blocking the UI.
    from js import Uint8Array, XMLHttpRequest

    ranged = start is not None and stop is not None
    request = XMLHttpRequest.new()
    request.open("GET", url, False)
    request.responseType = "arraybuffer"
    if ranged:
        request.setRequestHeader("Range", f"bytes={start}-{stop - 1}")
    request.send()
    if request.status == 404:
        raise FileNotFoundError(f"HTTP 404 reading {url}")
    if request.status != 200 and not (ranged and request.status == 206):
        raise OSError(f"HTTP {request.status} reading {url}")
    data = Uint8Array.new(request.response).to_py().tobytes()
    if request.status == 206 and ranged:
        assert start is not None and stop is not None
        if len(data) != stop - start:
            raise OSError(f"Incomplete byte range from {url}")
        # Browsers hide Content-Range unless CORS exposes it; check it when visible.
        served = request.getResponseHeader("Content-Range")
        if served is not None and not str(served).startswith(f"bytes {start}-{stop - 1}/"):
            raise OSError(f"Unexpected byte range {served} from {url}")
    return request.status, data


def _fetch(url: str) -> bytes:
    return _request(url)[1]


class RangeFile(AbstractBufferedFile):
    def _fetch_range(self, start: int, end: int) -> bytes:
        end = min(end, self.size)
        if start >= end:
            return b""
        whole = _full_files.get((self.path, self.size))
        if whole is not None:
            return whole[start:end]
        first = start // BLOCK_SIZE * BLOCK_SIZE
        blocks = []
        for offset in range(first, end, BLOCK_SIZE):
            key = (self.path, self.size, offset)
            if key in _blocks:
                _blocks.move_to_end(key)
            else:
                status, data = _request(self.path, offset, min(offset + BLOCK_SIZE, self.size))
                if status == 200:
                    if len(data) != self.size:
                        raise OSError(f"Unexpected full response size from {self.path}")
                    if self.size > BLOCK_SIZE:
                        if self.size <= MAX_FULL_FILE_BYTES:
                            _full_files.clear()
                            _full_files[self.path, self.size] = data
                        return data[start:end]
                _blocks[key] = data
                if len(_blocks) > 48:
                    _blocks.popitem(last=False)
            blocks.append(_blocks[key])
        return b"".join(blocks)[start - first : end - first]


def open_http(url: str, size: int | None):
    if size is None:
        return BytesIO(_fetch(url))
    return RangeFile(None, url, size=size, cache_type="none")


class ReleaseFileSystem(AbstractFileSystem):
    """Make named remote Parquet resources visible to DuckDB without httpfs."""

    protocol = "readdatarelease"
    cachable = False

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # DuckDB can ask for the size before opening unsized resources (including multi-file shards).
        self._whole_file = lru_cache(maxsize=8)(_fetch)

    @classmethod
    def resource(cls, url: str, size: int | None) -> str:
        length = "unknown" if size is None else str(size)
        return f"{cls.protocol}://{length}/{quote(url, safe='')}"

    def info(self, path: str, **kwargs):
        name = self._strip_protocol(path)
        size, url = name.split("/", 1)
        length = len(self._whole_file(unquote(url))) if size == "unknown" else int(size)
        return {"name": name, "size": length, "type": "file"}

    def modified(self, path: str):
        # The pinned resources are immutable.
        return datetime(1970, 1, 1, tzinfo=timezone.utc)

    def _open(self, path: str, mode: str = "rb", **kwargs):
        if mode != "rb":
            raise ValueError("Release files are read-only")
        size, url = self._strip_protocol(path).split("/", 1)
        if size == "unknown":
            return BytesIO(self._whole_file(unquote(url)))
        return open_http(unquote(url), int(size))
