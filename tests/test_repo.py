"""Tests for local-first repository and HTTP file resolution."""

from __future__ import annotations

import hashlib
import os
import stat
import sys
import tempfile
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from readdata import Repo, repo_file
from readdata import repo as repo_module


class _CountingHandler(SimpleHTTPRequestHandler):
    requests: list[str]

    def do_GET(self):
        self.requests.append(self.path)
        super().do_GET()

    def log_message(self, format, *args):
        return


@pytest.fixture
def file_server(tmp_path):
    root = tmp_path / "remote_root"
    (root / "data").mkdir(parents=True)
    (root / "data" / "walk.trc").write_bytes(b"frame,x,y\n1,2,3\n")
    (root / "data" / "space name.txt").write_bytes(b"hello world")

    requests: list[str] = []

    class Handler(_CountingHandler):
        pass

    Handler.requests = requests
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(root)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        yield f"http://{host}:{port}/", root, requests
    finally:
        server.shutdown()
        server.server_close()


def test_repo_file_prefers_local_parent_directory(tmp_path, file_server):
    base_url, _, requests = file_server
    checkout = tmp_path / "checkout"
    nested = checkout / "notebooks" / "gait"
    nested.mkdir(parents=True)
    (checkout / ".git").mkdir()
    local_asset = checkout / "data" / "walk.trc"
    local_asset.parent.mkdir(parents=True)
    local_asset.write_bytes(b"local copy")

    resolved = repo_file("data/walk.trc", base_url=base_url, start_dir=nested, cache_dir=tmp_path / "cache")
    assert resolved == local_asset.resolve()
    assert resolved.read_bytes() == b"local copy"
    assert requests == []


def test_repo_file_uses_marimo_notebook_dir_when_available(tmp_path, file_server, monkeypatch):
    base_url, _, requests = file_server
    checkout = tmp_path / "bmc"
    nb_dir = checkout / "notebooks"
    nb_dir.mkdir(parents=True)
    (checkout / ".git").write_text("gitdir: ../.git/worktrees/bmc\n")  # a worktree's .git is a file
    asset = checkout / "data" / "walk.trc"
    asset.parent.mkdir(parents=True)
    asset.write_bytes(b"from marimo dir")

    fake_marimo = SimpleNamespace(notebook_dir=lambda: nb_dir)
    monkeypatch.setitem(sys.modules, "marimo", fake_marimo)

    resolved = repo_file("data/walk.trc", base_url=base_url, cache_dir=tmp_path / "cache")
    assert resolved == asset.resolve()
    assert requests == []


def test_repo_file_downloads_and_caches_when_missing_locally(tmp_path, file_server):
    base_url, _, requests = file_server
    empty_dir = tmp_path / "isolated"
    empty_dir.mkdir()
    cache = tmp_path / "cache"

    first = repo_file("data/space name.txt", base_url=base_url, start_dir=empty_dir, cache_dir=cache)
    second = repo_file("data/space name.txt", base_url=base_url, start_dir=empty_dir, cache_dir=cache)

    assert first == second
    assert first.read_bytes() == b"hello world"
    assert requests == ["/data/space%20name.txt"]


def test_repo_file_local_false_skips_local_copy(tmp_path, file_server):
    base_url, _, requests = file_server
    checkout = tmp_path / "checkout"
    local_asset = checkout / "data" / "walk.trc"
    local_asset.parent.mkdir(parents=True)
    local_asset.write_bytes(b"stale local")

    fetched = repo_file(
        "data/walk.trc",
        base_url=base_url,
        start_dir=checkout,
        local=False,
        cache_dir=tmp_path / "cache",
    )
    assert fetched != local_asset
    assert fetched.read_bytes() == b"frame,x,y\n1,2,3\n"
    assert requests == ["/data/walk.trc"]


