"""Tests verifying lazy optional dependency isolation."""

from __future__ import annotations

import builtins
import json
import subprocess
import sys

import pytest

from readdata import Release


def test_import_readdata_does_not_eagerly_import_optional_deps():
    code = (
        "import sys, readdata; "
        "loaded = {m for m in ('duckdb', 'fsspec', 'marimo', 'polars', 'urllib3') if m in sys.modules}; "
        "assert not loaded, f'Unexpectedly imported: {loaded}'"
    )
    subprocess.run([sys.executable, "-c", code], check=True)


def test_release_table_gives_helpful_error_without_duckdb(tmp_path, monkeypatch):
    (tmp_path / "metadata.json").write_text(
        json.dumps({"resources": {"t": {"path": "t.parquet"}}})
    )
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "duckdb":
            raise ImportError("No module named 'duckdb'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    rel = Release.local(tmp_path)
    with pytest.raises(ImportError, match=r"readdata\[release\]"):
        rel.table("t")
    with pytest.raises(ImportError, match=r"readdata\[release\]"):
        rel.connect()


def test_release_remote_open_gives_helpful_error_without_fsspec(monkeypatch):
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "fsspec":
            raise ImportError("No module named 'fsspec'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    rel = Release.http("https://example.org/data")
    with pytest.raises(ImportError, match=r"readdata\[release\]"):
        rel.open_file("metadata.json")


def test_release_lazyframe_gives_helpful_error_without_polars(tmp_path, monkeypatch):
    (tmp_path / "metadata.json").write_text(
        json.dumps({"resources": {"t": {"path": "t.parquet"}}})
    )
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "polars":
            raise ImportError("No module named 'polars'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    rel = Release.local(tmp_path)
    with pytest.raises(ImportError, match=r"readdata\[polars\]"):
        rel.lazyframe("t")
