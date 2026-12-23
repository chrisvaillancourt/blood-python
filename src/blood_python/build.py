"""Turns a project into a compiled module: stages its Blood code, adds the shims, and links."""

import json
import os
import re
import shutil
import subprocess
import sys
import sysconfig
from dataclasses import dataclass
from pathlib import Path

from . import glue, shim, stubs, surface

SKIPPED = {"build", "dist", "node_modules", "target", "__pycache__"}
HERE = Path(__file__).parent
SHIM_FILE = "bpy_shim.blood"
LIMITED_API = "0x030C0000"
"""Python 3.12, so one build works on that version and every later one that has a GIL."""


class BuildError(Exception):
    """Something the person building the package can act on."""


@dataclass
class Built:
    module: str
    files: dict[str, bytes]
    """What goes in the wheel, by path."""


def run(command: list[str], cwd: Path, what: str) -> str:
    done = subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)
    if done.returncode:
        raise BuildError(f"{what} failed:\n{(done.stdout + done.stderr).strip()}")
    return done.stdout


def find_blood() -> str:
    named = os.environ.get("BLOOD")
    found = shutil.which(named or "blood")
    if not found:
        wanted = (
            f"BLOOD is set to {named}, which isn't a program" if named else "there's no `blood`"
        )
        raise BuildError(f"{wanted} on PATH. Install Blood: https://github.com/anomalyco/blood")
    return str(Path(found).absolute())


def stage(project: Path, target: Path) -> None:
    """Mirrors the project's sources, leaving Blood's own cache in `target` alone."""
    wanted = {}
    for folder, folders, files in os.walk(project):
        folders[:] = [f for f in folders if not f.startswith(".") and f not in SKIPPED]
        for name in files:
            source = Path(folder, name)
            if source.suffix == ".blood" or name == "package.lock":
                wanted[source.relative_to(project)] = source
    for old in [p for p in target.rglob("*") if p.is_file()]:
        inside = old.relative_to(target)
        if inside.parts[0] != ".blood" and inside not in wanted and old.name != SHIM_FILE:
            old.unlink()
    for inside, source in wanted.items():
        copy = target / inside
        if not copy.exists() or copy.read_bytes() != source.read_bytes():
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, copy)


def allow_shims(manifest: Path) -> str:
    """Lets the package export the shims. Returns its name."""
    text = manifest.read_text()
    code = re.sub(r"//[^\n]*", "", text)
    name = re.search(r'\bPackage\s*\{[^{}]*?\bname:\s*"([^"]+)"', code)
    if not name:
        raise BuildError(f'{manifest.name} has no `Package {{ name: "..." }}`')
    if re.search(r"(?m)^\s*ffi:|[,{]\s*ffi:", code):
        raise BuildError(
            "package.blood can't have its own `ffi` yet. Move that code to a dependency"
        )
    if re.search(r"\bsource:\s*\.Path\b", code):
        raise BuildError("package.blood can't use a `.Path` dependency yet. Use `.Git` or `.Blood`")
    end = text.rstrip().rfind("}")
    head = text[:end].rstrip()
    comma = "" if head.endswith((",", "{")) else ","
    manifest.write_text(f'{head}{comma}\n    ffi: Ffi {{ symbols: ["bpy_*"] }}\n}}\n')
    return name.group(1)


class Blood:
    def __init__(self, folder: Path) -> None:
        self.program = find_blood()
        self.folder = folder

    def __call__(self, *args: str, what: str) -> str:
        return run([self.program, *args], self.folder, what)

    def query(self, *args: str) -> dict:
        command = [self.program, "--json", *args]
        done = subprocess.run(command, cwd=self.folder, capture_output=True, text=True, check=False)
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


def read_surface(blood: Blood, namespace: str) -> tuple[surface.Surface, Path]:
    listing = blood.query("map", f"{namespace}.*", "--sig")
    if not listing.get("sigs"):
        # `map` finds nothing in code that doesn't load, so let `check` say why.
        blood("check", what="blood check")
        raise BuildError(f"`{namespace}` has no `pub fn` to offer Python")
    own = [s for s in listing["sigs"] if s["name"].startswith(f"{namespace}.")]
    where = min((blood.folder / s["file"] for s in own), key=lambda f: len(f.parts)).parent
    return surface.read(namespace, own, blood.show, blood.shows), where


def is_free_threaded() -> bool:
    return bool(sysconfig.get_config_var("Py_GIL_DISABLED"))


def link(work: Path, header: str, archive: str, out: Path) -> None:
    compiler = os.environ.get("BLOOD_CC") or os.environ.get("CC") or "clang"
    if sys.platform == "darwin":
        shape = [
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
    run(
        [
            compiler,
            "-O2",
            "-fPIC",
            "-fvisibility=hidden",
            "-Wall",
            "-Wextra",
            "-Wno-missing-field-initializers",
            *limited,
            f"-I{sysconfig.get_path('include')}",
            f"-I{HERE}",
            f"-I{work}",
            str(work / "module.c"),
            str(work / archive),
            "-lm",
            *shape,
            "-o",
            str(out),
        ],
        work,
        "compiling the extension",
    )


def build(project: Path) -> Built:
    if not (project / "package.blood").exists():
        raise BuildError(f"there's no package.blood in {project}")
    work = project / ".blood-python"
    source = work / "source"
    source.mkdir(parents=True, exist_ok=True)
    stage(project, source)
    namespace = allow_shims(source / "package.blood")
    module = re.sub(r"\W", "_", namespace)
    blood = Blood(source)
    if (source / "package.lock").exists():
        blood("pkg", "fetch", what="fetching the packages in package.lock")
    found, where = read_surface(blood, namespace)
    (where / SHIM_FILE).write_text(shim.write(found))
    blood("check", what="blood check")
    blood(
        "build",
        namespace,
        "--emit",
        "staticlib",
        *target(),
        "--emit-header",
        str(work / "shims.h"),
        "-o",
        str(work / "libshims.a"),
        what="blood build",
    )
    (work / "module.c").write_text(glue.write(found, module, "shims.h"))
    suffix = sysconfig.get_config_var("EXT_SUFFIX") if is_free_threaded() else ".abi3.so"
    library = work / f"_native{suffix}"
    link(work, "shims.h", "libshims.a", library)
    return Built(
        module,
        {
            f"{module}/__init__.py": stubs.package_init(found).encode(),
            f"{module}/__init__.pyi": stubs.write(found).encode(),
            f"{module}/py.typed": b"",
            f"{module}/{library.name}": library.read_bytes(),
        },
    )


def target() -> list[str]:
    return ["--target", "macos-arm64"] if sys.platform == "darwin" else []
