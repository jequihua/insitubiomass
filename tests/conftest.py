"""Build the distribution under test outside the source tree."""
from pathlib import Path
import shutil
import subprocess
import sys
import zipfile

import pytest


PACKAGE = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def build_source(tmp_path_factory):
    source = tmp_path_factory.mktemp("package") / "source"
    shutil.copytree(PACKAGE, source, ignore=shutil.ignore_patterns(
        "__pycache__", "*.egg-info", ".pytest_cache", "build", "dist", ".venv", ".git"))
    return source


@pytest.fixture(scope="session")
def unpacked_wheel(tmp_path_factory, build_source):
    tmp_path = tmp_path_factory.mktemp("wheel")
    subprocess.run([
        sys.executable, "-m", "pip", "--isolated", "wheel", "--no-index",
        "--no-deps", "--no-build-isolation", "--no-cache-dir", "--wheel-dir", str(tmp_path),
        str(build_source),
    ], cwd=tmp_path, check=True, timeout=120)
    wheel, = tmp_path.glob("*.whl")
    unpacked = tmp_path / "installed"
    with zipfile.ZipFile(wheel) as archive:
        archive.extractall(unpacked)

    return unpacked
