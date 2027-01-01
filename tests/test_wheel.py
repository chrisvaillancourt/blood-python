"""The wheel itself: its tag, its metadata, and what a type checker makes of it."""

import re
import subprocess
import sys
import sysconfig
import tarfile
import zipfile

import pytest

import blood_python
from blood_python.build import BuildError, allow_shims, environment, find_blood

ALIAS = ".\U0001fa78"
"""Blood's other name for `.blood`."""
GIL = not sysconfig.get_config_var("Py_GIL_DISABLED")

USER = """
from typing import assert_type
import blood_fixture as fx

assert_type(fx.repeat("a", sep="b"), str)
assert_type(fx.first_word("a"), str | None)
assert_type(fx.runs(1)[0].kind, fx.Kind)
assert_type(fx.div_rem(1, 2), tuple[int, int])
assert_type(fx.Counter(1).add("a"), int)
assert_type(fx.list(1), list[int])
assert_type(fx.Odd(cls=1).str(), str)
kind, start, note = fx.runs(1)[0]
assert_type(start, int)
fx.Tally((1, 2))
fx.sum_f64([1.0, 2.0])
fx.reverse_bytes(bytearray(b"x"))
fx.kind_name("same")
"""
MISTAKES = """
import blood_fixture as fx

fx.repeat(1)
fx.kind_name("nope")
fx.Counter().add()
fx.Tally(1, 2)
fx.tally()._asdict()
fx.Token()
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
    command = [
        sys.executable,
        "-m",
        "ty",
        "check",
        "--python-version",
        "3.12",
        "--extra-search-path",
        str(site),
        "user.py",
    ]
    return subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, check=False)


def test_types(site, tmp_path):
    good = check_types(USER, site, tmp_path)
    assert good.returncode == 0, good.stdout
    bad = check_types(MISTAKES, site, tmp_path)
    wrong = {int(n) for n in re.findall(r"error\[.*\n\s*--> user\.py:(\d+)", bad.stdout)}
    assert wrong == {4, 5, 6, 7, 8, 9}, bad.stdout


def test_every_export_exists(fx):
    assert all(hasattr(fx, name) for name in fx.__all__)
    assert "Kind" in fx.__all__


def test_the_binary_runs_on_the_macos_in_its_name(site):
    if sys.platform != "darwin":
        pytest.skip("macOS only")
    library = next((site / "blood_fixture").glob("_native*"))
    said = subprocess.run(["otool", "-l", library], capture_output=True, text=True, check=True)
    assert re.findall(r"minos (\S+)", said.stdout) == ["15.0"]


@pytest.fixture
def project(tmp_path):
    """A project with everything a wheel or an sdist has to carry, and things it must not."""
    root = tmp_path / "project"
    root.mkdir()
    (root / "package.blood").write_text('Package { name: "ship" }')
    (root / "lib.blood").write_text("namespace ship\n\npub fn main() -> u64 { 0 }\n")
    (root / "pyproject.toml").write_text(
        """[project]
name = "ship"
version = "1.0"
readme = ".readme.md"
license = "MIT"
license-files = ["LICENSE"]

[project.scripts]
ship = "ship:main"

