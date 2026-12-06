"""Tests for manifest-backed, named-resource releases."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from readdata import Release

duckdb = pytest.importorskip("duckdb")
pytest.importorskip("fsspec")


def test_query_named_tables_and_ignore_non_tabular_resources(tmp_path):
    tables = tmp_path / "observations"
    tables.mkdir()
    with duckdb.connect() as con:
        con.sql("SELECT * FROM (VALUES (1, 23), (2, 45)) t(site, value)").to_parquet(
            str(tables / "today's.parquet")
        )
        con.sql("SELECT 2 AS site, 'north' AS area").to_parquet(str(tables / "locations.parquet"))
    resources = {
        "measurements": {"path": "observations/today's.parquet"},
        "sampling sites": {"path": "observations/locations.parquet"},
        "attachment": {"path": "image.zip"},
    }
    (tmp_path / "metadata.json").write_text(json.dumps({"resources": resources}))
    release = Release.local(tmp_path)
    with release.connect() as con:
        query = 'SELECT value FROM measurements JOIN "sampling sites" USING (site)'
        assert con.sql(query).fetchall() == [(45,)]
        assert {t[0] for t in con.sql("SHOW TABLES").fetchall()} == {"measurements", "sampling sites"}
    with release.connect("measurements") as con:
        assert con.sql("SHOW TABLES").fetchall() == [("measurements",)]
    assert release.table("measurements").filter("site=2").fetchall() == [(2, 45)]
    with pytest.raises(ValueError, match="not a Parquet table"):
        release.table("attachment")


def test_remote_named_locations():
    assert Release.http("https://example.org/data").location("tables/a b.parquet") == (
        "https://example.org/data/tables/a%20b.parquet"
    )
    assert Release.zenodo(1234).location("tables/a.parquet") == (
        "https://zenodo.org/api/records/1234/files/tables_a.parquet/content"
    )
    with pytest.raises(ValueError, match="record ID"):
        Release.zenodo("abc")


@pytest.mark.parametrize("path", ["../outside", "/absolute", "https://elsewhere.test/file", ""])
def test_release_paths_stay_relative(tmp_path, path):
    with pytest.raises(ValueError, match="release-relative"):
        Release.local(tmp_path).location(path)


def test_read_flat_download_with_declared_deposit_name(tmp_path):
    spec = {"path": "tables/measurements.parquet", "zenodo_filename": "published_measurements.parquet"}
    (tmp_path / "metadata.json").write_text(json.dumps({"resources": {"measurements": spec}}))
    duckdb.sql("SELECT 17 AS k").to_parquet(str(tmp_path / spec["zenodo_filename"]))
    assert Release.local(tmp_path).table("measurements").fetchall() == [(17,)]


def test_missing_resource_preserves_declared_local_path(tmp_path):
    spec = {"path": "features/cells.parquet", "zenodo_filename": "published.parquet"}
    (tmp_path / "metadata.json").write_text(json.dumps({"resources": {"cells": spec}}))
    assert Release.local(tmp_path).resource_path("cells") == "features/cells.parquet"
    # A file with the default flat spelling cannot take an explicitly named resource's place.
    (tmp_path / "features_cells.parquet").touch()
    with pytest.raises(FileNotFoundError):
        Release.local(tmp_path).open_resource("cells")


def test_declared_flat_filename_wins_when_default_name_also_exists(tmp_path):
    spec = {"path": "tables/measurements.parquet", "zenodo_filename": "published.parquet"}
    (tmp_path / "metadata.json").write_text(json.dumps({"resources": {"measurements": spec}}))
    duckdb.sql("SELECT 17 AS k").to_parquet(str(tmp_path / "published.parquet"))
    duckdb.sql("SELECT 25 AS k").to_parquet(str(tmp_path / "tables_measurements.parquet"))
    assert Release.local(tmp_path).table("measurements").fetchall() == [(17,)]


def test_release_auto_resolution_order(tmp_path, monkeypatch):
    env_dir = tmp_path / "from_env"
    env_dir.mkdir()
    local_dir = tmp_path / "from_local"
    local_dir.mkdir()
    (local_dir / "metadata.json").write_text(json.dumps({"resources": {}}))
    missing_dir = tmp_path / "missing"
    fallback = Release.zenodo(24544934)

    # 1. Explicit env var takes precedence over local and fallback.
    monkeypatch.setenv("TEST_RELEASE_DATA", str(env_dir))
    assert Release.auto(local_dir, env="TEST_RELEASE_DATA", fallback=fallback) == Release.local(env_dir)

    # 2. Blank env var falls through to local directory containing metadata.json.
    monkeypatch.setenv("TEST_RELEASE_DATA", "   ")
    selected = Release.auto([missing_dir, local_dir], env="TEST_RELEASE_DATA", fallback=fallback)
    assert selected == Release.local(local_dir)

    # 3. Missing local directory falls back to remote Release.
    monkeypatch.delenv("TEST_RELEASE_DATA")
    assert Release.auto(missing_dir, env="TEST_RELEASE_DATA", fallback=fallback) == fallback

    # 4. Neither local nor fallback raises FileNotFoundError.
    with pytest.raises(FileNotFoundError, match="metadata.json"):
        Release.auto(missing_dir, env="TEST_RELEASE_DATA")

    # 5. Non-Release fallback raises TypeError.
    with pytest.raises(TypeError, match="Release instance"):
        Release.auto(missing_dir, fallback="https://example.org/data")  # type: ignore[arg-type]


def test_http_release_reads_metadata_and_resource(tmp_path):
    payload = b"binary-mesh-content"
    (tmp_path / "mesh.bin").write_bytes(payload)
    (tmp_path / "metadata.json").write_text(
        json.dumps({"resources": {"mesh": {"path": "mesh.bin", "bytes": len(payload)}}})
    )

    class QuietHandler(SimpleHTTPRequestHandler):
        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(tmp_path)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        rel = Release.http(f"http://{host}:{port}/")
        assert rel.metadata["resources"]["mesh"]["bytes"] == len(payload)
        with rel.open_resource("mesh") as stream:
            assert stream.read() == payload
    finally:
        server.shutdown()
        server.server_close()


def test_browser_reader_reuses_byte_ranges_and_distinguishes_sources(tmp_path, monkeypatch):
    from readdata import _browser

    payloads = {}
    for value in (13, 27):
        path = tmp_path / f"{value}.parquet"
        duckdb.sql(f"SELECT {value} AS measurement").to_parquet(str(path))
        payloads[f"https://example.org/{value}/table.parquet"] = path.read_bytes()
    reads = []

    def fetch(url, start=None, stop=None):
        reads.append((url, start, stop))
        return 206, payloads[url][start:stop]

    monkeypatch.setattr(_browser, "_request", fetch)
    _browser._blocks.clear()
    fs = _browser.ReleaseFileSystem()
    with duckdb.connect() as con:
        con.register_filesystem(fs)
        for url, data in payloads.items():
            name = fs.resource(url, len(data))
            assert con.read_parquet(name).fetchall()[0][0] == int(url.split("/")[-2])
            with _browser.open_http(url, len(data)) as stream:
                stream.seek(-4, 2)
                assert stream.read() == b"PAR1"
    assert reads == [(url, 0, len(data)) for url, data in payloads.items()]
    _browser._blocks.clear()


@pytest.mark.parametrize("contents", [b"hello", b""])
def test_unknown_size_browser_file_reuses_download(contents, monkeypatch):
    from readdata import _browser

    reads = []

    def fetch(url):
        reads.append(url)
        return contents

    monkeypatch.setattr(_browser, "_fetch", fetch)
    fs = _browser.ReleaseFileSystem()
    url = "https://example.org/unknown"
    path = fs.resource(url, None)
    assert fs.info(path)["size"] == len(contents)
    with fs.open(path) as first, fs.open(path) as second:
        assert first.read() == second.read() == contents
    empty = fs.resource("https://example.org/empty", 0)
    assert fs.size(empty) == 0
    with fs.open(empty) as stream:
        assert stream.read() == b""
    assert reads == [url]


@pytest.mark.parametrize(
    "response",
    ["full", "partial", "hidden-range", "short-full", "short-partial", "wrong-range", "missing"],
)
def test_browser_range_http_responses(response, monkeypatch):
    from readdata import _browser

    contents = bytes(range(31))
    requests = []
    monkeypatch.setattr(_browser, "BLOCK_SIZE", 8)

    class Request:
        def open(self, method, url, asynchronous):
            assert (method, asynchronous) == ("GET", False)

        def setRequestHeader(self, key, value):
            assert key == "Range"
            start, last = map(int, value.removeprefix("bytes=").split("-"))
            self.part = slice(start, last + 1)

        def send(self):
            requests.append(self.part)
            self.status = {
                "full": 200,
                "partial": 206,
                "hidden-range": 206,
                "short-full": 200,
                "short-partial": 206,
                "wrong-range": 206,
                "missing": 404,
            }[response]
            data = contents[self.part] if self.status == 206 else contents
            self.response = memoryview(data[:-1] if response.startswith("short") else data)

        def getResponseHeader(self, name):
            assert name == "Content-Range"
            if response == "hidden-range":
                return None
            # A misbehaving cache returns the right length from the wrong offset.
            start = self.part.start + (8 if response == "wrong-range" else 0)
            return f"bytes {start}-{start + self.part.stop - self.part.start - 1}/{len(contents)}"

    js = SimpleNamespace(
        XMLHttpRequest=SimpleNamespace(new=Request),
        Uint8Array=SimpleNamespace(new=lambda data: SimpleNamespace(to_py=lambda: data)),
    )
    monkeypatch.setitem(sys.modules, "js", js)
    with _browser.open_http(f"https://example.org/{response}", len(contents)) as stream:
        assert stream._fetch_range(13, 13) == stream._fetch_range(13, 11) == b""
        assert not requests
        stream.seek(10)
        if response in ("full", "partial", "hidden-range"):
            assert stream.read(12) == contents[10:22]
            stream.seek(3)
            assert stream.read(4) == contents[3:7]
            assert len(requests) == (1 if response == "full" else 3)
        else:
            with pytest.raises(OSError):
                stream.read(4)


def test_full_responses_are_shared_by_later_readers(monkeypatch):
    from readdata import _browser

    contents = bytes(range(40))
    requests = []

    def ignore_range(url, start=None, stop=None):
        requests.append(url)
        return 200, contents

    monkeypatch.setattr(_browser, "BLOCK_SIZE", 8)
    monkeypatch.setattr(_browser, "_request", ignore_range)
    monkeypatch.setattr(_browser, "_full_files", {})
    for _ in range(3):
        with _browser.open_http("https://example.org/no-range", len(contents)) as stream:
            stream.seek(30)
            assert stream.read(5) == contents[30:35]
    with _browser.open_http("https://example.org/other", len(contents)) as stream:
        assert stream.read(3) == contents[:3]
    assert requests == ["https://example.org/no-range", "https://example.org/other"]
    assert list(_browser._full_files) == [("https://example.org/other", len(contents))]


def test_multi_file_parquet_resource_and_union_by_name(tmp_path):
    parts = tmp_path / "parts"
    parts.mkdir()
    duckdb.sql("SELECT 1 AS id, 10 AS a").to_parquet(str(parts / "p1.parquet"))
    duckdb.sql("SELECT 2 AS id, 20 AS a").to_parquet(str(parts / "p2.parquet"))
    duckdb.sql("SELECT 3 AS id, 30 AS b").to_parquet(str(tmp_path / "flat_p3.parquet"))

    resources = {
        "same_schema": {"paths": ["parts/p1.parquet", "parts/p2.parquet"]},
        "mixed_schema": {
            "paths": [
                {"path": "parts/p1.parquet"},
                {"path": "parts/p3.parquet", "zenodo_filename": "flat_p3.parquet"},
            ],
            "union_by_name": True,
        },
        "bad_both": {"path": "parts/p1.parquet", "paths": ["parts/p2.parquet"]},
        "bad_empty": {"paths": []},
        "bad_non_parquet": {"paths": ["parts/p1.parquet", "parts/notes.txt"]},
    }
    (tmp_path / "metadata.json").write_text(json.dumps({"resources": resources}))
    rel = Release.local(tmp_path)

    assert rel.resource_paths("same_schema") == ["parts/p1.parquet", "parts/p2.parquet"]
    assert rel.resource_paths("mixed_schema") == ["parts/p1.parquet", "flat_p3.parquet"]
    assert len(rel.resource_locations("same_schema")) == 2
    assert rel.table("same_schema").order("id").fetchall() == [(1, 10), (2, 20)]
    assert rel.table("mixed_schema").order("id").fetchall() == [(1, 10, None), (3, None, 30)]

    with rel.connect(["same_schema", "mixed_schema"]) as con:
        assert con.sql("SELECT count(*) FROM same_schema").fetchall() == [(2,)]
        assert con.sql("SELECT id, a, b FROM mixed_schema ORDER BY id").fetchall() == [
            (1, 10, None),
            (3, None, 30),
        ]

    with pytest.raises(ValueError, match="resource_paths"):
        rel.resource_path("same_schema")
    with pytest.raises(ValueError, match="resource_locations"):
        rel.resource_location("same_schema")
    with pytest.raises(ValueError, match="open_file"):
        rel.open_resource("same_schema")
    with pytest.raises(ValueError, match="both 'path' and 'paths'"):
        rel.resource_paths("bad_both")
    with pytest.raises(ValueError, match="non-empty list"):
        rel.resource_paths("bad_empty")
    with pytest.raises(ValueError, match="not a Parquet table"):
        rel.table("bad_non_parquet")


def test_multi_file_browser_parquet_reads_all_shards(tmp_path, monkeypatch):
    from readdata import _browser

    payloads = {}
    for name, sql in (("p1.parquet", "SELECT 1 AS k"), ("p2.parquet", "SELECT 2 AS k")):
        path = tmp_path / name
        duckdb.sql(sql).to_parquet(str(path))
        payloads[f"https://example.org/data/{name}"] = path.read_bytes()
    manifest = {
        "resources": {
            "shards": {
                "paths": [
                    {"path": "p1.parquet", "bytes": len(payloads["https://example.org/data/p1.parquet"])},
                    {"path": "p2.parquet", "bytes": len(payloads["https://example.org/data/p2.parquet"])},
                ]
            }
        }
    }
    payloads["https://example.org/data/metadata.json"] = json.dumps(manifest).encode()

    def fetch(url, start=None, stop=None):
        data = payloads[url]
        if start is not None and stop is not None:
            return 206, data[start:stop]
        return 200, data

    monkeypatch.setattr(sys, "platform", "emscripten")
    monkeypatch.setattr(_browser, "_request", fetch)
    _browser._blocks.clear()
    rel = Release.http("https://example.org/data")
    assert rel.table("shards").order("k").fetchall() == [(1,), (2,)]
    _browser._blocks.clear()


def test_group_filtering_and_incremental_register_avoid_unneeded_http_requests(tmp_path):
    for name, val in (("s16_trials.parquet", 1), ("s16_signals.parquet", 2), ("s17_signals.parquet", 3)):
        duckdb.sql(f"SELECT {val} AS v").to_parquet(str(tmp_path / name))
    (tmp_path / "notes.txt").write_text("hi")
    resources = {
        "s16_trials": {"path": "s16_trials.parquet", "group": "santos16"},
        "s16_signals": {"path": "s16_signals.parquet", "groups": ["santos16", "signals"]},
        "s17_signals": {"path": "s17_signals.parquet", "groups": ["santos17", "signals"]},
        "notes": {"path": "notes.txt", "group": "santos16"},
    }
    (tmp_path / "metadata.json").write_text(json.dumps({"resources": resources}))
    log_path = tmp_path / "requests.log"
    log_path.write_text("", encoding="utf-8")

    # Run in a child process so older DuckDB builds (e.g. 1.5.x on Python 3.10)
    # that hold the GIL during create_view() never deadlock against an in-process HTTP thread.
    server_script = (
        "import sys\n"
        "from functools import partial\n"
        "from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer\n"
        "from pathlib import Path\n"
        "directory, log_path = sys.argv[1], Path(sys.argv[2])\n"
        "class Handler(SimpleHTTPRequestHandler):\n"
        "    def do_HEAD(self):\n"
        "        with log_path.open('a', encoding='utf-8') as f: f.write(self.path + '\\n')\n"
        "        super().do_HEAD()\n"
        "    def do_GET(self):\n"
        "        with log_path.open('a', encoding='utf-8') as f: f.write(self.path + '\\n')\n"
        "        super().do_GET()\n"
        "    def log_message(self, format, *args): return\n"
        "server = ThreadingHTTPServer(('127.0.0.1', 0), partial(Handler, directory=directory))\n"
        "print(server.server_address[1], flush=True)\n"
        "server.serve_forever()\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", server_script, str(tmp_path), str(log_path)],
        stdout=subprocess.PIPE,
        text=True,
    )
    assert proc.stdout is not None
    port = int(proc.stdout.readline().strip())

    def requested() -> list[str]:
        return log_path.read_text(encoding="utf-8").splitlines()

    try:
        rel = Release.http(f"http://127.0.0.1:{port}/")
        assert rel.table_names() == ["s16_trials", "s16_signals", "s17_signals"]
        assert rel.table_names(group="santos16") == ["s16_trials", "s16_signals"]
        assert rel.table_names(group="signals") == ["s16_signals", "s17_signals"]
        assert rel.table_names(group="missing") == []

        # Group-scoped connect touches only santos16 tables, never s17_signals.
        log_path.write_text("", encoding="utf-8")
        with rel.connect(group="santos16") as con:
            assert {r[0] for r in con.sql("SHOW TABLES").fetchall()} == {"s16_trials", "s16_signals"}
            assert con.sql("SELECT v FROM s16_trials").fetchall() == [(1,)]
        assert "/s17_signals.parquet" not in requested()

        # Empty connect performs zero Parquet fetches; register() loads views on demand.
        log_path.write_text("", encoding="utf-8")
        with rel.connect(()) as con:
            assert con.sql("SHOW TABLES").fetchall() == []
            assert requested() == []
            assert rel.register(con, "s16_trials") == ["s16_trials"]
            assert con.sql("SELECT v FROM s16_trials").fetchall() == [(1,)]
        assert "/s16_signals.parquet" not in requested()
        assert "/s17_signals.parquet" not in requested()

        with pytest.raises(ValueError, match="not both"):
            rel.connect("s16_trials", group="santos16")
        with pytest.raises(LookupError, match="missing"):
            rel.connect(group="missing")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def test_lazyframe_single_and_multi_file_with_union_by_name(tmp_path, monkeypatch):
    pl = pytest.importorskip("polars")

    duckdb.sql("SELECT 1 AS id, 10 AS a").to_parquet(str(tmp_path / "p1.parquet"))
    duckdb.sql("SELECT 2 AS id, 20 AS a").to_parquet(str(tmp_path / "p2.parquet"))
    duckdb.sql("SELECT 3 AS id, 30 AS b").to_parquet(str(tmp_path / "p3.parquet"))
    resources = {
        "one": {"path": "p1.parquet"},
        "same": {"paths": ["p1.parquet", "p2.parquet"]},
        "mixed": {"paths": ["p1.parquet", "p3.parquet"], "union_by_name": True},
        "blob": {"path": "data.bin"},
    }
    (tmp_path / "metadata.json").write_text(json.dumps({"resources": resources}))
    rel = Release.local(tmp_path)

    lf_one = rel.lazyframe("one")
    assert isinstance(lf_one, pl.LazyFrame)
    assert lf_one.collect().to_dicts() == [{"id": 1, "a": 10}]
    assert rel.lazyframe("same").sort("id").collect().to_dicts() == [
        {"id": 1, "a": 10},
        {"id": 2, "a": 20},
    ]
    assert rel.lazyframe("mixed").sort("id").collect().to_dicts() == [
        {"id": 1, "a": 10, "b": None},
        {"id": 3, "a": None, "b": 30},
    ]
    with pytest.raises(ValueError, match="not a Parquet table"):
        rel.lazyframe("blob")

    monkeypatch.setattr(sys, "platform", "emscripten")
    remote = Release.http("https://example.org/data")
    monkeypatch.setitem(remote.__dict__, "metadata", {"resources": {"one": {"path": "p1.parquet"}}})
    with pytest.raises(NotImplementedError, match="Pyodide"):
        remote.lazyframe("one")


def test_verify_local_release_checks_existence_size_and_sha256(tmp_path):
    import hashlib

    duckdb.sql("SELECT 1 AS a").to_parquet(str(tmp_path / "t1.parquet"))
    duckdb.sql("SELECT 2 AS a").to_parquet(str(tmp_path / "t2.parquet"))
    (tmp_path / "raw.bin").write_bytes(b"abc123")

    t1_bytes = (tmp_path / "t1.parquet").read_bytes()
    t2_bytes = (tmp_path / "t2.parquet").read_bytes()
    raw_bytes = (tmp_path / "raw.bin").read_bytes()

    manifest = {
        "resources": {
            "t1": {
                "path": "t1.parquet",
                "bytes": len(t1_bytes),
                "sha256": "SHA256:" + hashlib.sha256(t1_bytes).hexdigest().upper(),
                "group": "g1",
            },
            "shards": {
                "paths": [
                    {
                        "path": "t1.parquet",
                        "bytes": len(t1_bytes),
                        "sha256": hashlib.sha256(t1_bytes).hexdigest(),
                    },
                    {
                        "path": "t2.parquet",
                        "bytes": len(t2_bytes),
                        "sha256": hashlib.sha256(t2_bytes).hexdigest(),
                    },
                ],
                "group": "g2",
            },
            "raw": {"path": "raw.bin", "bytes": len(raw_bytes)},
        }
    }
    (tmp_path / "metadata.json").write_text(json.dumps(manifest))
    rel = Release.local(tmp_path)

    verified = rel.verify()
    assert set(verified) == {"t1", "shards", "raw"}
    assert len(verified["shards"]) == 2
    assert set(rel.verify(group="g1")) == {"t1"}
    with pytest.raises(ValueError, match="does not declare a sha256"):
        rel.verify(require_hash=True)
    assert set(rel.verify(["t1", "shards"], require_hash=True)) == {"t1", "shards"}

    # Corrupt content without changing file length -> SHA-256 mismatch caught.
    (tmp_path / "t2.parquet").write_bytes(b"\x00" * len(t2_bytes))
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        rel.verify("shards")
    # check_hash=False still verifies existence and byte size.
    assert rel.verify("shards", check_hash=False)["shards"][1] == tmp_path / "t2.parquet"

    # Change length -> size mismatch caught.
    (tmp_path / "raw.bin").write_bytes(b"short")
    with pytest.raises(ValueError, match="Size mismatch"):
        rel.verify("raw")

    # Missing file -> FileNotFoundError.
    (tmp_path / "raw.bin").unlink()
    with pytest.raises(FileNotFoundError, match="Missing file"):
        rel.verify("raw")

    # Remote release rejected.
    with pytest.raises(ValueError, match="only supports local releases"):
        Release.http("https://example.org/data").verify()


def test_local_release_with_glob_metacharacters_does_not_expand_siblings(tmp_path):
    selected = tmp_path / "PPDS [v1.1.1] 100%"
    sibling_v = tmp_path / "PPDS v 100%"
    sibling_1 = tmp_path / "PPDS 1 100%"
    for directory, value in ((selected, 1), (sibling_v, 2), (sibling_1, 3)):
        directory.mkdir()
        duckdb.sql(f"SELECT {value} AS v").to_parquet(str(directory / "t.parquet"))
    duckdb.sql("SELECT 10 AS v").to_parquet(str(selected / "extra.parquet"))
    duckdb.sql("SELECT 99 AS v").to_parquet(str(sibling_v / "only_sibling.parquet"))

    resources = {
        "single": {"path": "t.parquet"},
        "multi": {"paths": ["t.parquet", "extra.parquet"]},
        "missing": {"path": "only_sibling.parquet"},
    }
    (selected / "metadata.json").write_text(json.dumps({"resources": resources}))
    rel = Release.local(selected)

    assert rel.table("single").fetchall() == [(1,)]
    assert rel.table("multi").order("v").fetchall() == [(1,), (10,)]
    with rel.connect(["single", "multi"]) as con:
        assert con.sql("SELECT v FROM single").fetchall() == [(1,)]
        assert con.sql("SELECT v FROM multi ORDER BY v").fetchall() == [(1,), (10,)]
    with pytest.raises(duckdb.IOException):
        rel.table("missing").fetchall()

    pl = pytest.importorskip("polars")
    assert rel.lazyframe("single").collect().to_dicts() == [{"v": 1}]
    assert rel.lazyframe("multi").sort("v").collect().to_dicts() == [{"v": 1}, {"v": 10}]
    with pytest.raises(FileNotFoundError):
        rel.lazyframe("missing").collect()
    assert isinstance(rel.lazyframe("single"), pl.LazyFrame)


def test_browser_404_raises_file_not_found_and_caps_full_file_cache(monkeypatch):
    from readdata import _browser

    class Request404:
        def open(self, method, url, asynchronous):
            pass

        def send(self):
            self.status = 404
            self.response = b""

    js = SimpleNamespace(
        XMLHttpRequest=SimpleNamespace(new=Request404),
        Uint8Array=SimpleNamespace(new=lambda data: SimpleNamespace(to_py=lambda: data)),
    )
    monkeypatch.setitem(sys.modules, "js", js)
    monkeypatch.setattr(sys, "platform", "emscripten")
    rel = Release.http("https://example.org/missing")
    with pytest.raises(FileNotFoundError, match="Release metadata missing at"):
        _ = rel.metadata

    # Full-file fallback larger than MAX_FULL_FILE_BYTES is served without pinning memory globally.
    contents = bytes(range(64))
    monkeypatch.setattr(_browser, "BLOCK_SIZE", 8)
    monkeypatch.setattr(_browser, "MAX_FULL_FILE_BYTES", 32)
    monkeypatch.setattr(_browser, "_full_files", {})
    monkeypatch.setattr(_browser, "_request", lambda url, start=None, stop=None: (200, contents))
    with _browser.open_http("https://example.org/huge", len(contents)) as stream:
        stream.seek(10)
        assert stream.read(5) == contents[10:15]
    assert _browser._full_files == {}


def test_browser_unsized_multi_file_cache_avoids_redownload_and_read_only_fs(monkeypatch):
    from readdata import _browser
    from readdata._localfs import LiteralLocalFileSystem

    reads: list[str] = []

    def fetch(url: str) -> bytes:
        reads.append(url)
        return url.encode()

    monkeypatch.setattr(_browser, "_fetch", fetch)
    fs = _browser.ReleaseFileSystem()
    p1 = fs.resource("https://example.org/p1.parquet", None)
    p2 = fs.resource("https://example.org/p2.parquet", None)
    assert fs.info(p1)["size"] == len("https://example.org/p1.parquet")
    assert fs.info(p2)["size"] == len("https://example.org/p2.parquet")
    with fs.open(p1) as s1, fs.open(p2) as s2:
        assert s1.read() == b"https://example.org/p1.parquet"
        assert s2.read() == b"https://example.org/p2.parquet"
    assert reads == ["https://example.org/p1.parquet", "https://example.org/p2.parquet"]

    with pytest.raises(ValueError, match="read-only"):
        fs._open(p1, mode="wb")
    with pytest.raises(ValueError, match="read-only"):
        LiteralLocalFileSystem()._open("/tmp/x.parquet", mode="wb")


def test_table_and_lazyframe_union_by_name_override_and_register_group(tmp_path):
    duckdb.sql("SELECT 1 AS id, 10 AS a").to_parquet(str(tmp_path / "p1.parquet"))
    duckdb.sql("SELECT 2 AS id, 20 AS b").to_parquet(str(tmp_path / "p2.parquet"))
    manifest = {
        "resources": {
            "shards": {"paths": ["p1.parquet", "p2.parquet"], "group": "g1"},
        }
    }
    (tmp_path / "metadata.json").write_text(json.dumps(manifest))
    rel = Release.local(tmp_path)

    assert rel.table("shards", union_by_name=True).order("id").fetchall() == [
        (1, 10, None),
        (2, None, 20),
    ]
    pl = pytest.importorskip("polars")
    assert rel.lazyframe("shards", union_by_name=True).sort("id").collect().to_dicts() == [
        {"id": 1, "a": 10, "b": None},
        {"id": 2, "a": None, "b": 20},
    ]
    assert isinstance(rel.lazyframe("shards", union_by_name=True), pl.LazyFrame)

    with rel.connect(()) as con:
        assert rel.register(con, group="g1") == ["shards"]
        with pytest.raises(LookupError, match="nope"):
            rel.register(con, group="nope")


def test_local_glob_path_without_fsspec_gives_helpful_import_error(tmp_path, monkeypatch):
    import builtins

    selected = tmp_path / "dir [1]"
    selected.mkdir()
    duckdb.sql("SELECT 1 AS v").to_parquet(str(selected / "t.parquet"))
    (selected / "metadata.json").write_text(json.dumps({"resources": {"t": {"path": "t.parquet"}}}))
    rel = Release.local(selected)

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "fsspec":
            raise ImportError("No module named 'fsspec'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ImportError, match="glob characters"):
        rel.table("t")