def test_repo_file_local_false_refetches_instead_of_reusing_stale_cache(tmp_path, file_server):
    base_url, remote_root, requests = file_server
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    fetch = partial(
        repo_file, "data/walk.trc", base_url=base_url, start_dir=empty_dir, cache_dir=tmp_path / "cache"
    )

    assert fetch(local=False).read_bytes() == b"frame,x,y\n1,2,3\n"
    (remote_root / "data" / "walk.trc").write_bytes(b"frame,x,y\n9,9,9\n")  # e.g. branch 'main' moved

    # The default mode reuses the cached download...
    assert fetch().read_bytes() == b"frame,x,y\n1,2,3\n"
    assert len(requests) == 1
    # ...while local=False fetches the current remote file and refreshes the cache.
    assert fetch(local=False).read_bytes() == b"frame,x,y\n9,9,9\n"
    assert len(requests) == 2
    assert fetch().read_bytes() == b"frame,x,y\n9,9,9\n"

    # A cached copy whose sha256 is pinned cannot be stale, so local=False reuses it.
    digest = hashlib.sha256(b"frame,x,y\n9,9,9\n").hexdigest()
    assert fetch(local=False, sha256=digest).read_bytes() == b"frame,x,y\n9,9,9\n"
    assert len(requests) == 2


def test_repo_file_ignores_parent_directories_outside_a_git_checkout(tmp_path, file_server):
    base_url, _, requests = file_server
    # An unrelated file with the same relative path sits in an ancestor folder.
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "walk.trc").write_bytes(b"unrelated")
    notebooks = tmp_path / "downloads" / "project" / "notebooks"
    notebooks.mkdir(parents=True)

    fetch = partial(repo_file, "data/walk.trc", base_url=base_url, start_dir=notebooks)

    assert fetch(cache_dir=tmp_path / "cache").read_bytes() == b"frame,x,y\n1,2,3\n"
    assert requests == ["/data/walk.trc"]

    # Inside a checkout the search stops at the checkout root, not at the ancestor above it.
    (tmp_path / "downloads" / "project" / ".git").mkdir()
    assert fetch(cache_dir=tmp_path / "fresh_cache").read_bytes() == b"frame,x,y\n1,2,3\n"
    assert len(requests) == 2


def test_repo_file_does_not_treat_home_dotfiles_repo_as_a_checkout(tmp_path, file_server, monkeypatch):
    base_url, remote_root, requests = file_server
    home = tmp_path / "home"
    (home / ".git").mkdir(parents=True)
    (home / "info.csv").write_bytes(b"unrelated")
    notebooks = home / "downloads" / "dataset"
    notebooks.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    (remote_root / "info.csv").write_bytes(b"remote info")

    resolved = repo_file("info.csv", base_url=base_url, start_dir=notebooks, cache_dir=tmp_path / "cache")
    assert resolved.read_bytes() == b"remote info"
    assert requests == ["/info.csv"]
    # Files directly in the start directory are always found.
    assert repo_file("info.csv", base_url=base_url, start_dir=home) == (home / "info.csv").resolve()


posix_only = pytest.mark.skipif(not hasattr(os, "getuid"), reason="per-user temp cache naming is POSIX-only")


@pytest.fixture
def private_tmp(tmp_path, monkeypatch):
    """Point tempfile at a fresh directory standing in for the shared system /tmp."""
    shared_tmp = tmp_path / "shared_tmp"
    shared_tmp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(shared_tmp))
    monkeypatch.setattr(repo_module, "_fallback_cache_root", None, raising=False)
    return shared_tmp


@posix_only
def test_default_cache_is_private_to_the_current_user(private_tmp, tmp_path, file_server):
    base_url, _, _ = file_server
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()

    resolved = repo_file("data/walk.trc", base_url=base_url, start_dir=empty_dir)
    cache_root = private_tmp / f"readdata-cache-{os.getuid()}"
    assert resolved.is_relative_to(cache_root)
    info = cache_root.lstat()
    assert info.st_uid == os.getuid()
    assert stat.S_IMODE(info.st_mode) == 0o700