[build-system]
requires = ["blood-python"]
build-backend = "blood_python"
"""
    )
    (root / ".readme.md").write_text("# Ship")
    (root / "LICENSE").write_text("Ours.")
    (root / "notes.txt").write_text("private")
    (root / "PKG-INFO").write_text("stale")
    (root / "venv").mkdir()
    (root / "venv/secrets.env").write_text("private")
    return root


def test_odd_license_names(project, tmp_path, make_wheel):
    settings = project / "pyproject.toml"
    settings.write_text(settings.read_text().replace('["LICENSE"]', '["LICENSE*"]'))
    (project / 'LICENSE,"MIT"').write_text("Theirs.")
    wheel = make_wheel(project, tmp_path)
    command = ["uv", "pip", "install", "-q", "--no-deps", "--target", str(tmp_path / "t"), wheel]
    subprocess.run(command, check=True)
    assert (tmp_path / 't/ship-1.0.dist-info/licenses/LICENSE,"MIT"').read_text() == "Theirs."


@pytest.mark.parametrize(
    "name", ["blood", "blood/LICENSE", "blood/LICENSE/detail.txt", "Blood/LICENSE", "blood/mine"]
)
def test_a_license_in_bloods_own_folder_is_refused(project, tmp_path, make_wheel, name):
    settings = project / "pyproject.toml"
    settings.write_text(settings.read_text().replace('["LICENSE"]', f'["{name}"]'))
    (project / name).parent.mkdir(parents=True, exist_ok=True)
    (project / name).write_text("Ours.")
    with pytest.raises(SystemExit, match=f"rename {name}"):
        make_wheel(project, tmp_path)


@pytest.mark.parametrize(
    "setting",
    [
        ('license = "MIT"', 'license = { file = "../LICENSE" }'),
        ('license = "MIT"', 'license = { file = "venv/../LICENSE" }'),
        ('readme = ".readme.md"', 'readme = "../readme.md"'),
        ('readme = ".readme.md"', 'readme = "{}/readme.md"'),
    ],
)
def test_files_that_an_sdist_cannot_hold_are_refused(
    project, tmp_path, monkeypatch, make_wheel, setting
):
    (tmp_path / "LICENSE").write_text("Shared.")
    (tmp_path / "readme.md").write_text("Shared.")
    settings = project / "pyproject.toml"
    old, new = setting
    text = settings.read_text().replace(old, new.replace("{}", str(tmp_path)))
    if "file" in new:
        text = text.replace('license-files = ["LICENSE"]\n', "")
    settings.write_text(text)
    with pytest.raises(SystemExit, match="an sdist can't hold"):
        make_wheel(project, tmp_path)
    monkeypatch.chdir(project)
    with pytest.raises(SystemExit, match="an sdist can't hold"):
        blood_python.build_sdist(str(tmp_path))


def test_a_blood_without_its_licenses_is_refused(project, tmp_path, make_wheel, monkeypatch):
    bare = tmp_path / "bare/blood"
    bare.parent.mkdir()
    bare.write_text(f'#!/bin/sh\nexec "{find_blood()}" "$@"\n')
    bare.chmod(0o755)
    monkeypatch.setenv("BLOOD", str(bare))
    with pytest.raises(SystemExit, match="THIRD-PARTY-NOTICES"):
        make_wheel(project, tmp_path)


def pack(project, out, monkeypatch) -> set[str]:
    """The Blood files that an sdist holds. It's unpacked in `out`."""
    monkeypatch.chdir(project)
    with tarfile.open(out / blood_python.build_sdist(str(out))) as archive:
        archive.extractall(out, filter="data")
        names = {n.removeprefix("ship-1.0/") for n in archive.getnames()}
    return {n for n in names if n.endswith((".blood", ALIAS))}


def test_the_package_is_what_blood_says_it_is(project, tmp_path, monkeypatch, make_wheel):
    function = "namespace ship\n\n{} fn {}() -> u64 {{ {} }}\n"
    (project / "package.blood").write_text('Package { name: "ship", src: "src" }')
    (project / "stray.blood").write_text("private")
    (project / "lib.blood").unlink()
    for name, text in {
        "lib.blood": function.format("pub", "main", "helper()"),
        "helper.blood": function.format("priv", "helper", "0"),
        f"alias{ALIAS}": function.format("pub", "alias", "1"),
        "sub/package.blood/inside.blood": function.format("pub", "inside", "2"),
        "sub/beside.blood": function.format("pub", "beside", "3"),
        "lib_tests.blood": function.format("pub", "tested", "4"),
        "tests/more.blood": function.format("pub", "tests_use", "5"),
        ".hidden/more.blood": "private",
        "nested/package.blood": 'Package { name: "nested" }',
        "nested/private.blood": "private",
        "workspace/workspace.blood": "Workspace { members: [] }",
        "workspace/notes.blood": "private",
    }.items():
        (project / "src" / name).parent.mkdir(parents=True, exist_ok=True)
        (project / "src" / name).write_text(text)
    own = ["lib.blood", "helper.blood", f"alias{ALIAS}"]
    own += ["sub/package.blood/inside.blood", "sub/beside.blood"]
    assert pack(project, tmp_path, monkeypatch) == {"package.blood", *(f"src/{n}" for n in own)}
    with zipfile.ZipFile(make_wheel(tmp_path / "ship-1.0", tmp_path)) as archive:
        stub = archive.read("ship/__init__.pyi").decode()
    assert set(re.findall(r"^def (\w+)", stub, re.M)) == {"main", "alias", "inside", "beside"}


def link_a_file(project):
    (project / "link.blood").symlink_to(project / "notes.txt")


def link_the_source(project):
    (project.parent / "sibling").mkdir()
    (project / "lib.blood").rename(project.parent / "sibling/lib.blood")
    (project / "src").symlink_to("../sibling")
    (project / "package.blood").write_text('Package { name: "ship", src: "src" }')


def link_the_manifest(project):
    (project / "package.blood").rename(project.parent / "package.blood")
    (project / "package.blood").symlink_to("../package.blood")


def enter_another_package(project):
    (project / "src").mkdir()
    (project / "lib.blood").rename(project / "src/lib.blood")
    (project / "src/package.blood").write_text('Package { name: "other" }')
    (project / "package.blood").write_text('Package { name: "ship", src: "src" }')


def choose_batches(project):
    batches = 'batches: [Batch { name: "b", include: ["lib.blood"] }]'
    (project / "package.blood").write_text(f'Package {{ name: "ship", {batches} }}')


