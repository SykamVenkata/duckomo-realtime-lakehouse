"""
Build fabric/notebooks/nb_duckomo_medallion.ipynb from the Spark code in streaming/.

The notebook carries its own copy of the transforms, because a Fabric notebook cannot import
modules from this repo. The copy is generated, never edited by hand:

    python scripts/build_fabric_notebook.py          # rewrite the notebook
    python scripts/build_fabric_notebook.py --check  # exit 1 if the notebook is out of date

tests/test_fabric_notebook.py runs the check, so CI fails when streaming/ changes and the
notebook is not rebuilt.
"""

import argparse
import ast
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
NOTEBOOK = os.path.join(ROOT, "fabric", "notebooks", "nb_duckomo_medallion.ipynb")

# Modules in dependency order. Imports between them are dropped: in the notebook every cell
# shares one namespace.
SOURCES = ["normalize.py", "servo_health_daily.py", "telemetry_stream.py", "fabric_batch.py"]
LOCAL_MODULES = {os.path.splitext(name)[0] for name in SOURCES}
# Entry points of the local jobs; the notebook has its own run cell.
SKIP_FUNCTIONS = {"main", "spark_session", "write"}

INTRO = """# Duckomo™ medallion: Bronze to Silver to Gold

Turns the envelopes that Eventstream lands in the Bronze lakehouse into the Silver and Gold
Delta tables, with the same rules as the local Spark pipeline.

| Layer | Table | Grain |
|---|---|---|
| Silver | `robot_state` | one row per frame, quality flagged, deduplicated |
| Silver | `servo_readings` | one row per joint per frame |
| Gold | `device_health_1m` | device and minute |
| Gold | `alerts` | device, alert type and minute |
| Gold | `walk_sessions` | one row per walk |
| Gold | `servo_health_daily` | device, joint and day, with drift against the week before |

Each run recomputes the last `LOOKBACK_DAYS` days and overwrites only those day partitions,
so it is safe to rerun and to schedule. Set up and scheduling: `docs/FABRIC.md`.

**Generated file.** The code cells below come from `streaming/` via
`scripts/build_fabric_notebook.py`. Change the code there and rebuild; edits made here are
lost on the next build."""

PARAMETERS = """# Parameters (a pipeline or schedule can override these)
BRONZE_LAKEHOUSE = "lh_duckomo_bronze"
BRONZE_TABLE = "robot_telemetry_raw"  # empty: use the first Bronze table with device_id and captured_at
SILVER_LAKEHOUSE = "lh_duckomo_silver"
GOLD_LAKEHOUSE = "lh_duckomo_gold"
LOOKBACK_DAYS = 3  # raise it once to backfill, for example 30"""

RUN = """spark.conf.set("spark.sql.session.timeZone", "UTC")
bronze_table = BRONZE_TABLE or find_bronze_table(spark, BRONZE_LAKEHOUSE)
written = run(
    spark,
    bronze_table=f"{BRONZE_LAKEHOUSE}.{bronze_table}",
    silver_db=SILVER_LAKEHOUSE,
    gold_db=GOLD_LAKEHOUSE,
    lookback_days=int(LOOKBACK_DAYS),
)
for table, rows in written.items():
    print(f"{table}: {rows} rows for the last {LOOKBACK_DAYS} days")"""


def module_body(path):
    """Source of a module without its docstring, local imports and job entry points.

    Comment lines directly above a kept statement stay with it.
    """
    with open(path, encoding="utf-8") as f:
        source = f.read()
    lines = source.splitlines()
    tree = ast.parse(source)
    kept = []
    prev_end = 0
    for i, node in enumerate(tree.body):
        start = node.decorator_list[0].lineno if getattr(node, "decorator_list", None) else node.lineno
        chunk = lines[prev_end : node.end_lineno]
        prev_end = node.end_lineno
        if i == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # module docstring
        if isinstance(node, ast.ImportFrom) and node.module in LOCAL_MODULES:
            continue
        if isinstance(node, ast.FunctionDef | ast.ClassDef) and node.name in SKIP_FUNCTIONS:
            continue
        if isinstance(node, ast.If) and "__main__" in ast.unparse(node.test):
            continue
        # keep the comment block right above the statement, drop blank lines before it
        lead = lines[start - 1 : node.end_lineno]
        above = chunk[: len(chunk) - len(lead)]
        comments = []
        for line in reversed(above):
            if line.strip().startswith("#"):
                comments.insert(0, line)
            else:
                break
        is_block = isinstance(node, ast.FunctionDef | ast.ClassDef)
        gap = any(not line.strip() for line in above[: len(above) - len(comments)])
        kept.append((is_block, gap, "\n".join(comments + lead)))
    out = ""
    for i, (is_block, gap, text) in enumerate(kept):
        if i:
            # two blank lines around functions; between imports and constants, keep the source's spacing
            out += "\n\n\n" if is_block or kept[i - 1][0] else ("\n\n" if gap else "\n")
        out += text
    return out


def lines_of(text):
    out = text.split("\n")
    return [line + "\n" for line in out[:-1]] + [out[-1]]


def code_cell(text, tags=None):
    cell = {"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": [], "source": lines_of(text)}
    if tags:
        cell["metadata"]["tags"] = tags
    return cell


def build():
    cells = [
        {"cell_type": "markdown", "metadata": {}, "source": lines_of(INTRO)},
        code_cell(PARAMETERS, tags=["parameters"]),
    ]
    for name in SOURCES:
        header = f"# Generated from streaming/{name} by scripts/build_fabric_notebook.py. Do not edit here.\n\n"
        cells.append(code_cell(header + module_body(os.path.join(ROOT, "streaming", name))))
    cells.append(code_cell(RUN))
    notebook = {
        "cells": cells,
        "metadata": {
            "kernel_info": {"name": "synapse_pyspark"},
            "kernelspec": {"display_name": "Synapse PySpark", "language": "Python", "name": "synapse_pyspark"},
            "language_info": {"name": "python"},
        },
        "nbformat": 4,
        "nbformat_minor": 5,
    }
    return json.dumps(notebook, indent=1, ensure_ascii=False) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 if the notebook is out of date")
    args = parser.parse_args()
    content = build()
    if args.check:
        try:
            with open(NOTEBOOK, encoding="utf-8") as f:
                current = f.read()
        except FileNotFoundError:
            current = ""
        if current != content:
            print(f"{os.path.relpath(NOTEBOOK, ROOT)} is out of date: python scripts/build_fabric_notebook.py")
            sys.exit(1)
        print("notebook is up to date")
        return
    os.makedirs(os.path.dirname(NOTEBOOK), exist_ok=True)
    with open(NOTEBOOK, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)
    print(f"wrote {os.path.relpath(NOTEBOOK, ROOT)}")


if __name__ == "__main__":
    main()
