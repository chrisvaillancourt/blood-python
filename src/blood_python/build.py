"""Turns a project into a compiled module: stages its Blood code, adds the shims, and links."""

import fcntl
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from . import glue, shim, stubs, surface
from .signature import parse_manifest

HERE = Path(__file__).parent
SHIM_FILES = re.compile(r"bpy_shim\d+\.blood")
LIMITED_API = "0x030C0000"
"""Python 3.12, so one build works on that version and every later one that has a GIL."""
MACOS = "15.0"
"""The oldest macOS that Blood supports. The binary and the wheel's name must agree on it."""
NOTICES = ("LICENSE", "THIRD-PARTY-NOTICES.md", "UNICODE-LICENSE.txt")
"""Blood's own licenses. Its runtime is part of every extension, so they go with the wheel."""


class BuildError(Exception):
    """Something the person building the package can act on."""


@dataclass
class Built:
    module: str
    files: dict[str, bytes]
    """What goes in the wheel, by path."""
    notices: dict[str, bytes]


def environment() -> dict[str, str]:
    """A wheel's name can't say which CPU it needs, so on Linux build for all of them."""
    linux = {"BLOOD_CPU": "generic"} if sys.platform == "linux" else {}
    return {**linux, **os.environ}


def run(command: list[str], cwd: Path, what: str) -> str:
    done = subprocess.run(
        command, cwd=cwd, env=environment(), capture_output=True, text=True, check=False
    )
    if done.returncode:
        raise BuildError(f"{what} failed:\n{(done.stdout + done.stderr).strip()}")
    return done.stdout


def find_blood() -> Path:
    named = os.environ.get("BLOOD")
    found = shutil.which(named or "blood")
    if not found:
        wanted = (
            f"BLOOD is set to {named}, which isn't a program" if named else "there's no `blood`"
        )
        raise BuildError(f"{wanted} on PATH. Install Blood: https://github.com/anomalyco/blood")
    return Path(found).absolute()


def sources(project: Path) -> Iterator[Path]:
    """What Blood loads: every `.blood` file outside hidden folders, and the lock file."""
    for folder, folders, files in os.walk(project):
        folders[:] = sorted(f for f in folders if not f.startswith("."))
        for name in sorted(files):
            if name.endswith(".blood") and not name.startswith("."):
                yield Path(folder, name)
    if (project / "package.lock").exists():
        yield project / "package.lock"


def stage(project: Path, target: Path) -> None:
    """Mirrors the project's sources, leaving Blood's own cache in `target` alone."""
    wanted = {source.relative_to(project): source for source in sources(project)}
    if clash := next((inside for inside in wanted if SHIM_FILES.fullmatch(inside.name)), None):
        raise BuildError(f"rename {clash}: blood-python writes a file with that name")
    for old in [p for p in target.rglob("*") if p.is_file()]:
        inside = old.relative_to(target)
        if inside.parts[0] != ".blood" and inside not in wanted:
            old.unlink()
    for inside, source in wanted.items():
        copy = target / inside
        if not copy.exists() or copy.read_bytes() != source.read_bytes():
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, copy)


def allow_shims(manifest: Path) -> str:
    """Lets the package export the shims. Returns its name."""
    text = manifest.read_text()
    try:
        fields, end = parse_manifest(text)
        name = fields["name"].strip('"')
    except (ValueError, KeyError):
        raise BuildError(f'{manifest.name} has no `Package {{ name: "..." }}`') from None
    if "ffi" in fields:
        raise BuildError(
            "package.blood can't have its own `ffi` yet. Move that code to a dependency"
        )
    if re.search(r"\bsource:\s*\.Path\b", fields.get("deps", "")):
        raise BuildError("package.blood can't use a `.Path` dependency yet. Use `.Git` or `.Blood`")
    manifest.write_text(f'{text[:end]},\n    ffi: Ffi {{ symbols: ["bpy_*"] }}{text[end:]}')
    return name


