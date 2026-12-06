"""Tests for Figshare v2 article resolution in Repo and Release."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from zipfile import ZipFile

import pytest

from readdata import Release, Repo, _figshare

# Run the mock Figshare server in a child process so older DuckDB builds (e.g. 1.5.x on Python 3.10)
# that hold the GIL during create_view() never deadlock against an in-process Python HTTP thread.
_SERVER_SCRIPT = """
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

files_dir = Path(sys.argv[1])
article_files = json.loads(sys.argv[2])
log_path = Path(sys.argv[3])

class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def do_HEAD(self):
        self._handle(body=False)

    def do_GET(self):
        self._handle(body=True)

    def _handle(self, body: bool):
        with log_path.open("a", encoding="utf-8") as log:
            log.write(self.path + "\\n")
        host, port = self.server.server_address
        base = f"http://{host}:{port}"
        if self.path in ("/v2/articles/5722711", "/v2/articles/5722711/versions/2"):
            payload = json.dumps(
                {
                    "id": 5722711,
                    "files": [
                        {**item, "download_url": f"{base}/files/{item['id']}"}
                        for item in article_files
                    ],
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if body:
                self.wfile.write(payload)
            return

        if self.path.startswith("/files/"):
            file_id = self.path.removeprefix("/files/")
            if (files_dir / file_id).is_file():
                self.send_response(302)
                self.send_header("Location", f"{base}/storage/{file_id}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

        if self.path.startswith("/storage/"):
            file_id = self.path.removeprefix("/storage/")
            target = files_dir / file_id
            if target.is_file():
                data = target.read_bytes()
                range_header = self.headers.get("Range")
                if range_header and range_header.startswith("bytes="):
                    start_s, end_s = range_header.removeprefix("bytes=").split("-", 1)
                    start = int(start_s) if start_s else max(0, len(data) - int(end_s))
                    end = min(int(end_s), len(data) - 1) if start_s and end_s else len(data) - 1
                    chunk = data[start : end + 1]
                    self.send_response(206)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    if body:
                        self.wfile.write(chunk)
                    return
                self.send_response(200)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if body:
                    self.wfile.write(data)
                return

        self.send_response(404)
        self.send_header("Content-Length", "0")
        self.end_headers()

server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
print(server.server_address[1], flush=True)
server.serve_forever()
"""


@pytest.fixture
def figshare_server(tmp_path, monkeypatch):
    """Serve a mock Figshare v2 article API plus 302-redirected file downloads."""
    files_dir = tmp_path / "files"
    files_dir.mkdir()
    log_path = tmp_path / "requests.log"
    log_path.write_text("", encoding="utf-8")

    (files_dir / "1001").write_bytes(b"time,force\n0.0,100.5\n")
    zip_path = files_dir / "1002"
    with ZipFile(zip_path, "w") as archive:
        archive.writestr("trial01.txt", "frame\tfz\n1\t500\n")

    # Figshare allows several different files with the same name in one article.
    (files_dir / "1005").write_bytes(b"old subject info\n")
    (files_dir / "1006").write_bytes(b"corrected subject info\n")

    article_files = [
        {"id": 1001, "name": "info.csv", "size": (files_dir / "1001").stat().st_size},
        {"id": 1002, "name": "trials.zip", "size": zip_path.stat().st_size},
        {"id": 1005, "name": "dup.txt", "size": (files_dir / "1005").stat().st_size},
        {"id": 1006, "name": "dup.txt", "size": (files_dir / "1006").stat().st_size},
    ]

    try:
        import duckdb
    except ImportError:
        duckdb = None

    if duckdb is not None:
        parquet_path = files_dir / "1003"
        duckdb.sql("SELECT 1 AS subject, 42.5 AS peak_force").to_parquet(str(parquet_path))
        meta = {
            "resources": {
                "summary": {"path": "features/summary.parquet"},
                "trials": {"path": "trials.zip", "bytes": zip_path.stat().st_size},
            }
        }
        meta_path = files_dir / "1004"
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        article_files.extend(
            [
                {
                    "id": 1003,
                    "name": "features_summary.parquet",
                    "size": parquet_path.stat().st_size,
                },
                {
                    "id": 1004,
                    "name": "metadata.json",
                    "size": meta_path.stat().st_size,
                },
            ]
        )

    proc = subprocess.Popen(
        [sys.executable, "-c", _SERVER_SCRIPT, str(files_dir), json.dumps(article_files), str(log_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    port_line = proc.stdout.readline().strip()
    assert port_line.isdecimal(), proc.stderr.read() if proc.stderr else "Server failed to start"
    base = f"http://127.0.0.1:{port_line}"
    monkeypatch.setattr(_figshare, "FIGSHARE_ARTICLE", base + "/v2/articles/{article}")
    monkeypatch.setattr(
        _figshare,
        "FIGSHARE_ARTICLE_VERSION",
        base + "/v2/articles/{article}/versions/{version}",
    )
    try:
        yield base, lambda: log_path.read_text(encoding="utf-8").splitlines()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def test_figshare_validation():
    for bad in ("abc", "", 0, -5):
        with pytest.raises(ValueError, match="Figshare article ID"):
            Repo.figshare(bad)
        with pytest.raises(ValueError, match="Figshare article ID"):
            Release.figshare(bad)
    for bad_ver in ("v2", "", 0, -1):
        with pytest.raises(ValueError, match="Figshare version"):
            Repo.figshare(5722711, version=bad_ver)
        with pytest.raises(ValueError, match="Figshare version"):
            Release.figshare(5722711, version=bad_ver)


def test_repo_figshare_lists_downloads_preserves_filename_and_caches(tmp_path, figshare_server):
    _, get_requests = figshare_server
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    cache = tmp_path / "cache"

    wbds = Repo.figshare(5722711, version=2, start_dir=empty_dir, cache_dir=cache)
    names = wbds.list_files()
    assert "info.csv" in names and "trials.zip" in names

    expected_sha = hashlib.sha256(b"time,force\n0.0,100.5\n").hexdigest()
    first = wbds.file("info.csv", sha256=expected_sha)
    assert first.name == "info.csv"
    assert first.read_bytes() == b"time,force\n0.0,100.5\n"

    # Second call uses cache without hitting the download endpoint again.
    count_before = len(get_requests())
    second = wbds.file("info.csv", sha256=expected_sha)
    assert second == first
    assert len(get_requests()) == count_before

    # Local copy takes precedence without touching the Figshare API.
    local_dir = tmp_path / "local_checkout"
    local_dir.mkdir()
    (local_dir / "info.csv").write_bytes(b"local override")
    local_repo = Repo.figshare(5722711, version=2, start_dir=local_dir, cache_dir=cache)
    assert local_repo.file("info.csv") == (local_dir / "info.csv").resolve()

    with pytest.raises(FileNotFoundError, match="missing.csv"):
        wbds.url("missing.csv")


def test_figshare_duplicate_filenames_are_rejected_not_guessed(tmp_path, figshare_server):
    _, get_requests = figshare_server
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    cache = tmp_path / "cache"

    latest = Repo.figshare(5722711, start_dir=empty_dir, cache_dir=cache)
    assert latest.list_files().count("dup.txt") == 1
    ambiguous = r"2 different files named 'dup.txt' \(file IDs 1005 .*, 1006 .*pin version="
    with pytest.raises(LookupError, match=ambiguous):
        latest.file("dup.txt")
    pinned = Repo.figshare(5722711, version=2, start_dir=empty_dir, cache_dir=cache)
    with pytest.raises(LookupError, match=r"v2 has 2 different files.*by its ID"):
        pinned.url("dup.txt")
    assert not any(path.startswith(("/files/1005", "/files/1006")) for path in get_requests())

    # Unique names in the same article still resolve.
    assert latest.file("info.csv").read_bytes() == b"time,force\n0.0,100.5\n"

    with pytest.raises(LookupError, match="dup.txt"):
        Release.figshare(5722711).open_file("dup.txt")


def test_repo_github_list_files_raises_not_implemented():
    with pytest.raises(NotImplementedError):
        Repo.github("BMClab/BMC", ref="master").list_files()


def test_figshare_rejects_non_http_download_url(monkeypatch):
    import urllib3

    payload = json.dumps(
        {"id": 1, "files": [{"id": 10, "name": "evil.parquet", "download_url": "file:///etc/passwd"}]}
    ).encode("utf-8")

    class FakeResponse:
        status = 200
        data = payload

    monkeypatch.setattr(urllib3, "request", lambda *args, **kwargs: FakeResponse())
    with pytest.raises(ValueError, match="Unsupported Figshare download URL"):
        _figshare.fetch_files("1")


def test_figshare_find_file_error_messages():
    files = {
        "dup.txt": (
            _figshare.FigshareFile(id=1, name="dup.txt", download_url="https://example.org/1", size=None),
            _figshare.FigshareFile(id=2, name="dup.txt", download_url="https://example.org/2", size=42),
        )
    }
    with pytest.raises(FileNotFoundError, match=r"features/missing\.parquet"):
        _figshare.find_file(files, "features/missing.parquet", article="99", version=None)
    with pytest.raises(LookupError, match=r"1 \(unknown size\), 2 \(42 bytes\)"):
        _figshare.find_file(files, "dup.txt", article="99", version="1")


def test_release_figshare_streams_zip_and_queries_parquet(figshare_server):
    pytest.importorskip("duckdb")
    pytest.importorskip("fsspec")

    rel = Release.figshare(5722711, version=2)
    assert "trials.zip" in rel.list_files()
    assert rel.location("trials.zip").endswith("/files/1002")

    # Byte-range streaming into ZIP without passing size manually.
    with rel.open_file("trials.zip") as stream, ZipFile(stream) as archive:
        assert archive.read("trial01.txt") == b"frame\tfz\n1\t500\n"

    # Manifest-backed Parquet query over flat Figshare filenames + 302 redirect.
    assert rel.table("summary").fetchall() == [(1, 42.5)]
    with rel.connect(["summary"]) as con:
        assert con.sql("SELECT peak_force FROM summary").fetchall() == [(42.5,)]

    with rel.open_resource("trials") as stream, ZipFile(stream) as archive:
        assert archive.namelist() == ["trial01.txt"]

    with pytest.raises(FileNotFoundError, match="absent.parquet"):
        rel.location("absent.parquet")
