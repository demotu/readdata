# Design choices for `readdata.Release`

This note documents the architectural choices behind `readdata.Release`—especially the features added
for multi-dataset, multi-file Parquet collections (such as harmonized scientific datasets hosted on
Zenodo or Figshare) while keeping the library universal and lightweight.

## 1. Selective view registration (`names`, `group`, `register()`) and HTTP metadata caching

**Problem.** DuckDB eagerly binds `CREATE VIEW` statements: registering a remote Parquet view fires
2–3 HTTP requests (`HEAD` + footer `GET`) even if that view is never queried. On a multi-dataset
Zenodo release with 20–30 Parquet files, `connect()` with no arguments would trigger dozens of remote
requests before the first query runs.

**Choice.**
- `Release.table_names(group=...)` inspects `metadata.json` only—zero DuckDB import, zero Parquet
  fetches.
- Resources may declare `"group": "santos16"` or `"groups": ["santos16", "signals"]` in
  `metadata.json`.
- `Release.connect(names=..., group=...)` supports:
  - `connect()` — all Parquet tables (backward-compatible default for small single-dataset releases).
  - `connect(["trials", "signals"])` or `connect(group="santos16")` — only the requested subset.
  - `connect(())` followed by `release.register(con, ...)` — open an empty DuckDB session and attach
    views on demand.
- On remote non-browser connections, `connect()` enables `SET enable_http_metadata_cache = true`
  (best-effort) to eliminate repeated `HEAD` requests across queries in the same session.
- Passing an unknown `group` to `connect()`, `register()`, or `verify()` raises `LookupError` so
  typos fail fast instead of returning an empty connection, while `table_names(group=...)` returns
  `[]` for discovery.

## 2. Multi-file (sharded) Parquet resources and `union_by_name`

**Problem.** Collections built from multiple source datasets or signal modalities are best stored as
separate per-dataset or per-modality Parquet files (so users download only what they need and single
corrections do not rewrite the whole collection), yet users often want to query all shards as one
logical table.

**Choice.**
- A resource in `metadata.json` declares either `"path"` (single file) or `"paths"` (non-empty list
  of file paths or per-file entry dicts):

  ```json
  "signals": {
    "paths": [
      {"path": "harmonized/santos16.parquet", "bytes": 241000000, "sha256": "..."},
      {"path": "harmonized/santos17_grf.parquet", "bytes": 130000000, "sha256": "..."}
    ],
    "union_by_name": true,
    "groups": ["signals", "harmonized"]
  }
  ```

- Using a list of per-file dicts keeps each shard's `path`, optional `zenodo_filename`, `bytes`, and
  `sha256` together instead of splitting them across parallel arrays that can drift out of sync.
- Multi-file resources work identically in DuckDB (`Release.table()`, `Release.connect()`), Polars
  (`Release.lazyframe()`), and Pyodide/WebAssembly (`ReleaseFileSystem`).
- When `"union_by_name": true` is set (or `union_by_name=True` is passed):
  - **DuckDB** runs `read_parquet(paths, hive_partitioning=False, union_by_name=True)`.
  - **Polars** concatenates per-file scans with `pl.concat([...], how="diagonal_relaxed")`. Note
    that `pl.scan_parquet(paths, missing_columns="insert", extra_columns="ignore")` in Polars 2.x is
    *not* equivalent to `union_by_name`: it fixes the schema to the first file and silently drops
    columns that appear only in later shards. `diagonal_relaxed` preserves the full column union
    across Polars 0.20, 1.x, and 2.x.
- Single-file helpers (`resource_path()`, `resource_location()`, `open_resource()`) remain unchanged
  for single-file resources and raise a clear `ValueError` pointing to `resource_paths()` /
  `resource_locations()` / `open_file()` if called on a multi-file resource.

## 3. Isolated optional dependencies (`[release]`, `[polars]`, `[http]`)

**Choice.**
- `import readdata` imports only the Python standard library; `urllib3`, `fsspec`, `duckdb`, `polars`,
  and `marimo` are all imported lazily on first use.
- Polars is exposed via its own `[polars]` extra and `Release.lazyframe()` method rather than being
  bundled into `[release]`. Benchmarks on postural-sway Parquet tables show Polars is fastest for
  single-trial and cohort selections locally, while DuckDB remains the most portable path for SQL,
  Zenodo remote reads, and Pyodide/WebAssembly.
- `Release.lazyframe()` rejects remote URLs on `sys.platform == "emscripten"` with a clear
  `NotImplementedError` directing callers to `table()` or `connect()`.

## 4. Local integrity verification (`Release.verify()`)

**Choice.**
- `Release.verify(names=..., group=..., check_hash=True, require_hash=False)` validates local
  downloads against file existence, manifest `bytes`, and `sha256` (supporting optional `sha256:`
  prefixes and case-insensitive hex, shared with `Repo.file()` via `readdata/_hash.py` using a
  Python 3.10-compatible 1 MiB streaming loop).
- `verify()` is intentionally local-only (raises `ValueError` on remote releases) to prevent
  accidentally downloading multi-gigabyte remote archives just to hash them.
- `require_hash=False` by default preserves compatibility with manifests that record only `bytes`;
  strict pipelines can pass `require_hash=True` to require a verified SHA-256 on every resource.

## 5. Testing strategy

Tests are split so CI verifies both dependency isolation and full functionality across Python 3.10,
3.12, and 3.14:

| Test file | What it verifies |
|---|---|
| `tests/test_imports.py` | Zero eager imports of `duckdb`, `fsspec`, `marimo`, `polars`, `urllib3`; helpful `ImportError` messages when optional extras are absent |
| `tests/test_repo.py` | Local-first resolution bounded by the git checkout root, marimo `notebook_dir()` discovery, atomic caching in a private per-user temp folder (ignoring planted shared folders), `local=False` refetching, SHA-256 verification and stale-cache refresh, path-traversal rejection |
| `tests/test_figshare.py` | Figshare v2 API resolution, filename preservation, rejection of ambiguous duplicate filenames, download URL scheme validation, ZIP byte-range streaming, and Parquet queries against a local mock Figshare server |
| `tests/test_release_core.py` | Core (zero-`duckdb`, zero-`fsspec`) local `Release` metadata, `table_names()`, `open_file()`, `verify()`, `zenodo()`/`http()` validation, and manifest edge cases |
| `tests/test_release.py` | Manifest-backed DuckDB views, flat Zenodo deposit filenames, `Release.auto` precedence, multi-file `paths` + `union_by_name`, group filtering and incremental `register()` with HTTP request tracking (confirming untouched files receive 0 requests), Polars `lazyframe()`, Pyodide `ReleaseFileSystem` / `RangeFile` byte-range caching, and local `verify()` |

Run locally:

```bash
uv run pytest                                                                             # full suite
uv run pytest tests/test_imports.py tests/test_repo.py tests/test_figshare.py tests/test_release_core.py  # core-only
uv run ruff check . && uv run ruff format --check .                                       # lint & format
```