class Blood:
    def __init__(self, folder: Path) -> None:
        self.program = find_blood()
        self.folder = folder

    def __call__(self, *args: str, what: str) -> str:
        return run([str(self.program), *args], self.folder, what)

    def query(self, *args: str) -> dict:
        command = [str(self.program), "--json", *args]
        done = subprocess.run(
            command,
            cwd=self.folder,
            env=environment(),
            capture_output=True,
            text=True,
            check=False,
        )
        try:
            return json.loads(done.stdout)
        except json.JSONDecodeError:
            raise BuildError(f"blood {args[0]} failed:\n{done.stdout + done.stderr}") from None

    def show(self, names: list[str]) -> dict[str, dict]:
        """Signature, documentation and source of each name that exists."""
        if not names:
            return {}
        found: dict[str, dict] = {}
        for flags in (["--sig", "--docs"], []):
            answer = self.query("show", *flags, *names)
            for item in answer.get("items", [answer] if "name" in answer else []):
                entry = found.setdefault(item["name"], {})
                entry |= {k: v for k, v in item.items() if v is not None and k not in entry}
                if not flags:
                    entry["text"] = item["text"]
        return found

    def shows(self, path: str) -> bool:
        """Whether a type has an `impl Show`."""
        listing = self.query("map", f"{path.rpartition('.')[0]}.*", "--sig")
        wanted = re.compile(rf"\bShow for {re.escape(path)}$")
        return any(s["kind"] == "impl" and wanted.search(s["sig"]) for s in listing.get("sigs", []))

    def notices(self) -> dict[str, bytes]:
        folder = self.program.resolve().parent
        return {n: (folder / n).read_bytes() for n in NOTICES if (folder / n).exists()}


def read_surface(blood: Blood, namespace: str) -> tuple[surface.Surface, Path]:
    # `map` lists nothing for code that doesn't load, so let `check` say why first.
    blood("check", what="blood check")
    listing = blood.query("map", "--sig", "--all").get("sigs", [])
    own = [s for s in listing if not s["file"].startswith(".blood/")]
    found = surface.read(namespace, own, blood.show, blood.shows)
    inside = [blood.folder / s["file"] for s in own if s["name"].startswith(f"{namespace}.")]
    return found, min(inside, key=lambda f: len(f.parts)).parent


def is_free_threaded() -> bool:
    return bool(sysconfig.get_config_var("Py_GIL_DISABLED"))


def link(work: Path, archive: str, out: Path) -> None:
    compiler = os.environ.get("BLOOD_CC") or os.environ.get("CC") or "clang"
    if sys.platform == "darwin":
        shape = [
            f"-mmacosx-version-min={MACOS}",
            "-bundle",
            "-undefined",
            "dynamic_lookup",
            "-Wl,-exported_symbol,_PyInit__native",
            "-Wl,-dead_strip",
            "-Wl,-x",
        ]
    else:
        shape = ["-shared", "-Wl,--exclude-libs,ALL", "-Wl,--gc-sections", "-Wl,-s", "-Wl,-z,now"]
    limited = [] if is_free_threaded() else [f"-DPy_LIMITED_API={LIMITED_API}"]
    warnings = ["-Wall", "-Wextra", "-Wno-missing-field-initializers"]
    includes = [f"-I{folder}" for folder in (sysconfig.get_path("include"), HERE, work)]
    inputs = [str(work / "module.c"), str(work / archive), "-lm"]
    options = ["-O2", "-fPIC", "-fvisibility=hidden", *warnings, *limited, *includes]
    command = [compiler, *options, *inputs, *shape, "-o", str(out)]
    run(command, work, "compiling the extension")


def build(project: Path) -> Built:
    if not (project / "package.blood").exists():
        raise BuildError(f"there's no package.blood in {project}")
    if sys.platform not in ("darwin", "linux"):
        raise BuildError(f"{sys.platform} isn't supported yet")
    if sys.platform == "darwin" and platform.machine() != "arm64":
        raise BuildError("on a Mac, use an Apple silicon Python: Blood can't build for Intel here")
    work = project / ".blood-python"
    (work / "source").mkdir(parents=True, exist_ok=True)
    with open(work / "lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # Two builds would overwrite each other's files.
        return build_in(work, project)


def build_in(work: Path, project: Path) -> Built:
    source = work / "source"
    stage(project, source)
    package = allow_shims(source / "package.blood")
    namespace = package.replace("-", "_")
    module = namespace.replace(".", "_")
    blood = Blood(source)
    if (source / "package.lock").exists():
        blood("pkg", "fetch", what="fetching the packages in package.lock")
    found, where = read_surface(blood, namespace)
    for i, text in enumerate(shim.write(found)):
        (where / f"bpy_shim{i}.blood").write_text(text)
    blood("check", what="blood check")
    target = ["--target", "macos-arm64"] if sys.platform == "darwin" else []
    outputs = ["--emit-header", str(work / "shims.h"), "-o", str(work / "libshims.a")]
    blood("build", package, "--emit", "staticlib", *target, *outputs, what="blood build")
    (work / "module.c").write_text(glue.write(found, module, "shims.h"))
    suffix = sysconfig.get_config_var("EXT_SUFFIX") if is_free_threaded() else ".abi3.so"
    library = work / f"_native{suffix}"
    link(work, "libshims.a", library)
    files = {
        "__init__.py": stubs.package_init(found).encode(),
        "__init__.pyi": stubs.write(found).encode(),
        "py.typed": b"",
        library.name: library.read_bytes(),
    }
    return Built(module, {f"{module}/{n}": data for n, data in files.items()}, blood.notices())