def return_a_map(project):
    (project / "map.blood").write_text(
        "namespace ship\n\npub fn bad() -> Map<str, u64> { Map.new() }\n"
    )


@pytest.mark.parametrize(
    ("change", "why"),
    [
        (link_a_file, "link.blood: is a symbolic link"),
        (link_the_source, "src: is a symbolic link"),
        (link_the_manifest, "package.blood is a symbolic link"),
        (enter_another_package, "enters nested package"),
        (choose_batches, "can't choose its files with `batches`"),
        (return_a_map, "ship.bad.* has no Python form"),
    ],
)
def test_an_sdist_is_refused_for_the_same_reasons_as_a_wheel(
    project, tmp_path, monkeypatch, make_wheel, change, why
):
    change(project)
    before = (project / "package.blood").read_bytes()
    with pytest.raises(SystemExit, match=why):
        make_wheel(project, tmp_path)
    monkeypatch.chdir(project)
    with pytest.raises(SystemExit, match=why):
        blood_python.build_sdist(str(tmp_path))
    assert (project / "package.blood").read_bytes() == before


@pytest.mark.parametrize(("setting", "used"), [(None, "generic"), (" ", "generic"), ("x", "x")])
def test_linux_wheels_run_on_old_processors(monkeypatch, setting, used):
    monkeypatch.setattr(sys, "platform", "linux")
    if setting is None:
        monkeypatch.delenv("BLOOD_CPU", raising=False)
    else:
        monkeypatch.setenv("BLOOD_CPU", setting)
    assert environment()["BLOOD_CPU"] == used


def test_mac_wheels_ignore_the_builders_own_target(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("MACOSX_DEPLOYMENT_TARGET", "26.0")
    assert environment()["MACOSX_DEPLOYMENT_TARGET"] == "15.0"


def test_the_generated_stub_has_no_type_errors(site):
    command = [
        sys.executable,
        "-m",
        "ty",
        "check",
        "--python-version",
        "3.12",
        "blood_fixture/__init__.pyi",
    ]
    done = subprocess.run(command, cwd=site, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout


def test_the_wheel_keeps_what_the_metadata_promises(project, tmp_path, make_wheel):
    with zipfile.ZipFile(make_wheel(project, tmp_path)) as archive:
        info = "ship-1.0.dist-info"
        assert "ship = ship:main" in archive.read(f"{info}/entry_points.txt").decode()
        assert archive.read(f"{info}/licenses/LICENSE") == b"Ours."
        assert b"Anomaly" in archive.read(f"{info}/licenses/blood/LICENSE")
        listed = re.findall(
            r"^License-File: (.+)$", archive.read(f"{info}/METADATA").decode(), re.M
        )
        assert listed == ["LICENSE"]


def test_the_sdist_holds_only_what_a_build_needs_and_builds(
    project, tmp_path, monkeypatch, make_wheel
):
    monkeypatch.chdir(project)
    name = blood_python.build_sdist(str(tmp_path))
    with tarfile.open(tmp_path / name) as archive:
        members = archive.getmembers()
        archive.extractall(tmp_path / "out", filter="data")
    assert sorted(m.name.removeprefix("ship-1.0/") for m in members) == [
        ".readme.md",
        "LICENSE",
        "PKG-INFO",
        "lib.blood",
        "package.blood",
        "pyproject.toml",
    ]
    assert {(m.uid, m.gid, m.uname, m.gname, m.mtime) for m in members} == {(0, 0, "", "", 0)}
    assert make_wheel(tmp_path / "out/ship-1.0", tmp_path).exists()


@pytest.mark.parametrize("table", ['{ file = "LICENSE" }', '{ text = "Ours." }'])
def test_the_older_license_forms(project, tmp_path, make_wheel, monkeypatch, table):
    settings = project / "pyproject.toml"
    text = settings.read_text().replace('license = "MIT"', f"license = {table}")
    settings.write_text(text.replace('license-files = ["LICENSE"]\n', ""))
    monkeypatch.chdir(project)
    with tarfile.open(tmp_path / blood_python.build_sdist(str(tmp_path))) as archive:
        archive.extractall(tmp_path / "out", filter="data")
    with zipfile.ZipFile(make_wheel(tmp_path / "out/ship-1.0", tmp_path)) as archive:
        info = "ship-1.0.dist-info"
        assert "Ours." in archive.read(f"{info}/METADATA").decode()
        assert f"{info}/licenses/blood/LICENSE" in archive.namelist()


def test_dynamic_metadata_is_refused(project, tmp_path, make_wheel):
    settings = project / "pyproject.toml"
    settings.write_text(settings.read_text().replace('version = "1.0"', 'dynamic = ["version"]'))
    with pytest.raises(SystemExit, match="version"):
        make_wheel(project, tmp_path)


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
