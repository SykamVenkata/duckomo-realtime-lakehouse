"""The Fabric notebook is generated from streaming/ and must stay in step with it."""

import json
import os
import subprocess
import sys

ROOT = os.path.join(os.path.dirname(__file__), "..")
NOTEBOOK = os.path.join(ROOT, "fabric", "notebooks", "nb_duckomo_medallion.ipynb")
BUILD = os.path.join(ROOT, "scripts", "build_fabric_notebook.py")


def cells():
    with open(NOTEBOOK, encoding="utf-8") as f:
        return json.load(f)["cells"]


def test_notebook_is_rebuilt_from_streaming_code():
    result = subprocess.run([sys.executable, BUILD, "--check"], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_every_code_cell_is_valid_python():
    for cell in cells():
        if cell["cell_type"] == "code":
            compile("".join(cell["source"]), "<cell>", "exec")


def test_notebook_has_no_imports_of_repo_modules_and_no_job_entry_points():
    code = "".join("".join(c["source"]) for c in cells() if c["cell_type"] == "code")
    for module in ("normalize", "servo_health_daily", "telemetry_stream", "fabric_batch"):
        assert f"from {module} import" not in code
    for entry_point in ("def main(", "def spark_session(", "def write(", '__name__ == "__main__"'):
        assert entry_point not in code


def test_parameters_cell_is_tagged_for_pipelines():
    params = [c for c in cells() if "parameters" in c.get("metadata", {}).get("tags", [])]
    assert len(params) == 1
    source = "".join(params[0]["source"])
    for name in ("BRONZE_LAKEHOUSE", "BRONZE_TABLE", "SILVER_LAKEHOUSE", "GOLD_LAKEHOUSE", "LOOKBACK_DAYS"):
        assert f"{name} = " in source
