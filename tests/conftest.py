"""Builds the fixture package once per run and imports it from the finished wheel.

An installed `blood_fixture` is used as it is, to try one wheel on several Pythons.
"""

import importlib.util
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import blood_python
from blood_python.build import build

FIXTURE = Path(__file__).parent / "fixture"


def build_wheel(project: Path, out: Path) -> Path:
    before = Path.cwd()
    os.chdir(project)
    try:
        return out / blood_python.build_wheel(str(out))
    finally:
        os.chdir(before)


@pytest.fixture(scope="session")
def make_wheel():
    return build_wheel


@pytest.fixture(scope="session")
def wheel(tmp_path_factory) -> Path:
    return build_wheel(FIXTURE, tmp_path_factory.mktemp("wheel"))


@pytest.fixture(scope="session")
def site(request, tmp_path_factory) -> Path:
    installed = importlib.util.find_spec("blood_fixture")
    if installed and installed.origin:
        return Path(installed.origin).parents[1]
    target = tmp_path_factory.mktemp("site")
    with zipfile.ZipFile(request.getfixturevalue("wheel")) as archive:
        archive.extractall(target)
    return target


@pytest.fixture(scope="session")
def fx(site):
    sys.path.insert(0, str(site))
    import blood_fixture

    return blood_fixture


@pytest.fixture
def run_package(tmp_path):
    """Builds a package called `t` from Blood files, and returns the words that `code` prints."""

    def run(code: str, files: dict[str, str]) -> list[str]:
        project, site = tmp_path / "project", tmp_path / "site"
        for name, text in {"package.blood": 'Package { name: "t" }', **files}.items():
            (project / name).parent.mkdir(parents=True, exist_ok=True)
            (project / name).write_text(text)
        for name, data in build(project).files.items():
            (site / name).parent.mkdir(parents=True, exist_ok=True)
            (site / name).write_bytes(data)
        start = "import sys; sys.path.insert(0, sys.argv[1]); import t"
        command = [sys.executable, "-I", "-c", f"{start}\n{code}", str(site)]
        return subprocess.run(command, capture_output=True, text=True, check=True).stdout.split()

    return run
