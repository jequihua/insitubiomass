"""Verify the shipped file workflow and rejection of former warehouse invocations."""
from importlib.metadata import distributions
import subprocess
import sys

import pyarrow as pa
import pyarrow.parquet as pq
import pytest


def test_wheel_has_no_warehouse_surface(unpacked_wheel):
    dist, = distributions(path=[str(unpacked_wheel)])
    metadata = dist.read_text("METADATA").lower().split("\n\n", 1)[0]
    for dependency in ("bigquery", "db-dtypes", "google-cloud", "google-auth"):
        assert dependency not in metadata
    names = [str(file).replace("\\", "/").lower() for file in dist.files]
    assert not any("bigquery" in name or name.endswith(".sql") for name in names)


def wheel_cli(wheel, folder, args):
    launch = """
import sys
from importlib.metadata import distributions
from pathlib import Path
sys.modules.update(dict.fromkeys(("google", "google.cloud", "google.auth", "db_dtypes")))
installed = Path(sys.argv.pop(1))
sys.path.insert(0, str(installed))
dist, = distributions(path=[str(installed)])
entry, = dist.entry_points.select(group="console_scripts", name="miaproc")
main = entry.load()
assert Path(sys.modules[entry.module].__file__).resolve().is_relative_to(installed)
raise SystemExit(main())
"""
    return subprocess.run([sys.executable, "-I", "-c", launch, str(wheel), *args], cwd=folder,
                          capture_output=True, text=True, timeout=60)


@pytest.fixture
def file_args(tmp_path):
    pq.write_table(pa.table({"species": ["A"], "life_stage": ["Adult"], "dbh_cm": [10.]}), tmp_path / "trees.pq")
    pq.write_table(pa.table({"scientific_name_apg_raw": ["A"], "source_record_id": ["one"],
                             "equation_numpy_wd_fixed": ["2 * diam"]}), tmp_path / "eq.pq")
    return ["biomass", "enrich-table", "--input-table", "trees.pq", "--equations-path", "eq.pq",
            "--output-table", "out.pq", "--output-run-json", "run.json"]


def test_normal_wheel_commands_without_cloud_clients(unpacked_wheel, tmp_path, file_args):
    run = wheel_cli(unpacked_wheel, tmp_path, file_args)
    assert run.returncode == 0, run.stderr
    checked = wheel_cli(unpacked_wheel, tmp_path, ["biomass", "validate-run", "--run-json", "run.json"])
    assert checked.returncode == 0, checked.stdout
    assert pq.read_table(tmp_path / "out.pq")["biomass_estimate"].to_pylist() == [20.]


@pytest.mark.parametrize("old_command", [True, False], ids=["run-bigquery", "retired-flags"])
def test_old_invocation_stops_before_writing(unpacked_wheel, tmp_path, file_args, old_command):
    args = file_args.copy()
    if old_command:
        args[1] = "run-bigquery"
    args.extend(["--bq-input-table", "forest", "--bq-allow-final-merge"])
    result = wheel_cli(unpacked_wheel, tmp_path, args)
    assert result.returncode == 2
    assert sorted(p.name for p in tmp_path.iterdir()) == ["eq.pq", "trees.pq"]
