"""The wheel itself: its tag, its metadata, and what a type checker makes of it."""

import subprocess
import sys
import sysconfig
import tarfile
import zipfile
from pathlib import Path

import pytest

import blood_python
from blood_python.build import BuildError, allow_shims, stage

GIL = not sysconfig.get_config_var("Py_GIL_DISABLED")

USER = """
from typing import assert_type
import blood_fixture as fx

assert_type(fx.repeat("a", sep="b"), str)
assert_type(fx.first_word("a"), str | None)
assert_type(fx.runs(1)[0].kind, fx.Kind)
assert_type(fx.div_rem(1, 2), tuple[int, int])
assert_type(fx.Counter(1).add("a"), int)
fx.sum_f64([1.0, 2.0])
fx.reverse_bytes(bytearray(b"x"))
fx.kind_name("same")
"""
MISTAKES = """
import blood_fixture as fx

fx.repeat(1)
fx.kind_name("nope")
fx.Counter().add()
"""


def test_name_and_contents(wheel):
    if GIL:
        assert "-cp312-abi3-" in wheel.name
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        metadata = archive.read("blood_fixture-1.2.3.dist-info/METADATA").decode()
    assert "blood_fixture/__init__.pyi" in names
    assert "blood_fixture/py.typed" in names
    assert "Name: blood-fixture\nVersion: 1.2.3" in metadata


def test_uv_can_install_it(wheel, tmp_path):
    command = ["uv", "pip", "install", "-q", "--no-deps", "--target", str(tmp_path), str(wheel)]
    subprocess.run(command, check=True)
    assert (tmp_path / "blood_fixture" / "__init__.py").exists()


def check_types(source, site, tmp_path):
    (tmp_path / "user.py").write_text(source)
    command = [sys.executable, "-m", "ty", "check", "--extra-search-path", str(site), "user.py"]
    return subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=False)


def test_types(site, tmp_path):
    good = check_types(USER, site, tmp_path)
    assert good.returncode == 0, good.stdout
    bad = check_types(MISTAKES, site, tmp_path)
    assert bad.stdout.count("error[") == 3, bad.stdout


def test_every_export_exists(fx):
    assert all(hasattr(fx, name) for name in fx.__all__)
    assert "Kind" in fx.__all__


def test_sdist_holds_the_sources_and_builds(tmp_path, monkeypatch):
    monkeypatch.chdir(Path(__file__).parent / "fixture")
    name = blood_python.build_sdist(str(tmp_path))
    with tarfile.open(tmp_path / name) as archive:
        names = archive.getnames()
        assert not [n for n in names if "/." in n]
        archive.extractall(tmp_path, filter="data")
    assert "blood_fixture-1.2.3/lib.blood" in names
    assert "blood_fixture-1.2.3/PKG-INFO" in names


def test_staging_follows_deletions_and_keeps_the_cache(tmp_path):
    project, target = tmp_path / "p", tmp_path / "t"
    (project / "sub").mkdir(parents=True)
    (project / "a.blood").write_text("1")
    (project / "sub/b.blood").write_text("2")
    (project / ".hidden").mkdir()
    (project / ".hidden/c.blood").write_text("3")
    (target / ".blood").mkdir(parents=True)
    (target / ".blood/cache.blood").write_text("kept")
    stage(project, target)
    (project / "sub/b.blood").unlink()
    stage(project, target)
    left = sorted(str(p.relative_to(target)) for p in target.rglob("*") if p.is_file())
    assert left == [".blood/cache.blood", "a.blood"]


@pytest.mark.parametrize(
    "text",
    [
        'Package { name: "a" }',
        'Package {\n    name: "a"\n    deps: [Dep { name: "ffi" }]\n}\n',
        'Package {\n    name: "a",\n}\n',
    ],
)
def test_the_manifest_gets_permission_for_the_shims(tmp_path, text):
    manifest = tmp_path / "package.blood"
    manifest.write_text(text)
    assert allow_shims(manifest) == "a"
    assert manifest.read_text().count('ffi: Ffi { symbols: ["bpy_*"] }') == 1


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ('Package { name: "a", ffi: Ffi {} }', "own `ffi`"),
        ('Package { name: "a", deps: [Dep { name: "b", source: .Path { path: "b" } }] }', "Path"),
        ("Workspace { members: [] }", "Package"),
    ],
)
def test_manifests_that_cannot_work_are_refused(tmp_path, text, why):
    manifest = tmp_path / "package.blood"
    manifest.write_text(text)
    with pytest.raises(BuildError, match=why):
        allow_shims(manifest)