@posix_only
@pytest.mark.parametrize("squat", ["world-writable", "symlink"])
def test_default_cache_ignores_a_planted_shared_directory(private_tmp, tmp_path, file_server, squat):
    base_url, _, requests = file_server
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    cache_root = private_tmp / f"readdata-cache-{os.getuid()}"
    key = hashlib.sha256(base_url.rstrip("/").encode()).hexdigest()[:16]
    if squat == "world-writable":
        cache_root.mkdir()
        cache_root.chmod(0o777)
        planted_root = cache_root
    else:
        planted_root = tmp_path / "elsewhere"
        planted_root.mkdir()
        cache_root.symlink_to(planted_root, target_is_directory=True)
    planted = planted_root / key / "data" / "walk.trc"
    planted.parent.mkdir(parents=True)
    planted.write_bytes(b"ATTACKER CONTENT")

    with pytest.warns(RuntimeWarning, match="not a private directory"):
        resolved = repo_file("data/walk.trc", base_url=base_url, start_dir=empty_dir)
    assert resolved.read_bytes() == b"frame,x,y\n1,2,3\n"
    assert not resolved.is_relative_to(cache_root)
    assert not resolved.is_relative_to(planted_root)
    assert requests == ["/data/walk.trc"]
    assert planted.read_bytes() == b"ATTACKER CONTENT"


def test_repo_file_sha256_validation_and_stale_cache_refresh(tmp_path, file_server):
    base_url, _, requests = file_server
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    cache = tmp_path / "cache"

    payload = b"frame,x,y\n1,2,3\n"
    digest = hashlib.sha256(payload).hexdigest()

    # First fetch with prefixed uppercase digest succeeds.
    cached = repo_file(
        "data/walk.trc",
        base_url=base_url,
        start_dir=empty_dir,
        cache_dir=cache,
        sha256=f"SHA256:{digest.upper()}",
    )
    assert cached.read_bytes() == payload
    assert len(requests) == 1

    # Corrupt cache -> re-fetches and repairs automatically.
    cached.write_bytes(b"corrupted")
    repaired = repo_file(
        "data/walk.trc",
        base_url=base_url,
        start_dir=empty_dir,
        cache_dir=cache,
        sha256=digest,
    )
    assert repaired.read_bytes() == payload
    assert len(requests) == 2

    # Wrong expected digest raises ValueError without overwriting good data.
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        repo_file(
            "data/walk.trc",
            base_url=base_url,
            start_dir=empty_dir,
            cache_dir=cache,
            sha256="0" * 64,
        )


def test_repo_file_local_sha256_mismatch_raises(tmp_path, file_server):
    base_url, _, _ = file_server
    local_asset = tmp_path / "data" / "walk.trc"
    local_asset.parent.mkdir(parents=True)
    local_asset.write_bytes(b"wrong bytes")

    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        repo_file("data/walk.trc", base_url=base_url, start_dir=tmp_path, sha256="f" * 64)


def test_repo_file_missing_remote_raises_oserror(tmp_path, file_server):
    base_url, _, _ = file_server
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    with pytest.raises(OSError, match="HTTP 404"):
        repo_file("data/missing.csv", base_url=base_url, start_dir=empty_dir, cache_dir=tmp_path / "cache")


@pytest.mark.parametrize(
    "bad_path",
    [
        "../secret",
        "/etc/passwd",
        r"data\walk.trc",
        "https://example.org/a",
        "",
        ".",
        "data/a\x00b.csv",
        "data/a\nb.csv",
        "C:foo.csv",
        None,
    ],
)
def test_repo_file_rejects_unsafe_paths(bad_path):
    with pytest.raises(ValueError, match="repository-relative"):
        repo_file(bad_path, base_url="https://example.org/repo/")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_url",
    ["ftp://example.org/repo/", "https://example.org/repo/?a=1", "https://example.org/repo/#frag", ""],
)
def test_repo_rejects_invalid_base_url(bad_url):
    with pytest.raises(ValueError, match="HTTP\\(S\\) base directory URL"):
        Repo(bad_url)


