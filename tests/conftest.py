"""Builds the fixture package once per run and imports it from the finished wheel.

An installed `blood_fixture` is used as it is, to try one wheel on several Pythons.
"""

import importlib.util
import os
import sys
import zipfile
from pathlib import Path

import pytest

import blood_python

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
