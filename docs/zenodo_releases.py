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
    # Structured Zenodo releases with `readdata`

    `Release` opens a dataset whose root contains a `metadata.json` manifest listing named
    Parquet tables and binary archives. It queries Parquet tables lazily with DuckDB and opens
    seekable byte-range streams into large remote files (such as `.zip` archives) without
    downloading the whole release—locally, over HTTP(S), from Zenodo, or in Pyodide/WebAssembly.

    Install with the `[release]` extra:

    ```bash
    pip install "readdata[release]"
    ```
    """)
    return


@app.cell
def _():
    from zipfile import ZipFile

    import marimo as mo
    import matplotlib.pyplot as plt

    from readdata import Release

    return Release, ZipFile, mo, plt


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 1. Open a published Zenodo release (or fall back from local disk)

    Here we open [PPDS v1.1.1](https://doi.org/10.5281/zenodo.24544934) (479 MB on Zenodo)
    using `Release.auto(...)`, which checks an environment variable (`PPDS_DATA`), then a local
    `data/` directory, and automatically falls back to Zenodo record `24544934`:
    """)
    return


@app.cell
def _(Release):
    rel = Release.auto(
        "data",
        env="PPDS_DATA",
        fallback=Release.zenodo(24544934),
    )
    resources = {
        name: f"{spec.get('bytes', 0) / 1e6:.2f} MB ({spec['path']})"
        for name, spec in rel.metadata["resources"].items()
    }
    resources
    return (rel,)


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 2. Query remote Parquet tables with DuckDB SQL

    `rel.connect([...])` registers the requested Parquet resources as SQL views. DuckDB fetches
    only the needed columns and byte ranges over HTTP:
    """)
    return


@app.cell
def _(rel):
    with rel.connect(["trials", "contacts"]) as con:
        summary = con.sql("""
            SELECT
                t.condition,
                count(*) AS n_contacts,
                round(median(c.contact_time) * 1000, 1) AS median_contact_ms,
                round(median(c.peak_grf_z), 1) AS median_peak_force_n
            FROM contacts AS c
            JOIN trials AS t USING (trial_id)
            GROUP BY t.condition
            ORDER BY median_contact_ms DESC
        """).df()
    summary
    return (summary,)


@app.cell
def _(plt, summary):
    labels = {
        "ws": "Slow walking",
        "wc": "Comfortable walking",
        "wf": "Fast walking",
        "rc": "Comfortable running",
    }
    fig, ax = plt.subplots(figsize=(7.5, 3.2))
    ax.bar(
        [labels.get(c, c) for c in summary["condition"]],
        summary["median_contact_ms"],
        color="#2a7f62",
    )
    ax.set_ylabel("Median contact duration (ms)")
    ax.set_title("PPDS gait contact durations queried directly from Zenodo")
    ax.grid(True, axis="y", alpha=0.3)
    fig.tight_layout()
    fig
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 3. Stream one file from a remote `.zip` archive without downloading the archive

    `scans.zip` is ~182 MB on Zenodo. `rel.open_resource("scans")` uses the byte size recorded
    in `metadata.json` to open a seekable HTTP byte-range stream, so Python's `ZipFile` reads
    only the ZIP central directory and the single requested STL mesh:
    """)
    return


@app.cell
def _(ZipFile, rel):
    with rel.open_resource("scans") as stream, ZipFile(stream) as archive:
        mesh_names = archive.namelist()
        first_mesh = archive.read(mesh_names[0])
    f"Archive contains {len(mesh_names)} STL meshes; read {mesh_names[0]} ({len(first_mesh):,} bytes)"
    return


if __name__ == "__main__":
    app.run()
