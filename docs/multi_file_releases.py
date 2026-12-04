# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "marimo>=0.23.9",
#     "readdata[release,polars]>=0.3.0",
# ]
# ///

import marimo

__generated_with = "0.25.2"
app = marimo.App(width="medium")


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    # Multi-file Parquet releases, groups, Polars, and verification with `readdata`

    This self-contained notebook builds a small multi-dataset release in a temporary folder and
    demonstrates four `Release` features designed for multi-dataset collections:

    1. **Multi-file (`paths`) Parquet resources** with `union_by_name` across heterogeneous shards.
    2. **Group-scoped & incremental connections** (`table_names(group=...)`, `connect(group=...)`,
       and `connect(())` + `register()`) to avoid touching unrelated tables.
    3. **Polars lazy scans** (`Release.lazyframe()`), matching DuckDB's `union_by_name` semantics.
    4. **Local integrity verification** (`Release.verify(require_hash=True)`) against byte sizes
       and SHA-256 digests recorded in `metadata.json`.
    """)
    return


@app.cell
def _():
    import hashlib
    import json
    import tempfile
    from pathlib import Path

    import duckdb
    import marimo as mo
    import polars as pl

    from readdata import Release

    return Path, Release, duckdb, hashlib, json, mo, pl, tempfile


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 1. Build a sample two-dataset release with `metadata.json`

    Suppose a collection contains two datasets (`study_a` and `study_b`) whose signal files live in
    separate Parquet shards, and `study_b` records an extra channel (`fz`) not present in `study_a`.
    """)
    return


@app.cell
def _(Path, duckdb, hashlib, json, tempfile):
    tmp_dir = tempfile.TemporaryDirectory()
    root = Path(tmp_dir.name)
    (root / "study_a").mkdir()
    (root / "study_b").mkdir()

    def write_table(rel_path: str, sql: str) -> dict:
        target = root / rel_path
        duckdb.sql(sql).to_parquet(str(target))
        raw = target.read_bytes()
        return {
            "path": rel_path,
            "format": "parquet",
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        }

    a_trials = write_table(
        "study_a/trials.parquet",
        "SELECT 'A01' AS trial, 'young' AS cohort UNION ALL SELECT 'A02', 'older'",
    )
    a_signals = write_table(
        "study_a/signals.parquet",
        "SELECT 'A01' AS trial, 0.0 AS t, 1.2 AS cop_x UNION ALL SELECT 'A02', 0.0, 2.4",
    )
    b_trials = write_table(
        "study_b/trials.parquet",
        "SELECT 'B01' AS trial, 'older' AS cohort",
    )
    b_signals = write_table(
        "study_b/signals.parquet",
        "SELECT 'B01' AS trial, 0.0 AS t, 3.1 AS cop_x, 650.0 AS fz",
    )

    manifest = {
        "dataset": "example-collection",
        "resources": {
            "study_a_trials": {**a_trials, "group": "study_a"},
            "study_a_signals": {**a_signals, "groups": ["study_a", "signals"]},
            "study_b_trials": {**b_trials, "group": "study_b"},
            "study_b_signals": {**b_signals, "groups": ["study_b", "signals"]},
            "all_trials": {
                "paths": [a_trials, b_trials],
                "group": "harmonized",
            },
            "all_signals": {
                "paths": [a_signals, b_signals],
                "union_by_name": True,
                "groups": ["harmonized", "signals"],
            },
        },
    }
    (root / "metadata.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    manifest
    return root, tmp_dir


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 2. Open with `Release.local` and verify every file's size and SHA-256
    """)
    return


@app.cell
def _(Release, root):
    rel = Release.local(root)
    verified = rel.verify(require_hash=True)
    {name: [p.name for p in paths] for name, paths in verified.items()}
    return (rel,)


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 3. Discover tables by group and open selective DuckDB sessions

    `table_names(group=...)` inspects only `metadata.json`. `connect(group=...)` or `connect(())` +
    `register()` attaches only the views you need—avoiding eager remote footer reads for the rest
    of a large release.
    """)
    return


@app.cell
def _(rel):
    groups = {
        "all": rel.table_names(),
        "study_a": rel.table_names(group="study_a"),
        "harmonized": rel.table_names(group="harmonized"),
    }
    with rel.connect(group="harmonized") as _con:
        joined = _con.sql("""
            SELECT t.cohort, s.trial, s.cop_x, s.fz
            FROM all_trials AS t
            JOIN all_signals AS s USING (trial)
            ORDER BY s.trial
        """).fetchall()
    {"groups": groups, "duckdb_joined": joined}
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 4. Incremental registration on an existing DuckDB connection
    """)
    return


@app.cell
def _(rel):
    with rel.connect(()) as _con:
        before = _con.sql("SHOW TABLES").fetchall()
        rel.register(_con, "study_a_trials")
        after = _con.sql("SELECT * FROM study_a_trials ORDER BY trial").fetchall()
    {"tables_before_register": before, "study_a_trials": after}
    return


@app.cell(hide_code=True)
def _(mo):
    mo.md(r"""
    ## 5. Scan the same multi-file resources lazily with Polars

    `rel.lazyframe("all_signals")` respects `"union_by_name": true` via diagonal concatenation,
    preserving `fz` from `study_b` and filling `null` for `study_a`.
    """)
    return


@app.cell
def _(pl, rel):
    trials_lf = rel.lazyframe("all_trials")
    signals_lf = rel.lazyframe("all_signals")
    summary = (
        trials_lf.join(signals_lf, on="trial")
        .group_by("cohort")
        .agg(
            pl.len().alias("n_samples"),
            pl.col("cop_x").mean().alias("mean_cop_x"),
            pl.col("fz").count().alias("non_null_fz"),
        )
        .sort("cohort")
        .collect()
    )
    summary
    return


if __name__ == "__main__":
    app.run()