@pytest.mark.parametrize("bad_sha", ["abc", "g" * 64, 12345])
def test_repo_file_rejects_malformed_sha256(tmp_path, bad_sha):
    with pytest.raises(ValueError, match="64-character hexadecimal SHA-256"):
        repo_file("data/walk.trc", base_url="https://example.org/repo/", start_dir=tmp_path, sha256=bad_sha)


def test_repo_file_accepts_file_as_start_dir(tmp_path, file_server):
    base_url, _, requests = file_server
    notebook = tmp_path / "analysis.py"
    notebook.write_text("# script\n")
    asset = tmp_path / "data" / "walk.trc"
    asset.parent.mkdir()
    asset.write_bytes(b"sibling copy")

    resolved = repo_file("data/walk.trc", base_url=base_url, start_dir=notebook)
    assert resolved == asset.resolve()
    assert requests == []


def test_default_start_dir_does_not_import_marimo_when_not_loaded(monkeypatch):
    monkeypatch.delitem(sys.modules, "marimo", raising=False)
    real_import = __import__

    def guard_import(name, *args, **kwargs):
        if name == "marimo":
            raise AssertionError("marimo should not be imported outside a marimo session")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("builtins.__import__", guard_import)
    assert repo_module._default_start_dir() is not None


def test_repo_file_follows_more_than_two_redirects_with_default_retries(tmp_path):
    payload = b"redirected payload"

    class RedirectHandler(SimpleHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/data/walk.trc":
                self._redirect("/hop1")
            elif self.path == "/hop1":
                self._redirect("/hop2")
            elif self.path == "/hop2":
                self._redirect("/hop3")
            elif self.path == "/hop3":
                self.send_response(200)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            else:
                self.send_error(404)

        def _redirect(self, target: str):
            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        empty = tmp_path / "empty"
        empty.mkdir()
        fetched = repo_file(
            "data/walk.trc",
            base_url=f"http://{host}:{port}/",
            start_dir=empty,
            cache_dir=tmp_path / "cache",
        )
        assert fetched.read_bytes() == payload
    finally:
        server.shutdown()
        server.server_close()


def test_repo_file_cleans_up_temp_file_on_write_error(tmp_path, file_server, monkeypatch):
    base_url, _, _ = file_server
    empty = tmp_path / "empty"
    empty.mkdir()
    cache = tmp_path / "cache"

    real_ntf = tempfile.NamedTemporaryFile

    class FailingTempFile:
        def __init__(self, *args, **kwargs):
            self._inner = real_ntf(*args, **kwargs)
            self.name = self._inner.name

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self._inner.close()

        def write(self, _data):
            raise OSError("simulated disk full")

    monkeypatch.setattr(tempfile, "NamedTemporaryFile", FailingTempFile)
    with pytest.raises(OSError, match="simulated disk full"):
        repo_file("data/walk.trc", base_url=base_url, start_dir=empty, cache_dir=cache)
    leftovers = [p for p in cache.rglob("*") if p.is_file()]
    assert leftovers == []


def test_repo_github_helper_and_file(tmp_path, file_server):
    bmc = Repo.github("BMClab/BMC", ref="master")
    assert bmc.base_url == "https://raw.githubusercontent.com/BMClab/BMC/master/"
    assert (
        bmc.url("data/walk 1.trc") == "https://raw.githubusercontent.com/BMClab/BMC/master/data/walk%201.trc"
    )

    base_url, _, _ = file_server
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    repo = Repo(base_url, start_dir=empty_dir, cache_dir=tmp_path / "cache")
    assert repo.file("data/walk.trc").read_bytes() == b"frame,x,y\n1,2,3\n"

    for bad_repo in ("just-one-part", "owner//name", "owner/.", "../name", "a/b/c"):
        with pytest.raises(ValueError, match="owner/name"):
            Repo.github(bad_repo)
    for bad_ref in ("  ", ".", "a/../b", "a/./b", "a//b", r"a\b"):
        with pytest.raises(ValueError, match="git ref"):
            Repo.github("BMClab/BMC", ref=bad_ref)
