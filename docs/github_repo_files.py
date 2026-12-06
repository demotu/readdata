# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "marimo>=0.23.9",
#     "matplotlib>=3.9",
#     "numpy>=2.0",
#     "readdata>=0.3.2",
# ]
# ///

import marimo

__generated_with = "0.25.2"
app = marimo.App(width="medium")


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    # Repository and GitHub files with `readdata`

    `Repo` and `repo_file` give a notebook or script a local `Path` to any file in a repository
    (such as `.txt`, `.csv`, `.trc`, `.c3d`, or images). When running inside a local checkout,
    local files take precedence; when opened standalone (locally, in `molab`, Google Colab,
    `marimo.app`, or GitHub Pages WebAssembly), `readdata` fetches and caches a temporary copy
    automatically over HTTP(S).

    Core installation needs only `urllib3` (no DuckDB or `fsspec`):

    ```bash
    pip install readdata
    ```
    """)
    return


@app.cell
def _():
    import hashlib
    from functools import partial

    import marimo as mo
    import matplotlib.pyplot as plt
    import numpy as np

    from readdata import Repo, repo_file

    return Repo, hashlib, mo, np, partial, plt, repo_file


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 1. Using `Repo.github(...)`

    Configure a GitHub repository once at the top of a notebook and resolve files by their
    repository-relative path. Below we load a vertical-jump ground reaction force recording
    from [BMClab/BMC](https://github.com/BMClab/BMC):
    """)
    return


@app.cell
def _(Repo, np):
    bmc = Repo.github("BMClab/BMC", ref="master")
    grf_path = bmc.file("data/GRFZjump.txt")
    grf = np.loadtxt(grf_path)
    grf_path, grf.shape
    return bmc, grf, grf_path


@app.cell
def _(grf, np, plt):
    freq_hz = 1000.0
    time_s = np.arange(len(grf)) / freq_hz

    fig, ax = plt.subplots(figsize=(8, 3.2))
    ax.plot(time_s, grf, lw=1.5)
    ax.set_xlabel("Time (s)")
    ax.set_ylabel("Vertical GRF (N)")
    ax.set_title("Vertical jump recording loaded via Repo.github('BMClab/BMC')")
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    fig
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 2. Integrity checks (`sha256=`) and forcing remote downloads (`local=False`)

    Pass `sha256=` to verify either a local or downloaded file. If a cached copy is corrupted
    or stale, `readdata` automatically re-downloads it and verifies the new bytes before
    returning. Pass `local=False` to bypass any local checkout and fetch the current remote
    file (a cached copy is reused only when it matches `sha256=`).
    """)
    return


@app.cell
def _(bmc, grf_path, hashlib):
    digest = hashlib.sha256(grf_path.read_bytes()).hexdigest()
    verified_path = bmc.file("data/GRFZjump.txt", sha256=digest)
    f"Verified SHA-256 ({digest[:12]}...) -> {verified_path.name}"
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 3. Standalone `repo_file` and `functools.partial`

    For notebooks that mostly read from one repository while occasionally pulling a file from
    another URL, bind a default `base_url` with `functools.partial`. Callers can still override
    `base_url=` on individual calls:
    """)
    return


@app.cell
def _(partial, repo_file):
    bmc_file = partial(
        repo_file,
        base_url="https://raw.githubusercontent.com/BMClab/BMC/master/",
    )

    # Uses the default BMClab/BMC base_url:
    walk_trc = bmc_file("data/walk.trc")
    # Overrides base_url for a different repository:
    bds_info = bmc_file(
        "BDS/BDSinfo.txt",
        base_url="https://raw.githubusercontent.com/demotu/datasets/master/",
    )
    (walk_trc.name, walk_trc.stat().st_size), (bds_info.name, bds_info.stat().st_size)
    return


if __name__ == "__main__":
    app.run()
