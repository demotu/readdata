# [readdata](https://pypi.org/project/readdata/)

[![PyPI version](https://badge.fury.io/py/readdata.svg)](https://badge.fury.io/py/readdata)
[![DOI](https://zenodo.org/badge/1483328523.svg)](https://zenodo.org/badge/latestdoi/1483328523)

Read repository files and structured data releases transparently—locally, over HTTP(S), from GitHub or Zenodo, or in the browser (Pyodide / marimo WebAssembly).

`readdata` provides two small, complementary APIs with isolated dependencies:

1. **`Repo` / `repo_file`** *(core — `urllib3` only)*: resolve individual repository files (`.csv`, `.trc`, `.c3d`, `.txt`, images, archives) locally first, falling back to an atomic cached HTTP(S) download with optional SHA-256 verification.
2. **`Release`** *(optional `[release]` extra — `duckdb` + `fsspec`)*: open manifest-backed data releases (`metadata.json`) from a local directory, an HTTP mirror, or a numbered Zenodo record with lazy DuckDB SQL views over Parquet and seekable binary streams (including byte-range reads in Pyodide).

## Installation

For repository/notebook file access (lightweight, pure Python):

```bash
pip install readdata
```

For manifest-backed Parquet/DuckDB releases and remote streaming:

```bash
pip install "readdata[release]"
```

For remote binary streaming without DuckDB:

```bash
pip install "readdata[http]"
```

## 1. Repository files (`Repo` & `repo_file`)

Designed for notebooks and scripts that should read a local checkout when present and automatically fetch a temporary cached copy when opened standalone (e.g., in `molab`, `marimo.app`, Google Colab, or GitHub Pages WebAssembly):

```python
from readdata import Repo, repo_file

# Configure a GitHub repository once (e.g., in a BMC tutorial notebook)
bmc = Repo.github("BMClab/BMC", ref="master")
walk = bmc.file("data/walk.trc")

# Optional SHA-256 verification
sample = bmc.file("data/walk.trc", sha256="...")

# Or resolve a single file directly from any HTTP(S) base URL
path = repo_file(
    "data/walk.trc",
    base_url="https://raw.githubusercontent.com/BMClab/BMC/master/",
)
```

Local lookup walks upward from `start_dir` (defaulting to `marimo.notebook_dir()` when running inside marimo, otherwise the current working directory). Pass `local=False` to force fetching from the remote URL.

## 2. Structured data releases (`Release`)

Designed for versioned datasets whose root directory contains a `metadata.json` file mapping resource names to relative paths (and optional `bytes` and `zenodo_filename` fields):

```json
{
  "resources": {
    "trials": {"path": "trials.parquet", "bytes": 41200},
    "features": {"path": "features/pressure.parquet", "zenodo_filename": "features_pressure.parquet"},
    "scans": {"path": "scans.zip", "bytes": 182400120}
  }
}
```

Open a local directory, HTTP(S) mirror, Zenodo record, or resolve automatically (environment variable → local directory → remote fallback):

```python
from zipfile import ZipFile
from readdata import Release

# Local first (env var or local directory with metadata.json), else Zenodo
rel = Release.auto("data", env="PPDS_DATA", fallback=Release.zenodo(24544934))

# Query Parquet resources lazily with DuckDB
with rel.connect(["trials", "features"]) as con:
    rows = con.sql("SELECT * FROM trials LIMIT 5").fetchall()

# Stream a binary archive using byte ranges without downloading the whole file
with rel.open_resource("scans") as stream, ZipFile(stream) as archive:
    mesh = archive.read("scans/s001l_foot.stl")
```

In Pyodide/WebAssembly, `Release` automatically uses synchronous Web Worker `XMLHttpRequest` byte-range reads registered as an `fsspec` filesystem for DuckDB—no `httpfs` extension required.

## How to cite

If you use `readdata` in your research, please cite:

- Duarte, M. (2026). *readdata: Read files and structured data releases locally, over HTTP, from GitHub/Zenodo, or in the browser*. Zenodo. [https://doi.org/10.5281/zenodo.24826839](https://doi.org/10.5281/zenodo.24826839) *(resolves to the latest release; v0.1.1 is [10.5281/zenodo.24826840](https://doi.org/10.5281/zenodo.24826840))*.

## License

MIT License. See [LICENSE](LICENSE).
