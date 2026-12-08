"""Inspect the built distribution and exercise its public command surface."""

import importlib.metadata
from pathlib import Path
import subprocess
import sys

import pytest


def test_wheel_contents(unpacked_wheel):
    dist, = importlib.metadata.distributions(path=[str(unpacked_wheel)])
    names = [str(file).lower().replace("\\", "/") for file in dist.files]
    for removed in ("miaproc/eddy/", "hesseflux", "reddyproc", "rpy2", "renv"):
        assert all(removed not in name for name in names)
        assert removed not in dist.read_text("METADATA").lower()
    assert "miaproc/biomass/api.py" in names


@pytest.mark.parametrize("command", ["run", "eddy"])
def test_removed_commands(command, tmp_path):
    result = subprocess.run([sys.executable, "-m", "miaproc.cli", command],
                            cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert result.returncode == 2
    assert "invalid choice" in result.stderr


def test_isolated_wheel_help(unpacked_wheel, tmp_path):
    probe = """
from importlib.metadata import distributions
from importlib.util import find_spec
from pathlib import Path
import sys

installed = Path(sys.argv.pop(1))
sys.path.insert(0, str(installed))
assert find_spec("miaproc.eddy") is None
sys.modules.update(dict.fromkeys(("rpy2", "hesseflux")))
dist, = distributions(path=[str(installed)])
entry, = dist.entry_points.select(group="console_scripts", name="miaproc")
main = entry.load()
assert Path(sys.modules[entry.module].__file__).resolve().is_relative_to(installed)
raise SystemExit(main())
"""
    result = subprocess.run([sys.executable, "-I", "-c", probe, str(unpacked_wheel),
                             "biomass", "--help"], cwd=tmp_path, check=True,
                            capture_output=True, text=True, timeout=30)
    assert "enrich-table" in result.stdout
    assert all(term not in result.stdout.lower() for term in ("eddy", "flux", "reddyproc"))


def test_python_build_context():
    root = Path(__file__).resolve().parents[1]
    recipe = (root / "Dockerfile").read_text()
    assert 'ENTRYPOINT ["miaproc"]' in recipe
    assert (root / "pyproject.toml").is_file()
    assert not (root / "renv.lock").exists()
    assert not list((root / "examples").glob("*"))
