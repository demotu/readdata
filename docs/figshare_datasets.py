# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "marimo>=0.23.9",
#     "matplotlib>=3.9",
#     "pandas>=2.2",
#     "readdata[release]>=0.2.0",
# ]
# ///

import marimo

__generated_with = "0.25.2"
app = marimo.App(width="medium")


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    # Figshare datasets with `readdata`

    Figshare serves files under opaque numeric IDs (`https://ndownloader.figshare.com/files/<id>`).
    `Repo.figshare(article, version=...)` and `Release.figshare(article, version=...)` query the
    public Figshare v2 API once so you can list, download, cache, and byte-range stream files by
    their real filenames.

    > **Browser / WebAssembly note:** Figshare's download redirects currently point to Cloudflare
    > R2 without `Access-Control-Allow-Origin` headers, so direct browser/Pyodide fetches are
    > blocked by CORS. Figshare examples work in **local Python**, **Google Colab**, and **molab**
    > server sessions.
    """)
    return


@app.cell
def _():
    import io
    from zipfile import ZipFile

    import marimo as mo
    import matplotlib.pyplot as plt
    import pandas as pd

    from readdata import Release, Repo

    return Release, Repo, ZipFile, io, mo, pd, plt


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 1. Download and cache individual files by filename (`Repo.figshare`)

    Using the [RBDS running biomechanics dataset](https://doi.org/10.6084/m9.figshare.4543435.v4)
    (article `4543435`, version `4`, 342 files), `Repo.figshare(...)` lists available files and
    preserves the real filename when caching locally (using core `readdata` only):
    """)
    return


@app.cell
def _(Repo, pd):
    rbds = Repo.figshare(4543435, version=4)
    rbds_files = rbds.list_files()
    static_path = rbds.file("RBDS001static.txt")
    static_df = pd.read_csv(static_path, sep="\t")
    (
        f"{len(rbds_files)} files in RBDS v4",
        static_path.name,
        static_df.shape,
    )
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 2. Stream one trial out of a 585 MB Figshare ZIP (`Release.figshare`)

    The [WBDS walking biomechanics dataset](https://doi.org/10.6084/m9.figshare.5722711.v2)
    (article `5722711`, version `2`) stores 4,896 ASCII trials inside a 585 MB `WBDSascii.zip`.
    Because `Release.figshare(...)` knows each file's byte size from the Figshare API and
    Figshare's storage supports HTTP `Range` requests, you can read a single trial in seconds
    without downloading the 585 MB archive:
    """)
    return


@app.cell
def _(Release, ZipFile, io, pd):
    wbds = Release.figshare(5722711, version=2)
    wbds_files = wbds.list_files()

    with wbds.open_file("WBDSascii.zip") as stream, ZipFile(stream) as archive:
        trial_names = archive.namelist()
        raw = archive.read("WBDS01walkO01Cgrf.txt")

    grf = pd.read_csv(io.BytesIO(raw), sep="\t")
    f"WBDS files: {wbds_files} | Streamed 1 of {len(trial_names)} trials ({len(raw):,} bytes)"
    return (grf,)


@app.cell
def _(grf, plt):
    fig, ax = plt.subplots(figsize=(8, 3.2))
    for col, label in (("Fz1", "Force plate 1"), ("Fz2", "Force plate 2"), ("Fz3", "Force plate 3")):
        if col in grf.columns:
            ax.plot(grf["Time"], grf[col], lw=1.5, label=label)
    ax.set_xlabel("Time (s)")
    ax.set_ylabel("Vertical GRF (N)")
    ax.set_title("WBDS01 overground walking trial streamed from 585 MB Figshare ZIP")
    ax.legend()
    ax.grid(True, alpha=0.3)
    fig.tight_layout()
    fig
    return


if __name__ == "__main__":
    app.run()
