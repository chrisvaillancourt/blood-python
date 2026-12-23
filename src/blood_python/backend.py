"""The hooks that `uv build` and `pip` call. Both run them from the project's folder."""

import base64
import hashlib
import io
import os
import platform
import sys
import sysconfig
import tarfile
import tomllib
import zipfile
from pathlib import Path

from pyproject_metadata import StandardMetadata

from .build import SKIPPED, BuildError, build, is_free_threaded
from .surface import Unsupported

EPOCH = (1980, 1, 1, 0, 0, 0)


def read_metadata(project: Path) -> StandardMetadata:
    with open(project / "pyproject.toml", "rb") as file:
        return StandardMetadata.from_pyproject(tomllib.load(file), project)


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
        return "macosx_15_0_arm64"  # The oldest macOS that Blood supports.
    if sys.platform == "linux":
        libc, version = platform.libc_ver()
        if libc == "glibc":
            return f"manylinux_{version.replace('.', '_')}_{platform.machine()}"
    return sysconfig.get_platform().replace("-", "_").replace(".", "_")


def write_wheel(path: Path, metadata: StandardMetadata, tag: str, files: dict[str, bytes]) -> None:
    info = f"{distribution(metadata)}.dist-info"
    wheel = f"Wheel-Version: 1.0\nGenerator: blood-python\nRoot-Is-Purelib: false\nTag: {tag}\n"
    files = {
        **files,
        f"{info}/METADATA": bytes(metadata.as_rfc822()),
        f"{info}/WHEEL": wheel.encode(),
    }
    record = []
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            record.append(f"{name},sha256={digest},{len(data)}\n")
            add(archive, name, data)
        add(archive, f"{info}/RECORD", ("".join(record) + f"{info}/RECORD,,\n").encode())


def add(archive: zipfile.ZipFile, name: str, data: bytes) -> None:
    entry = zipfile.ZipInfo(name, EPOCH)
    entry.compress_type = zipfile.ZIP_DEFLATED
    entry.external_attr = (0o755 if name.endswith(".so") else 0o644) << 16
    archive.writestr(entry, data)


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None) -> str:
    project = Path.cwd()
    metadata = read_metadata(project)
    try:
        built = build(project)
    except (BuildError, Unsupported) as problem:
        raise SystemExit(f"blood-python: {problem}") from None
    tag = wheel_tag()
    name = f"{distribution(metadata)}-{tag}.whl"
    write_wheel(Path(wheel_directory, name), metadata, tag, built.files)
    return name


def build_editable(wheel_directory, config_settings=None, metadata_directory=None) -> str:
    """The compiled module is a copy, so a source change needs another `uv sync`."""
    return build_wheel(wheel_directory, config_settings, metadata_directory)


def build_sdist(sdist_directory, config_settings=None) -> str:
    project = Path.cwd()
    metadata = read_metadata(project)
    base = distribution(metadata)
    path = Path(sdist_directory, f"{base}.tar.gz")
    with tarfile.open(path, "w:gz", format=tarfile.PAX_FORMAT) as archive:
        for folder, folders, files in os.walk(project):
            folders[:] = sorted(f for f in folders if not f.startswith(".") and f not in SKIPPED)
            for name in sorted(files):
                source = Path(folder, name)
                if source.resolve() != path.resolve() and not name.startswith("."):
                    archive.add(source, f"{base}/{source.relative_to(project)}")
        info = tarfile.TarInfo(f"{base}/PKG-INFO")
        text = bytes(metadata.as_rfc822())
        info.size = len(text)
        archive.addfile(info, io.BytesIO(text))
    return path.name
