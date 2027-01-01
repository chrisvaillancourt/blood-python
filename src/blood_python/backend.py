"""The hooks that `uv build` and `pip` call. Both run them from the project's folder."""

import base64
import csv
import gzip
import hashlib
import io
import platform
import sys
import sysconfig
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path

from pyproject_metadata import StandardMetadata

from .build import MACOS, MANIFESTS, BuildError, build, is_free_threaded, load
from .surface import Unsupported


def read_metadata(project: Path) -> StandardMetadata:
    with open(project / "pyproject.toml", "rb") as file:
        metadata = StandardMetadata.from_pyproject(tomllib.load(file), project)
    if metadata.dynamic:
        raise BuildError(f"pyproject.toml has to state {', '.join(metadata.dynamic)} itself")
    named_files(metadata, project)
    return metadata


def named_files(metadata: StandardMetadata, project: Path) -> list[Path]:
    """The README and the licenses, relative to the project."""
    files = list(metadata.license_files or [])
    for part in (metadata.readme, metadata.license):
        if part and not isinstance(part, str) and part.file:
            files.append(part.file)
    for file in files:
        if not (project / file).is_relative_to(project) or ".." in file.parts:
            raise BuildError(
                f"pyproject.toml names {file}, which an sdist can't hold. Copy that file into the "
                "project, and give its path without `..`"
            )
    return [(project / file).relative_to(project) for file in files]


def distribution(metadata: StandardMetadata) -> str:
    return f"{metadata.canonical_name.replace('-', '_')}-{metadata.version}"


def wheel_tag() -> str:
    if is_free_threaded():
        version = f"cp{sys.version_info.major}{sys.version_info.minor}"
        python = f"{version}-{version}t"
    else:
        python = "cp312-abi3"
    return f"{python}-{platform_tag()}"


def platform_tag() -> str:
    if sys.platform == "darwin":
        return f"macosx_{MACOS.replace('.', '_')}_arm64"
    if sys.platform == "linux":
        libc, version = platform.libc_ver()
        if libc == "glibc":
            return f"manylinux_{version.replace('.', '_')}_{platform.machine()}"
    return sysconfig.get_platform().replace("-", "_").replace(".", "_")


def entry_points(metadata: StandardMetadata) -> str:
    groups = {
        "console_scripts": metadata.scripts,
        "gui_scripts": metadata.gui_scripts,
        **metadata.entrypoints,
    }
    return "\n".join(
        f"[{group}]\n" + "".join(f"{name} = {target}\n" for name, target in entries.items())
        for group, entries in groups.items()
        if entries
    )


def licenses(metadata: StandardMetadata, project: Path, notices: dict[str, bytes]) -> dict:
    """The project's license files, then Blood's in a folder of their own."""
    own = metadata.license_files or []
    # Some filesystems can't tell `blood` from `Blood`.
    if clash := next((p for p in own if p.parts[0].lower() == "blood"), None):
        raise BuildError(f"rename {clash}: a wheel keeps Blood's own licenses in `blood`")
    blood = {f"blood/{name}": data for name, data in notices.items()}
    return {p.as_posix(): (project / p).read_bytes() for p in own} | blood


def write_wheel(path: Path, metadata: StandardMetadata, tag: str, files: dict[str, bytes]) -> None:
    info = f"{distribution(metadata)}.dist-info"
    wheel = f"Wheel-Version: 1.0\nGenerator: blood-python\nRoot-Is-Purelib: false\nTag: {tag}\n"
    scripts = entry_points(metadata)
    files = {
        **files,
        f"{info}/METADATA": bytes(metadata.as_rfc822()),
        f"{info}/WHEEL": wheel.encode(),
        **({f"{info}/entry_points.txt": scripts.encode()} if scripts else {}),
    }
    record = io.StringIO()
    rows = csv.writer(record, lineterminator="\n")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            rows.writerow([name, f"sha256={digest}", len(data)])
            add(archive, name, data)
        rows.writerow([f"{info}/RECORD", "", ""])
        add(archive, f"{info}/RECORD", record.getvalue().encode())


def add(archive: zipfile.ZipFile, name: str, data: bytes) -> None:
    entry = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
    entry.compress_type = zipfile.ZIP_DEFLATED
    entry.external_attr = (0o755 if name.endswith(".so") else 0o644) << 16
    archive.writestr(entry, data)


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None) -> str:
    project = Path.cwd()
    try:
        metadata = read_metadata(project)
        built = build(project)
        found = licenses(metadata, project, built.notices)
    except (BuildError, Unsupported) as problem:
        raise SystemExit(f"blood-python: {problem}") from None
    info = f"{distribution(metadata)}.dist-info"
    files = built.files | {f"{info}/licenses/{name}": data for name, data in found.items()}
    tag = wheel_tag()
    name = f"{distribution(metadata)}-{tag}.whl"
    write_wheel(Path(wheel_directory, name), metadata, tag, files)
    return name


def build_editable(wheel_directory, config_settings=None, metadata_directory=None) -> str:
    """The compiled module is a copy, so a source change needs another `uv sync`."""
    return build_wheel(wheel_directory, config_settings, metadata_directory)


def build_sdist(sdist_directory, config_settings=None) -> str:
    """Packs only what a build reads: the sources, `pyproject.toml`, and the files it names."""
    project = Path.cwd()
    try:
        metadata = read_metadata(project)
        with tempfile.TemporaryDirectory(prefix="blood-python-") as work:
            sources = load(project, Path(work, "source")).files
    except (BuildError, Unsupported) as problem:
        raise SystemExit(f"blood-python: {problem}") from None
    manifests = [Path(name) for name in MANIFESTS if (project / name).exists()]
    wanted = {Path("pyproject.toml"), *named_files(metadata, project), *manifests, *sources}
    base = distribution(metadata)
    files = {p.as_posix(): (project / p).read_bytes() for p in wanted}
    files["PKG-INFO"] = bytes(metadata.as_rfc822())
    path = Path(sdist_directory, f"{base}.tar.gz")
    # Fixed times and no owner, so the archive holds nothing about the machine that made it.
    with (
        open(path, "wb") as raw,
        gzip.GzipFile(fileobj=raw, mode="wb", filename="", mtime=0) as packed,
        tarfile.open(fileobj=packed, mode="w", format=tarfile.PAX_FORMAT) as archive,
    ):
        for name, data in sorted(files.items()):
            entry = tarfile.TarInfo(f"{base}/{name}")
            entry.size = len(data)
            entry.mode = 0o644
            archive.addfile(entry, io.BytesIO(data))
    return path.name
