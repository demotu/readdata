# [readdata](https://pypi.org/project/readdata/)

[![PyPI version](https://badge.fury.io/py/readdata.svg)](https://badge.fury.io/py/readdata)
[![DOI](https://zenodo.org/badge/1483328523.svg)](https://zenodo.org/badge/latestdoi/1483328523)

Read repository files and structured data releases transparently—locally, over HTTP(S), from GitHub, Zenodo, or Figshare, or in the browser (Pyodide / marimo WebAssembly).

`readdata` provides two small, complementary APIs with isolated dependencies:

1. **`Repo` / `repo_file`** *(core — `urllib3` only)*: resolve individual files (`.csv`, `.trc`, `.c3d`, `.txt`, `.xlsx`, images, archives) locally first, falling back to an atomic cached HTTP(S) download from GitHub, Figshare, or any HTTP URL with optional SHA-256 verification.
2. **`Release`** *(optional `[release]` extra — `duckdb` + `fsspec`)*: open manifest-backed data releases (`metadata.json`) or remote archive files from a local directory, an HTTP mirror, Zenodo, or Figshare with lazy DuckDB SQL views over Parquet and seekable byte-range streams (including Pyodide/WebAssembly for CORS-enabled hosts).

## Installation

For repository, GitHub, and Figshare file access (lightweight, pure Python):

```bash
pip install readdata
```

For manifest-backed Parquet/DuckDB releases and remote byte-range streaming:

```bash
pip install "readdata[release]"
```

For Polars lazy scans (`Release.lazyframe()`):

```bash
pip install "readdata[polars]"        # local releases
pip install "readdata[http,polars]"   # remote HTTP(S) releases
```

For remote binary streaming without DuckDB:

```bash
pip install "readdata[http]"
```

## 1. Repository, GitHub, and Figshare files (`Repo` & `repo_file`)

Designed for notebooks and scripts that should read a local checkout when present and automatically fetch a temporary cached copy when opened standalone (e.g., in `molab`, `marimo.app`, Google Colab, or GitHub Pages WebAssembly):

```python
from readdata import Repo, repo_file

# GitHub repository (e.g., BMClab/BMC tutorial notebooks)
bmc = Repo.github("BMClab/BMC", ref="master")
walk = bmc.file("data/walk.trc")

# Public Figshare article resolved by real filename (e.g., RBDS v4)
rbds = Repo.figshare(4543435, version=4)
files = rbds.list_files()
static = rbds.file("RBDS001static.txt")

# Optional SHA-256 verification
sample = bmc.file("data/walk.trc", sha256="...")

# Or resolve a single file directly from any HTTP(S) base URL
path = repo_file(
    "data/walk.trc",
    base_url="https://raw.githubusercontent.com/BMClab/BMC/master/",
)
```

Local lookup checks `start_dir` (defaulting to `marimo.notebook_dir()` when running inside marimo, otherwise the current working directory) and, inside a git checkout, each parent directory up to the checkout root. Outside a checkout, only `start_dir` itself is checked, so an unrelated file with the same name in a parent folder is never used.

Downloads are cached in a private per-user folder under the system temp directory (or in `cache_dir=`), and a cached copy is reused on later calls. Pass `local=False` to skip local copies and fetch the current remote file; the cached copy is then reused only if it matches `sha256=`.

Figshare articles can contain several different files with the same name. `Repo.figshare` and `Release.figshare` raise `LookupError` for such a name instead of guessing; pin `version=` to a version in which the name is unique.

## 2. Structured releases & byte-range streaming (`Release`)

Designed for versioned datasets whose root directory contains a `metadata.json` file mapping resource names to relative paths (and optional `bytes` and `zenodo_filename` fields), as well as direct byte-range streaming into large remote archives on Zenodo, Figshare, or HTTP mirrors:

```json
{
  "resources": {
    "trials": {"path": "trials.parquet", "bytes": 41200, "sha256": "...", "group": "core"},
    "features": {"path": "features/pressure.parquet", "zenodo_filename": "features_pressure.parquet"},
    "signals": {
      "paths": [
        {"path": "signals/part1.parquet", "bytes": 1200000, "sha256": "..."},
        {"path": "signals/part2.parquet", "bytes": 1350000, "sha256": "..."}
      ],
      "union_by_name": true,
      "groups": ["signals", "core"]
    },
    "scans": {"path": "scans.zip", "bytes": 182400120}
  }
}
```

Open a local directory, HTTP(S) mirror, Zenodo record, Figshare article, or resolve automatically (environment variable → local directory → remote fallback):

```python
from zipfile import ZipFile
from readdata import Release

# Local first (env var or local directory with metadata.json), else Zenodo
ppds = Release.auto("data", env="PPDS_DATA", fallback=Release.zenodo(24544934))

# Inspect available Parquet tables without touching remote files
names = ppds.table_names(group="core")

# Query Parquet resources lazily with DuckDB (selective by name or group, or incremental via register)
with ppds.connect(["trials", "contacts"]) as con:
    rows = con.sql("SELECT * FROM trials LIMIT 5").fetchall()

# Or scan directly with Polars (requires `pip install "readdata[polars]"`)
lf = ppds.lazyframe("signals")

# Verify local downloads against manifest bytes and SHA-256 digests
ppds.verify()

# Stream a single file out of a large remote ZIP without downloading the archive
with ppds.open_resource("scans") as stream, ZipFile(stream) as archive:
    mesh = archive.read("scans/s001l_foot.stl")

# Or stream one trial straight out of a 585 MB Figshare ZIP (WBDS v2)
wbds = Release.figshare(5722711, version=2)
with wbds.open_file("WBDSascii.zip") as stream, ZipFile(stream) as archive:
    trial = archive.read("WBDS01walkO01Cgrf.txt")
```

In Pyodide/WebAssembly, `Release` automatically uses synchronous Web Worker `XMLHttpRequest` byte-range reads registered as an `fsspec` filesystem for DuckDB—no `httpfs` extension required. *(Note: GitHub and Zenodo serve browser-compatible CORS headers; Figshare's Cloudflare R2 download redirects currently omit CORS headers, so Figshare access works in local Python, Google Colab, and `molab` server sessions rather than direct browser WebAssembly.)*

## Example marimo notebooks

Executable [marimo](https://marimo.io) notebooks in [`docs/`](docs/) demonstrate each workflow against real public biomechanics datasets:

| Notebook | What it demonstrates | Cloud / browser |
|---|---|---|
| [`docs/github_repo_files.py`](docs/github_repo_files.py) | `Repo.github`, `repo_file`, `functools.partial`, `sha256` verification with [BMClab/BMC](https://github.com/BMClab/BMC) | [Open in molab](https://molab.marimo.io/github/demotu/readdata/blob/main/docs/github_repo_files.py) · [Open in marimo.app](https://marimo.app/github.com/demotu/readdata/blob/main/docs/github_repo_files.py) |
| [`docs/zenodo_releases.py`](docs/zenodo_releases.py) | `Release.auto`, `Release.zenodo`, DuckDB SQL views over remote Parquet, and byte-range streaming from `scans.zip` with [PPDS](https://doi.org/10.5281/zenodo.24544934) | [Open in molab](https://molab.marimo.io/github/demotu/readdata/blob/main/docs/zenodo_releases.py) · [Open in marimo.app](https://marimo.app/github.com/demotu/readdata/blob/main/docs/zenodo_releases.py) |
| [`docs/figshare_datasets.py`](docs/figshare_datasets.py) | `Repo.figshare`, `list_files()`, and `Release.figshare` byte-range streaming from a 585 MB ZIP with [RBDS](https://doi.org/10.6084/m9.figshare.4543435.v4) & [WBDS](https://doi.org/10.6084/m9.figshare.5722711.v2) | [Open in molab](https://molab.marimo.io/github/demotu/readdata/blob/main/docs/figshare_datasets.py) |
| [`docs/multi_file_releases.py`](docs/multi_file_releases.py) | Multi-file `paths` resources (`union_by_name`), `group` filtering, incremental `register()`, Polars `lazyframe()`, and local `verify()` | [Open in molab](https://molab.marimo.io/github/demotu/readdata/blob/main/docs/multi_file_releases.py) · [Open in marimo.app](https://marimo.app/github/demotu/readdata/blob/main/docs/multi_file_releases.py) |

See [`docs/design_choices.md`](docs/design_choices.md) for the rationale behind `Release`'s manifest schema, selective registration, multi-file `union_by_name`, dependency isolation, and testing layout.

Run any example locally with `uv`:

```bash
uv run --extra release --group docs marimo edit docs/github_repo_files.py
```

## How to cite

If you use `readdata` in your research, please cite:

- Duarte, M. (2026). *readdata: Read files and structured data releases locally, over HTTP, from GitHub, Zenodo, or Figshare, or in the browser*. Zenodo. [https://doi.org/10.5281/zenodo.24826839](https://doi.org/10.5281/zenodo.24826839) *(resolves to the latest release)*.

## License

MIT License. See [LICENSE](LICENSE).
