#!/usr/bin/env python3
"""Build Click's hermetic macOS arm64 Edge TTS runtime.

The resulting directory is intended to be copied verbatim to:

    Click.app/Contents/Resources/ClickTTSRuntime

This builder never uses a Python runtime or package from Hermes, PATH, or the
Reader Runtime as an input. It downloads only exact, hash-locked artifacts,
extracts them without pip, removes packaging tools, and emits a canonical
runtime manifest. The packager must run ``--manifest-only`` again after
signing nested Mach-O files and before signing the outer Click.app bundle.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import List, Mapping, Sequence


SCHEMA_VERSION = 1
MANIFEST_NAME = "runtime-manifest.json"
SBOM_NAME = "sbom.cyclonedx.json"
PYTHON_EXECUTABLE = "python/bin/python3.11"
HELPER_PATH = "helper/click_tts_helper.py"
LOCK_LINE = re.compile(
    r"^(?P<name>[A-Za-z0-9_.-]+)\s+@\s+"
    r"(?P<url>https://[^#\s]+)#sha256=(?P<sha256>[0-9a-f]{64})$"
)
SAFE_ARTIFACT_HOSTS = {
    "github.com",
    "files.pythonhosted.org",
    "raw.githubusercontent.com",
}
EXPECTED_PACKAGES: Mapping[str, str] = {
    "aiohappyeyeballs": "2.7.1",
    "aiohttp": "3.14.3",
    "aiosignal": "1.4.0",
    "attrs": "26.1.0",
    "certifi": "2026.7.22",
    "edge-tts": "7.4.1",
    "frozenlist": "1.8.0",
    "idna": "3.18",
    "multidict": "6.7.1",
    "propcache": "0.5.2",
    "tabulate": "0.10.0",
    "typing-extensions": "4.16.0",
    "yarl": "1.24.5",
}
LICENSES: Mapping[str, str] = {
    "aiohappyeyeballs": "PSF-2.0",
    "aiohttp": "Apache-2.0 AND MIT",
    "aiosignal": "Apache-2.0",
    "attrs": "MIT",
    "certifi": "MPL-2.0",
    "edge-tts": "LGPL-3.0-only AND MIT",
    "frozenlist": "Apache-2.0",
    "idna": "BSD-3-Clause",
    "multidict": "Apache-2.0",
    "propcache": "Apache-2.0",
    "tabulate": "MIT",
    "typing-extensions": "PSF-2.0",
    "yarl": "Apache-2.0",
}
PROJECT_URLS: Mapping[str, str] = {
    "aiohappyeyeballs": "https://github.com/aio-libs/aiohappyeyeballs",
    "aiohttp": "https://github.com/aio-libs/aiohttp",
    "aiosignal": "https://github.com/aio-libs/aiosignal",
    "attrs": "https://github.com/python-attrs/attrs",
    "certifi": "https://github.com/certifi/python-certifi",
    "edge-tts": "https://github.com/rany2/edge-tts",
    "frozenlist": "https://github.com/aio-libs/frozenlist",
    "idna": "https://github.com/kjd/idna",
    "multidict": "https://github.com/aio-libs/multidict",
    "propcache": "https://github.com/aio-libs/propcache",
    "tabulate": "https://github.com/astanin/python-tabulate",
    "typing-extensions": "https://github.com/python/typing_extensions",
    "yarl": "https://github.com/aio-libs/yarl",
}


class BuildError(RuntimeError):
    """A supply-chain or output invariant was not satisfied."""


@dataclass(frozen=True)
class WheelArtifact:
    name: str
    version: str
    filename: str
    url: str
    sha256: str


def _normalize_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_json(path: Path, value: object) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.unlink(missing_ok=True)
    payload = (json.dumps(value, indent=2, sort_keys=True) + "\n").encode("utf-8")
    with temporary.open("xb") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    temporary.chmod(0o644)
    os.replace(temporary, path)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _safe_relative(raw: str) -> PurePosixPath:
    path = PurePosixPath(raw)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise BuildError(f"unsafe archive member path: {raw!r}")
    return path


def _assert_safe_output(output: Path, repo_root: Path) -> None:
    resolved = output.resolve()
    forbidden = {
        Path("/").resolve(),
        Path.home().resolve(),
        repo_root.resolve(),
        repo_root.parent.resolve(),
    }
    if resolved in forbidden or len(resolved.parts) < 4:
        raise BuildError(f"refusing broad runtime output path: {resolved}")
    if output.exists():
        raise BuildError(f"output already exists; use a fresh staging path: {output}")


def load_python_lock(repo_root: Path) -> dict:
    path = repo_root / "tts_runtime" / "python-runtime.lock.json"
    try:
        lock = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BuildError(f"cannot read Python runtime lock: {exc}") from exc
    required = {
        "schema_version": 1,
        "python_version": "3.11.15",
        "runtime_id": "click-edge-tts-cpython311-macos-arm64-v1",
    }
    for key, expected in required.items():
        if lock.get(key) != expected:
            raise BuildError(f"unexpected Python lock {key}: {lock.get(key)!r}")
    archive = lock.get("archive", {})
    if archive.get("sha256") != (
        "f1461690377000ee2161af52db780b7c1a200549fff7c8064e47e1ee1832265b"
    ):
        raise BuildError("unexpected CPython archive hash")
    filename = archive.get("filename", "")
    if filename != (
        "cpython-3.11.15+20260602-aarch64-apple-darwin-"
        "install_only_stripped.tar.gz"
    ):
        raise BuildError("unexpected CPython archive filename")
    _validate_artifact_url(archive.get("url", ""), filename)
    if lock.get("source_commit") != "9150a58ba8fbf6e9f0683ec3d66365e9b3d1d8e8":
        raise BuildError("unexpected python-build-standalone source commit")
    license_sources = lock.get("license_sources")
    if not isinstance(license_sources, list) or len(license_sources) != 21:
        raise BuildError("python-build-standalone license source set is incomplete")
    seen_license_names = set()
    for source in license_sources:
        if not isinstance(source, dict):
            raise BuildError("invalid Python license source entry")
        license_name = source.get("filename", "")
        license_sha256 = source.get("sha256", "")
        license_url = source.get("url", "")
        if (
            not isinstance(license_name, str)
            or not license_name
            or PurePosixPath(license_name).name != license_name
            or license_name in seen_license_names
            or not isinstance(license_sha256, str)
            or not re.fullmatch(r"[0-9a-f]{64}", license_sha256)
            or not isinstance(license_url, str)
            or (
                "/astral-sh/python-build-standalone/"
                "9150a58ba8fbf6e9f0683ec3d66365e9b3d1d8e8/"
            )
            not in license_url
        ):
            raise BuildError("invalid Python license source lock")
        _validate_artifact_url(license_url, license_name)
        seen_license_names.add(license_name)
    return lock


def _validate_artifact_url(url: str, expected_filename: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in SAFE_ARTIFACT_HOSTS:
        raise BuildError(f"artifact URL is not on an allowed HTTPS host: {url}")
    actual = urllib.parse.unquote(PurePosixPath(parsed.path).name)
    if actual != expected_filename:
        raise BuildError(
            f"artifact URL filename mismatch: expected {expected_filename}, got {actual}"
        )


def load_wheel_lock(repo_root: Path) -> List[WheelArtifact]:
    path = (
        repo_root
        / "tts_runtime"
        / "requirements-edge-tts-macos-arm64-py311.lock"
    )
    artifacts: List[WheelArtifact] = []
    for number, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = LOCK_LINE.fullmatch(line)
        if not match:
            raise BuildError(f"invalid wheel lock line {number}")
        name = _normalize_name(match.group("name"))
        url = match.group("url")
        filename = urllib.parse.unquote(PurePosixPath(urllib.parse.urlparse(url).path).name)
        _validate_artifact_url(url, filename)
        if not filename.endswith(".whl"):
            raise BuildError(f"locked artifact is not a wheel: {filename}")
        wheel_parts = filename[:-4].split("-")
        if len(wheel_parts) < 5:
            raise BuildError(f"malformed wheel filename: {filename}")
        wheel_name = _normalize_name(wheel_parts[0])
        version = wheel_parts[1]
        if wheel_name != name:
            raise BuildError(f"wheel project mismatch for {filename}: {name}")
        allowed_tag = (
            filename.endswith("-py3-none-any.whl")
            or filename.endswith("-cp311-cp311-macosx_11_0_arm64.whl")
        )
        if not allowed_tag:
            raise BuildError(f"wheel has an unexpected target tag: {filename}")
        artifacts.append(
            WheelArtifact(
                name=name,
                version=version,
                filename=filename,
                url=url,
                sha256=match.group("sha256"),
            )
        )
    actual = {artifact.name: artifact.version for artifact in artifacts}
    if actual != EXPECTED_PACKAGES:
        raise BuildError(
            f"wheel lock package set differs from the reviewed set: {actual!r}"
        )
    if len(actual) != len(artifacts):
        raise BuildError("wheel lock contains duplicate projects")
    return artifacts


def _download(url: str, destination: Path, expected_sha256: str) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    if destination.exists():
        actual = _sha256(destination)
        if actual == expected_sha256:
            return destination
        raise BuildError(
            f"cached artifact hash mismatch for {destination.name}: {actual}"
        )
    partial = destination.with_name(f".{destination.name}.partial")
    partial.unlink(missing_ok=True)
    request = urllib.request.Request(
        url, headers={"User-Agent": "ClickTTSRuntimeBuilder/1"}
    )
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(request, timeout=120) as response, partial.open(
            "xb"
        ) as output:
            for chunk in iter(lambda: response.read(1024 * 1024), b""):
                digest.update(chunk)
                output.write(chunk)
            output.flush()
            os.fsync(output.fileno())
        actual = digest.hexdigest()
        if actual != expected_sha256:
            raise BuildError(
                f"download hash mismatch for {destination.name}: {actual}"
            )
        partial.chmod(0o644)
        os.replace(partial, destination)
    finally:
        partial.unlink(missing_ok=True)
    return destination


def _extract_tar(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, mode=0o755)
    links: List[tarfile.TarInfo] = []
    with tarfile.open(archive, "r:*") as bundle:
        for member in bundle:
            relative = _safe_relative(member.name)
            target = destination.joinpath(*relative.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True, mode=0o755)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
                source = bundle.extractfile(member)
                if source is None:
                    raise BuildError(f"cannot read archive member: {member.name}")
                with target.open("xb") as output:
                    shutil.copyfileobj(source, output)
                target.chmod(stat.S_IMODE(member.mode) & 0o755 or 0o644)
            elif member.issym() or member.islnk():
                links.append(member)
            else:
                raise BuildError(f"unsupported special archive member: {member.name}")
    pending = list(links)
    while pending:
        deferred: List[tarfile.TarInfo] = []
        for member in pending:
            relative = _safe_relative(member.name)
            target = destination.joinpath(*relative.parts)
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            if member.issym():
                link_relative = _safe_relative(
                    str(PurePosixPath(member.name).parent / member.linkname)
                )
            else:
                link_relative = _safe_relative(member.linkname)
            link_target = destination.joinpath(*link_relative.parts)
            if not _inside(link_target, destination):
                raise BuildError(f"archive link escapes extraction root: {member.name}")
            if not link_target.exists():
                deferred.append(member)
                continue
            os.symlink(os.path.relpath(link_target, target.parent), target)
        if len(deferred) == len(pending):
            unresolved = ", ".join(member.name for member in deferred[:5])
            raise BuildError(f"archive contains unresolved links: {unresolved}")
        pending = deferred


def _wheel_destination(member: PurePosixPath, site_packages: Path) -> Path | None:
    data_index = next(
        (index for index, part in enumerate(member.parts) if part.endswith(".data")),
        None,
    )
    if data_index is None:
        relative = member
    else:
        if len(member.parts) <= data_index + 2:
            return None
        scheme = member.parts[data_index + 1]
        if scheme in {"purelib", "platlib"}:
            relative = PurePosixPath(*member.parts[data_index + 2 :])
        elif scheme == "scripts":
            # The helper imports edge_tts directly; CLI entry points are forbidden.
            return None
        else:
            raise BuildError(f"unsupported wheel .data scheme: {scheme}")
    return site_packages.joinpath(*relative.parts)


def _extract_wheel(wheel: Path, site_packages: Path) -> None:
    with zipfile.ZipFile(wheel) as bundle:
        for member in bundle.infolist():
            relative = _safe_relative(member.filename.rstrip("/"))
            target = _wheel_destination(relative, site_packages)
            if target is None:
                continue
            unix_mode = member.external_attr >> 16
            if stat.S_ISLNK(unix_mode):
                raise BuildError(f"wheel contains a symbolic link: {member.filename}")
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True, mode=0o755)
                continue
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            with bundle.open(member) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)
            mode = stat.S_IMODE(unix_mode) if unix_mode else 0o644
            target.chmod(mode & 0o755 or 0o644)


def _copy_wheel_licenses(
    wheel: Path, artifact: WheelArtifact, license_root: Path
) -> None:
    component_root = license_root / f"{artifact.name}-{artifact.version}"
    with zipfile.ZipFile(wheel) as bundle:
        copied = 0
        for member in bundle.infolist():
            if member.is_dir():
                continue
            parts = PurePosixPath(member.filename).parts
            dist_index = next(
                (index for index, part in enumerate(parts) if part.endswith(".dist-info")),
                None,
            )
            if dist_index is None or len(parts) <= dist_index + 1:
                continue
            tail = PurePosixPath(*parts[dist_index + 1 :])
            base = tail.name.lower()
            is_license = (
                tail.parts[0] == "licenses"
                or base in {"license", "license.txt", "license.md", "copying", "notice"}
            )
            if not is_license:
                continue
            if tail.parts[0] == "licenses":
                tail = PurePosixPath(*tail.parts[1:])
            if not tail.parts:
                continue
            target = component_root.joinpath(*_safe_relative(str(tail)).parts)
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
            with bundle.open(member) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)
            target.chmod(0o644)
            copied += 1
    if copied == 0:
        raise BuildError(f"verified wheel did not contain a license: {wheel.name}")


def _remove_packaging_tools(python_root: Path) -> None:
    site_packages = python_root / "lib" / "python3.11" / "site-packages"
    patterns = (
        "pip",
        "pip-*.dist-info",
        "setuptools",
        "setuptools-*.dist-info",
        "wheel",
        "wheel-*.dist-info",
        "pkg_resources",
        "_distutils_hack",
        "distutils-precedence.pth",
    )
    for pattern in patterns:
        for path in site_packages.glob(pattern):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
    ensurepip = python_root / "lib" / "python3.11" / "ensurepip"
    if ensurepip.exists():
        shutil.rmtree(ensurepip)
    for binary in (python_root / "bin").glob("pip*"):
        binary.unlink(missing_ok=True)
    for cache in list(python_root.rglob("__pycache__")):
        if cache.is_dir() and not cache.is_symlink():
            shutil.rmtree(cache)
    for bytecode in python_root.rglob("*.py[co]"):
        bytecode.unlink(missing_ok=True)


def _materialize_symlinks(root: Path) -> None:
    for _pass in range(12):
        links: List[Path] = []
        for current, directories, filenames in os.walk(root, followlinks=False):
            current_path = Path(current)
            links.extend(
                path
                for path in (current_path / name for name in directories + filenames)
                if path.is_symlink()
            )
        if not links:
            return
        for link in sorted(links, key=lambda item: len(item.parts), reverse=True):
            resolved = link.resolve(strict=True)
            if not _inside(resolved, root):
                raise BuildError(f"runtime symlink escapes root: {link}")
            if resolved.is_dir():
                link.unlink()
                shutil.copytree(resolved, link, symlinks=False)
            else:
                mode = stat.S_IMODE(resolved.stat().st_mode)
                link.unlink()
                shutil.copy2(resolved, link)
                link.chmod(mode & 0o755 or 0o644)
    raise BuildError("runtime symlink graph could not be materialized")


def _normalize_permissions(root: Path) -> None:
    for current, directories, filenames in os.walk(root, followlinks=False):
        current_path = Path(current)
        current_path.chmod(0o755)
        for name in directories:
            path = current_path / name
            if path.is_symlink():
                raise BuildError(f"runtime must not contain symlinks: {path}")
            path.chmod(0o755)
        for name in filenames:
            path = current_path / name
            if path.is_symlink() or not path.is_file():
                raise BuildError(f"runtime contains a non-regular file: {path}")
            existing = stat.S_IMODE(path.stat().st_mode)
            path.chmod(0o755 if existing & 0o111 else 0o644)


def _copy_runtime_licenses(
    python_root: Path,
    license_root: Path,
    locked_license_files: Mapping[str, Path],
) -> None:
    cpython_root = license_root / "cpython-3.11.15"
    cpython_root.mkdir(parents=True, exist_ok=True, mode=0o755)
    candidates = [
        python_root / "LICENSE",
        python_root / "LICENSE.txt",
        python_root / "lib" / "python3.11" / "LICENSE.txt",
    ]
    source = next((path for path in candidates if path.is_file()), None)
    if source is None:
        raise BuildError("CPython artifact did not contain its runtime license")
    shutil.copy2(source, cpython_root / source.name)
    distribution_root = license_root / "python-build-standalone-20260602"
    distribution_root.mkdir(parents=True, exist_ok=True, mode=0o755)
    if len(locked_license_files) != 21:
        raise BuildError("locked Python distribution license set is incomplete")
    for name, locked_path in sorted(locked_license_files.items()):
        if not locked_path.is_file():
            raise BuildError(f"locked Python distribution license is missing: {name}")
        shutil.copy2(locked_path, distribution_root / name)


def _cyclonedx_component(artifact: WheelArtifact) -> dict:
    return {
        "bom-ref": f"pkg:pypi/{artifact.name}@{artifact.version}",
        "type": "library",
        "name": artifact.name,
        "version": artifact.version,
        "purl": f"pkg:pypi/{artifact.name}@{artifact.version}",
        "hashes": [{"alg": "SHA-256", "content": artifact.sha256}],
        "licenses": [{"expression": LICENSES[artifact.name]}],
        "externalReferences": [
            {"type": "website", "url": PROJECT_URLS[artifact.name]},
            {"type": "distribution", "url": artifact.url},
        ],
        "properties": [
            {"name": "click:wheel", "value": artifact.filename},
            {"name": "click:target", "value": "macos-arm64-cp311"},
        ],
    }


def generate_sbom(
    output: Path, python_lock: Mapping[str, object], wheels: Sequence[WheelArtifact]
) -> None:
    archive = python_lock["archive"]
    assert isinstance(archive, dict)
    runtime_ref = f"click:{python_lock['runtime_id']}"
    python_ref = (
        "pkg:generic/cpython@3.11.15"
        "?download_url=python-build-standalone-20260602"
    )
    components = [
        {
            "bom-ref": python_ref,
            "type": "application",
            "name": "CPython python-build-standalone",
            "version": "3.11.15+20260602",
            "hashes": [{"alg": "SHA-256", "content": archive["sha256"]}],
            "licenses": [{"expression": "Python-2.0 AND MPL-2.0"}],
            "externalReferences": [
                {"type": "distribution", "url": archive["url"]},
                {
                    "type": "website",
                    "url": "https://github.com/astral-sh/python-build-standalone",
                },
            ],
            "properties": [
                {
                    "name": "click:python-build-standalone-source-commit",
                    "value": str(python_lock["source_commit"]),
                },
                {
                    "name": "click:locked-license-file-count",
                    "value": str(len(python_lock["license_sources"])),
                },
            ],
        }
    ]
    components.extend(_cyclonedx_component(artifact) for artifact in wheels)
    wheel_refs = [f"pkg:pypi/{item.name}@{item.version}" for item in wheels]
    sbom = {
        "$schema": "https://cyclonedx.org/schema/bom-1.5.schema.json",
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "component": {
                "bom-ref": runtime_ref,
                "type": "application",
                "name": "Click TTS Runtime",
                "version": str(python_lock["runtime_id"]),
            }
        },
        "components": components,
        "dependencies": [
            {"ref": runtime_ref, "dependsOn": [python_ref, *wheel_refs]},
            {
                "ref": f"pkg:pypi/edge-tts@{EXPECTED_PACKAGES['edge-tts']}",
                "dependsOn": [
                    ref
                    for ref in wheel_refs
                    if ref != f"pkg:pypi/edge-tts@{EXPECTED_PACKAGES['edge-tts']}"
                ],
            },
        ],
    }
    _canonical_json(output / SBOM_NAME, sbom)


def _manifest_files(root: Path) -> List[dict]:
    files: List[dict] = []
    for current, directories, filenames in os.walk(root, followlinks=False):
        current_path = Path(current)
        for name in directories:
            path = current_path / name
            if path.is_symlink():
                raise BuildError(f"manifest refuses runtime symlink: {path}")
        for name in filenames:
            path = current_path / name
            relative = path.relative_to(root).as_posix()
            if relative == MANIFEST_NAME:
                continue
            if path.is_symlink() or not path.is_file():
                raise BuildError(f"manifest refuses non-regular file: {path}")
            info = path.stat()
            files.append(
                {
                    "mode": format(stat.S_IMODE(info.st_mode), "04o"),
                    "path": relative,
                    "sha256": _sha256(path),
                    "size": info.st_size,
                }
            )
    return sorted(files, key=lambda item: item["path"])


def generate_manifest(output_dir: Path | str, repo_root: Path | None = None) -> dict:
    """Regenerate the canonical manifest after all nested code signing.

    ``runtime-manifest.json`` excludes itself. Callers must sign the outer
    Click.app only after this function returns.
    """

    root = Path(output_dir).resolve()
    source_root = (repo_root or _repo_root()).resolve()
    if not root.is_dir():
        raise BuildError(f"runtime root does not exist: {root}")
    python_lock = load_python_lock(source_root)
    wheels = load_wheel_lock(source_root)
    required = [
        root / PYTHON_EXECUTABLE,
        root / HELPER_PATH,
        root / SBOM_NAME,
        root / "THIRD_PARTY_NOTICES.md",
        root / "licenses",
    ]
    missing = [str(path.relative_to(root)) for path in required if not path.exists()]
    if missing:
        raise BuildError(f"runtime layout is incomplete: {missing}")
    files = _manifest_files(root)
    manifest = {
        "files": files,
        "manifest_excludes": [MANIFEST_NAME],
        "provider": {
            "helper": HELPER_PATH,
            "ipc": "jsonl-stdio",
            "name": "edge-tts",
            "version": EXPECTED_PACKAGES["edge-tts"],
            "wheels": [
                {
                    "filename": artifact.filename,
                    "name": artifact.name,
                    "sha256": artifact.sha256,
                    "version": artifact.version,
                }
                for artifact in wheels
            ],
        },
        "python": {
            "archive_sha256": python_lock["archive"]["sha256"],
            "executable": PYTHON_EXECUTABLE,
            "version": python_lock["python_version"],
        },
        "runtime_id": python_lock["runtime_id"],
        "schema_version": SCHEMA_VERSION,
        "target": python_lock["target"],
    }
    _canonical_json(root / MANIFEST_NAME, manifest)
    return manifest


def build(output: Path, repo_root: Path) -> dict:
    _assert_safe_output(output, repo_root)
    python_lock = load_python_lock(repo_root)
    wheels = load_wheel_lock(repo_root)
    cache = repo_root / "build" / "ClickTTSRuntime-cache"
    if not _inside(cache, repo_root / "build"):
        raise BuildError("download cache must remain below the project build directory")
    archive_info = python_lock["archive"]
    archive = _download(
        str(archive_info["url"]),
        cache / str(archive_info["filename"]),
        str(archive_info["sha256"]),
    )
    wheel_paths = {
        artifact.name: _download(
            artifact.url, cache / "wheels" / artifact.filename, artifact.sha256
        )
        for artifact in wheels
    }
    python_license_paths = {
        str(source["filename"]): _download(
            str(source["url"]),
            cache / "python-build-standalone-licenses" / str(source["filename"]),
            str(source["sha256"]),
        )
        for source in python_lock["license_sources"]
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(
        tempfile.mkdtemp(prefix=f".{output.name}.", dir=str(output.parent.resolve()))
    )
    try:
        extracted = staging / ".python-archive"
        _extract_tar(archive, extracted)
        source_python = extracted / "python"
        if not (source_python / "bin" / "python3.11").is_file():
            raise BuildError("locked archive has an unexpected Python layout")
        os.replace(source_python, staging / "python")
        shutil.rmtree(extracted)

        python_root = staging / "python"
        _remove_packaging_tools(python_root)
        site_packages = python_root / "lib" / "python3.11" / "site-packages"
        site_packages.mkdir(parents=True, exist_ok=True, mode=0o755)
        license_root = staging / "licenses"
        license_root.mkdir(parents=True, exist_ok=True, mode=0o755)
        _copy_runtime_licenses(
            python_root,
            license_root,
            python_license_paths,
        )
        for artifact in wheels:
            wheel = wheel_paths[artifact.name]
            _extract_wheel(wheel, site_packages)
            _copy_wheel_licenses(wheel, artifact, license_root)

        helper_source = repo_root / "tts_runtime" / "click_tts_helper.py"
        if not helper_source.is_file():
            raise BuildError(f"Click TTS helper source is missing: {helper_source}")
        helper_target = staging / HELPER_PATH
        helper_target.parent.mkdir(parents=True, mode=0o755)
        shutil.copy2(helper_source, helper_target)
        helper_target.chmod(0o644)
        shutil.copy2(
            repo_root / "tts_runtime" / "THIRD_PARTY_NOTICES.md",
            staging / "THIRD_PARTY_NOTICES.md",
        )

        _materialize_symlinks(staging)
        _normalize_permissions(staging)
        generate_sbom(staging, python_lock, wheels)
        _normalize_permissions(staging)
        manifest = generate_manifest(staging, repo_root)
        os.replace(staging, output)
        return manifest
    except BaseException:
        if staging.exists():
            shutil.rmtree(staging)
        raise


def verify_locks(repo_root: Path) -> dict:
    python_lock = load_python_lock(repo_root)
    wheels = load_wheel_lock(repo_root)
    return {
        "python": python_lock["python_version"],
        "runtime_id": python_lock["runtime_id"],
        "target": python_lock["target"],
        "wheel_count": len(wheels),
        "wheels": [f"{item.name}=={item.version}" for item in wheels],
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output",
        nargs="?",
        type=Path,
        help="fresh output directory (the ClickTTSRuntime root)",
    )
    parser.add_argument(
        "--manifest-only",
        type=Path,
        metavar="RUNTIME_ROOT",
        help="regenerate runtime-manifest.json after nested code signing",
    )
    parser.add_argument(
        "--verify-locks",
        action="store_true",
        help="validate lock schemas and exact reviewed package set without downloading",
    )
    args = parser.parse_args(argv)
    selected = sum(
        (
            args.output is not None,
            args.manifest_only is not None,
            args.verify_locks,
        )
    )
    if selected != 1:
        parser.error("choose exactly one of OUTPUT, --manifest-only, or --verify-locks")
    repo_root = _repo_root()
    try:
        if args.verify_locks:
            result = verify_locks(repo_root)
        elif args.manifest_only is not None:
            result = generate_manifest(args.manifest_only, repo_root)
        else:
            assert args.output is not None
            result = build(args.output.resolve(), repo_root)
    except (BuildError, OSError, tarfile.TarError, zipfile.BadZipFile) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
