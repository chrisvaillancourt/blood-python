"""Turns a project into a compiled module: stages its Blood code, adds the shims, and links."""

import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import sysconfig
import tempfile
from dataclasses import dataclass
from pathlib import Path

from . import glue, shim, stubs, surface
from .signature import parse_manifest
from .surface import check_name

HERE = Path(__file__).parent
SOURCES = (".blood", ".\U0001fa78")
"""What the name of a Blood file can end in."""
MANIFESTS = ("package.blood", "package.lock")
SHIMS = "bpy_shims.blood"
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
    """Build for the systems that the wheel's name promises. It can't name a CPU, so for any."""
    if sys.platform == "darwin":
        return {**os.environ, "MACOSX_DEPLOYMENT_TARGET": MACOS}
    if sys.platform == "linux" and not os.environ.get("BLOOD_CPU", "").strip():
        return {**os.environ, "BLOOD_CPU": "generic"}
    return dict(os.environ)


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


def read_manifest(manifest: Path) -> tuple[dict[str, str], str, int]:
    """Its fields, its text, and where in the text to add a field."""
    text = manifest.read_text()
    try:
        fields, end = parse_manifest(text)
        fields["name"]
    except (ValueError, KeyError):
        raise BuildError(f'{manifest.name} has no `Package {{ name: "..." }}`') from None
    return fields, text, end


def stage(project: Path, target: Path) -> None:
    """Copies all that Blood could read, and every link, so that Blood decides what counts."""
    if not (project / "package.blood").is_file():
        raise BuildError(f"there's no package.blood in {project}")
    for folder, folders, files in os.walk(project):
        folders[:] = [f for f in folders if not f.startswith(".")]
        for name in (*folders, *(f for f in files if not f.startswith("."))):
            source = Path(folder, name)
            copy = target / source.relative_to(project)
            if source.is_symlink():
                copy.parent.mkdir(parents=True, exist_ok=True)
                copy.symlink_to(source.readlink())
            elif source.suffix in SOURCES and source.is_file():
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, copy)
    for name in MANIFESTS:
        # These are written to later, which would change what a link leads to.
        if (project / name).is_symlink():
            raise BuildError(f"{name} is a symbolic link, which Blood can't load")
    if (project / "package.lock").exists():
        shutil.copyfile(project / "package.lock", target / "package.lock")


def allow_shims(manifest: Path) -> str:
    """Lets the package export the shims. Returns its name."""
    fields, text, end = read_manifest(manifest)
    if "batches" in fields:
        raise BuildError("package.blood can't choose its files with `batches` yet. Leave it out")
    if "ffi" in fields:
        raise BuildError(
            "package.blood can't have its own `ffi` yet. Move that code to a dependency"
        )
    if re.search(r"\bsource:\s*\.Path\b", fields.get("deps", "")):
        raise BuildError("package.blood can't use a `.Path` dependency yet. Use `.Git` or `.Blood`")
    manifest.write_text(f'{text[:end]},\n    ffi: Ffi {{ symbols: ["bpy_*"] }}{text[end:]}')
    return fields["name"].strip('"')


class Blood:
    def __init__(self, folder: Path) -> None:
        self.program = find_blood()
        self.folder = folder
        self.shown: list[str] | None = None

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
        if self.shown is None:
            listing = self.query("map", "**", "std.*", "--sig")["sigs"]
            self.shown = [s["sig"] for s in listing if s["kind"] == "impl"]
        return any(sig.endswith(f"Show for {path}") for sig in self.shown)

    def notices(self) -> dict[str, bytes]:
        folder = self.program.resolve().parent
        if missing := [n for n in NOTICES if not (folder / n).exists()]:
            raise BuildError(
                f"{', '.join(missing)} should be beside {self.program.resolve()}. Every wheel has "
                "to carry Blood's licenses. Use a released Blood, or copy them there"
            )
        return {n: (folder / n).read_bytes() for n in NOTICES}


@dataclass
class Package:
    """A project that Blood accepts and that has a Python form."""

    name: str
    surface: surface.Surface
    blood: Blood
    files: list[Path]
    """Its source files, relative to the project."""

    @property
    def namespace(self) -> str:
        return self.surface.namespace


def load(project: Path, source: Path) -> Package:
    """Copies `project` to the new folder `source` and reads it there."""
    source.mkdir()
    stage(project, source)
    name = allow_shims(source / "package.blood")
    namespace = name.replace("-", "_")
    check_name(namespace.replace(".", "_"), "package.blood")
    blood = Blood(source)
    if (source / "package.lock").exists():
        blood("pkg", "fetch", what="fetching the packages in package.lock")
    # `map` lists nothing for code that doesn't load, so let `check` say why first.
    blood("check", what="blood check")
    listing = blood.query("map", "--outline")["outline"]
    # It also lists the packages that this one uses, which are in Blood's cache.
    own = [s for s in listing if (source / s["file"]).is_relative_to(source)]
    files = sorted({Path(s["file"]) for s in own})
    if clash := next((f for f in files if f.name == SHIMS), None):
        raise BuildError(f"rename {clash}: blood-python writes a file with that name")
    return Package(name, surface.read(namespace, own, blood.show, blood.shows), blood, files)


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
    extra = shlex.split(os.environ.get("CFLAGS", ""))
    command = [compiler, *options, *extra, *inputs, *shape, "-o", str(out)]
    run(command, work, "compiling the extension")


def build(project: Path) -> Built:
    # Blood keeps compiled code in its own cache, so starting from nothing each time is fast.
    with tempfile.TemporaryDirectory(prefix="blood-python-") as work:
        return build_in(Path(work), project)


def build_in(work: Path, project: Path) -> Built:
    """Leaves the generated Blood and C in `work`."""
    if sys.platform not in ("darwin", "linux"):
        raise BuildError(f"{sys.platform} isn't supported yet")
    if sys.platform == "darwin" and platform.machine() != "arm64":
        raise BuildError("on a Mac, use an Apple silicon Python: Blood can't build for Intel here")
    source = work / "source"
    package = load(project, source)
    blood, found = package.blood, package.surface
    notices = blood.notices()
    module = package.namespace.replace(".", "_")
    where = source / min(package.files, key=lambda f: len(f.parts)).parent
    shims, additions = shim.write(found)
    (where / SHIMS).write_text(shims)
    for name, text in additions.items():
        with open(source / name, "a") as file:
            file.write(text)
    blood("check", what="blood check")
    target = ["--target", "macos-arm64"] if sys.platform == "darwin" else []
    outputs = ["--emit-header", str(work / "shims.h"), "-o", str(work / "libshims.a")]
    blood("build", package.name, "--emit", "staticlib", *target, *outputs, what="blood build")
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
    return Built(module, {f"{module}/{n}": data for n, data in files.items()}, notices)
