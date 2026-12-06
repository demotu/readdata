"""Core tests for Release that require neither duckdb nor fsspec."""

from __future__ import annotations

import hashlib
import json

import pytest

from readdata import Release


def test_local_release_core_operations_without_optional_deps(tmp_path):
    payload = b"raw-bytes"
    (tmp_path / "data.bin").write_bytes(payload)
    (tmp_path / "table.parquet").write_bytes(b"PAR1")
    manifest = {
        "resources": {
            "tbl": {"path": "table.parquet", "bytes": 4, "group": "core"},
            "blob": {
                "path": "data.bin",
                "bytes": len(payload),
                "sha256": hashlib.sha256(payload).hexdigest(),
                "group": "assets",
            },
        }
    }
    (tmp_path / "metadata.json").write_text(json.dumps(manifest), encoding="utf-8")

    rel = Release.local(tmp_path)
    assert rel.table_names() == ["tbl"]
    assert rel.table_names(group="core") == ["tbl"]
    assert rel.table_names(group="assets") == []
    with rel.open_resource("blob") as stream:
        assert stream.read() == payload
    verified = rel.verify("blob", require_hash=True)
    assert verified == {"blob": [tmp_path / "data.bin"]}


def test_local_release_missing_metadata_gives_helpful_error(tmp_path):
    rel = Release.local(tmp_path)
    with pytest.raises(FileNotFoundError, match="Release metadata missing at"):
        _ = rel.metadata


@pytest.mark.parametrize(
    "bad_url",
    [
        "ftp://example.org/data",
        "https://example.org/data?token=1",
        "https://example.org/data#section",
        "/local/path",
        "",
    ],
)
def test_release_http_rejects_invalid_base_urls(bad_url):
    with pytest.raises(ValueError, match="HTTP\\(S\\) base directory URL"):
        Release.http(bad_url)


def test_release_zenodo_validation():
    assert Release.zenodo(" 1234 ").location("a/b.parquet") == (
        "https://zenodo.org/api/records/1234/files/a_b.parquet/content"
    )
    for bad in ("abc", "", 0, "0", -5):
        with pytest.raises(ValueError, match="record ID"):
            Release.zenodo(bad)


def test_zenodo_filename_null_falls_back_to_flat_name(tmp_path):
    manifest = {
        "resources": {
            "null_flat": {"path": "sub/table.parquet", "zenodo_filename": None},
            "bad_flat": {"path": "sub/table.parquet", "zenodo_filename": 123},
        }
    }
    (tmp_path / "metadata.json").write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "sub_table.parquet").write_bytes(b"PAR1")

    local_rel = Release.local(tmp_path)
    assert local_rel.resource_path("null_flat") == "sub_table.parquet"
    with pytest.raises(ValueError, match="zenodo_filename"):
        local_rel.resource_path("bad_flat")

    zenodo_rel = Release.zenodo(12345)
    zenodo_rel.__dict__["metadata"] = manifest
    assert zenodo_rel.resource_location("null_flat") == (
        "https://zenodo.org/api/records/12345/files/sub_table.parquet/content"
    )


def test_table_names_group_ignores_unrelated_malformed_resources(tmp_path):
    manifest = {
        "resources": {
            "good": {"path": "good.parquet", "group": "core"},
            "broken_other": {"group": "other"},
        }
    }
    (tmp_path / "metadata.json").write_text(json.dumps(manifest), encoding="utf-8")
    rel = Release.local(tmp_path)
    assert rel.table_names(group="core") == ["good"]


def test_verify_validates_flags_bytes_and_sha256_types(tmp_path):
    (tmp_path / "empty.bin").write_bytes(b"")
    manifest = {
        "resources": {
            "bool_bytes": {"path": "empty.bin", "bytes": False},
            "neg_bytes": {"path": "empty.bin", "bytes": -1},
            "str_bytes": {"path": "empty.bin", "bytes": "0"},
            "bad_hash_type": {"path": "empty.bin", "sha256": 12345},
            "bad_hash_val": {"path": "empty.bin", "sha256": "not-a-sha256"},
        }
    }
    (tmp_path / "metadata.json").write_text(json.dumps(manifest), encoding="utf-8")
    rel = Release.local(tmp_path)

    with pytest.raises(ValueError, match="require_hash=True when check_hash=False"):
        rel.verify("bool_bytes", check_hash=False, require_hash=True)
    for name in ("bool_bytes", "neg_bytes", "str_bytes"):
        with pytest.raises(ValueError, match="Invalid byte size"):
            rel.verify(name, check_hash=False)
    for name in ("bad_hash_type", "bad_hash_val"):
        with pytest.raises(ValueError, match="64-character hexadecimal SHA-256"):
            rel.verify(name)


@pytest.mark.parametrize("bad_path", [None, 123, ".", "data/file\x00.csv", "data/file\n.csv", "C:foo.csv"])
def test_release_location_rejects_non_string_and_control_paths(tmp_path, bad_path):
    with pytest.raises(ValueError, match="release-relative"):
        Release.local(tmp_path).location(bad_path)  # type: ignore[arg-type]
