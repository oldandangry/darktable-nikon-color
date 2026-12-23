#!/usr/bin/env python3
"""Prepare the pinned, private Windows SDK used by the 5.8.0 build."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from layout import WORK


class PreparationError(RuntimeError):
    pass


SCRIPT_DIR = Path(__file__).resolve().parent
LOCK_PATH = SCRIPT_DIR / "windows-sdk.lock.json"
PROFILE = "darktable-5.8.0-windows-x64"
DEFAULT_PREFIX = WORK / "sdk/prefix-5.8.0"
DEFAULT_CACHE = WORK / "sdk/archives"
DEFAULT_MSYS2 = WORK / "toolchain/msys64-5.8.0"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def sha512_bytes(value: bytes) -> str:
    return hashlib.sha512(value).hexdigest()


def read_lock() -> dict[str, Any]:
    try:
        lock = json.loads(LOCK_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PreparationError(f"cannot read SDK lock {LOCK_PATH}: {exc}") from exc
    if lock.get("schema_version") != 1 or lock.get("profile") != PROFILE:
        raise PreparationError("unsupported Windows SDK lock profile")
    return lock


def checked_relative(value: str) -> PurePosixPath:
    path = PurePosixPath(value.replace("\\", "/"))
    if path.is_absolute() or not path.parts or ".." in path.parts or any(":" in part for part in path.parts):
        raise PreparationError(f"unsafe SDK path in lock/manifest: {value!r}")
    return path


def check_prefix(prefix: Path, lock: dict[str, Any], msys2: Path) -> None:
    manifest_path = prefix / "SDK_MANIFEST.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PreparationError(f"cannot read {manifest_path}: {exc}") from exc
    if manifest.get("schema_version") != 1 or manifest.get("profile") != lock["profile"]:
        raise PreparationError("SDK manifest has the wrong schema or profile")
    locked_components = [(row["name"], row["version"]) for row in lock["components"]]
    manifest_components = [(row.get("name"), row.get("version"))
                           for row in manifest.get("components", [])]
    if manifest_components != locked_components:
        raise PreparationError("SDK component inventory differs from the fixed profile lock")
    records = manifest.get("files")
    if not isinstance(records, list) or not records:
        raise PreparationError("SDK manifest has no pinned file list")
    expected: set[str] = set()
    for record in records:
        relative = record.get("path")
        if not isinstance(relative, str):
            raise PreparationError("SDK manifest contains a non-string path")
        path = checked_relative(relative).as_posix()
        if path in expected:
            raise PreparationError(f"duplicate SDK manifest path: {path}")
        expected.add(path)
        target = prefix / path
        if (not target.is_file() or target.is_symlink()
                or not target.resolve(strict=True).is_relative_to(prefix.resolve(strict=True))):
            raise PreparationError(f"missing or non-regular SDK file: {path}")
        if sha256(target) != record.get("sha256"):
            raise PreparationError(f"SDK file hash mismatch: {path}")
    actual = {path.relative_to(prefix).as_posix() for path in prefix.rglob("*")
              if (not path.is_dir() or path.is_symlink()) and path != manifest_path}
    if actual != expected:
        extra = sorted(actual - expected)
        missing = sorted(expected - actual)
        raise PreparationError(f"SDK inventory differs from manifest; extra={extra[:5]}, missing={missing[:5]}")
    _validate_consumers(prefix, msys2)
    print(f"SDK verified: {len(expected)} files ({sha256(manifest_path)} manifest SHA-256)")


def _validate_consumers(prefix: Path, msys2: Path) -> None:
    bash = msys2 / "usr/bin/bash.exe"
    if not bash.is_file():
        raise PreparationError(f"MSYS2 bash not found: {bash}")
    modules = ("exiv2", "libgphoto2", "libgphoto2_port", "osmgpsmap-1.0",
               "GraphicsMagick", "lua5.4", "libjxl", "libsecret-1")
    query = " ".join(shlex.quote(module) for module in modules)
    command = ("source /etc/profile; export PATH=/ucrt64/bin:/usr/bin:$PATH; "
               "export PKG_CONFIG_PATH=" + shlex.quote(win_path(prefix / "lib/pkgconfig"))
               + "; set -e; for module in " + query + "; do "
               "pkgconf --modversion \"$module\" >/dev/null; "
               "pkgconf --cflags --libs \"$module\" >/dev/null; "
               "pkgconf --static --cflags --libs \"$module\" >/dev/null; done")
    run([str(bash), "-lc", command])

    avif_config = prefix / "lib/cmake/libavif/libavif-config.cmake"
    avif_release = prefix / "lib/cmake/libavif/libavif-shared-targets-release.cmake"
    if not avif_config.is_file() or not avif_release.is_file():
        raise PreparationError("SDK lacks the CMake config used for libavif")
    release = avif_release.read_text(encoding="utf-8")
    for relative in ("lib/libavif.dll.a", "bin/libavif-16.dll"):
        if relative not in release or not (prefix / relative).is_file():
            raise PreparationError(f"libavif imported target does not resolve {relative}")

    jxl_files = ("include/jxl/decode.h", "lib/libjxl.dll.a", "lib/libjxl_threads.dll.a")
    if any(not (prefix / relative).is_file() for relative in jxl_files):
        raise PreparationError("SDK lacks the JXL headers or import libraries used by FindJXL")
    openjpeg_config = prefix / "lib/cmake/openjpeg-2.5/OpenJPEGConfig.cmake"
    openjpeg_targets = prefix / "lib/cmake/openjpeg-2.5/OpenJPEGTargets-release.cmake"
    if not openjpeg_config.is_file() or not openjpeg_targets.is_file():
        raise PreparationError("SDK lacks the OpenJPEG CMake package used by darktable")
    openjpeg_release = openjpeg_targets.read_text(encoding="utf-8")
    referenced = re.findall(r"\$\{_IMPORT_PREFIX\}/([^\"\s)]+)", openjpeg_release)
    if not referenced:
        raise PreparationError("OpenJPEG CMake targets contain no package paths")
    for relative in referenced:
        if not (prefix / checked_relative(relative)).is_file():
            raise PreparationError(f"OpenJPEG imported target path is absent: {relative}")
    icu_files = ("include/unicode/utypes.h", "lib/libicuin.dll.a", "lib/libicuuc.dll.a",
                 "lib/libicudt.dll.a")
    if any(not (prefix / relative).is_file() for relative in icu_files):
        raise PreparationError("SDK lacks ICU headers or component import libraries")
    if not (prefix / "lib/libsecret-1.dll.a").is_file():
        raise PreparationError("SDK lacks the libsecret import library")
    opencv_files = ["lib/cmake/opencv5/OpenCVConfig.cmake", "include/opencv5/opencv2/core.hpp",
                    *(f"lib/libopencv_{module}.dll.a"
                      for module in ("core", "imgproc", "features", "flann", "geometry"))]
    if any(not (prefix / relative).is_file() for relative in opencv_files):
        raise PreparationError("SDK lacks the OpenCV config, headers or import libraries darktable links")


def win_path(path: Path) -> str:
    text = str(path.resolve()).replace("\\", "/")
    if text.startswith("/mnt/") and len(text) > 6 and text[6] == "/":
        return text[5].upper() + ":" + text[6:]
    return text


def msys_path(path: Path) -> str:
    text = win_path(path)
    if len(text) > 3 and text[1:3] == ":/" and text[0].isalpha():
        return "/" + text[0].lower() + text[2:]
    return text


def run(args: list[str], *, cwd: Path | None = None) -> str:
    result = subprocess.run(args, cwd=cwd, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, check=False)
    if result.returncode:
        raise PreparationError(f"command failed ({result.returncode}): {' '.join(args)}\n{result.stdout}")
    return result.stdout


def msys_run(msys2: Path, command: str) -> str:
    bash = msys2 / "usr/bin/bash.exe"
    if not bash.is_file():
        raise PreparationError(f"MSYS2 bash not found: {bash}")
    return run([str(bash), "-lc", "source /etc/profile; export PATH=/ucrt64/bin:/usr/bin:$PATH; " + command])


def fetch(url: str, target: Path, expected_hash: str) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if sha256(target) != expected_hash:
            raise PreparationError(f"cached artifact hash mismatch: {target}")
        return target
    temporary = target.with_name(target.name + ".download")
    digest = hashlib.sha256()
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "Nikon-darktable-sdk-prep/1"})
        with urllib.request.urlopen(request, timeout=60) as response, temporary.open("wb") as output:
            while block := response.read(1024 * 1024):
                digest.update(block)
                output.write(block)
        if digest.hexdigest() != expected_hash:
            raise PreparationError(f"download hash mismatch for {url}: {digest.hexdigest()}")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return target


def verified_tar_names(tar: Path, msys2: Path) -> list[str]:
    names = msys_run(msys2, "tar -tf " + shlex.quote(msys_path(tar))).splitlines()
    for name in names:
        normalized = name.replace("\\", "/").rstrip("/")
        if not normalized:
            continue
        parsed = PurePosixPath(normalized)
        if parsed.is_absolute() or ".." in parsed.parts:
            raise PreparationError(f"unsafe path in pinned package archive: {name!r}")
        if parsed.parts[0] not in ("ucrt64", ".PKGINFO", ".BUILDINFO", ".MTREE"):
            raise PreparationError(f"unexpected package archive root: {name!r}")
    if not any(name.replace("\\", "/").startswith("ucrt64/") for name in names):
        raise PreparationError(f"no ucrt64 package tree in {tar.name}")
    return names


def merge_tree(source: Path, destination: Path, *, exclude: set[str] = frozenset()) -> None:
    for item in sorted(source.rglob("*")):
        if item.is_dir() and not item.is_symlink():
            continue
        relative = item.relative_to(source).as_posix()
        if relative in exclude:
            continue
        resolved = item.resolve(strict=True)
        if not resolved.is_relative_to(source.resolve()):
            raise PreparationError(f"package symlink escapes extraction root: {relative}")
        if not resolved.is_file():
            continue
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if sha256(target) != sha256(resolved):
                raise PreparationError(f"SDK package collision with different bytes: {relative}")
        else:
            shutil.copyfile(resolved, target)


def extract_package(archive: Path, msys2: Path, destination: Path,
                    excludes: set[str]) -> None:
    verified_tar_names(archive, msys2)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".darktable-sdk-package-", dir=destination.parent) as temp:
        extracted = Path(temp)
        command = ("tar -xf " + shlex.quote(msys_path(archive)) + " -C "
                   + shlex.quote(msys_path(extracted)))
        msys_run(msys2, command)
        tree = extracted / "ucrt64"
        if not tree.is_dir():
            raise PreparationError(f"package did not extract ucrt64/: {archive.name}")
        merge_tree(tree, destination, exclude=excludes)


def extract_exiv2_source(archive: Path, target: Path) -> Path:
    with tarfile.open(archive, "r:gz") as source:
        members = source.getmembers()
        for member in members:
            checked_relative(member.name)
            if member.issym() or member.islnk():
                link = PurePosixPath(member.linkname)
                if link.is_absolute() or ".." in link.parts:
                    raise PreparationError(f"unsafe source archive link: {member.name}")
            source.extract(member, target, filter="data")
    roots = [path for path in target.iterdir() if path.is_dir()]
    if len(roots) != 1:
        raise PreparationError("unexpected Exiv2 source archive layout")
    return roots[0]


def build_exiv2(package: dict[str, Any], archive: Path, msys2: Path,
                destination: Path, work: Path) -> None:
    bash = msys2 / "usr/bin/bash.exe"
    if not bash.is_file():
        raise PreparationError(f"MSYS2 bash not found: {bash}")
    source = extract_exiv2_source(archive, work / "exiv2-source")
    build = work / "exiv2-build"
    install = work / "exiv2-install"
    options = package.get("build_options")
    install_paths = package.get("install_paths")
    if not isinstance(options, dict) or not isinstance(install_paths, list) or not install_paths:
        raise PreparationError("Exiv2 build/install options are missing from the fixed lock")
    configure = ["cmake", "-S", win_path(source), "-B", win_path(build), "-G", "Ninja",
                 "-DCMAKE_BUILD_TYPE=Release", "-DCMAKE_INSTALL_PREFIX=" + win_path(install)]
    configure.extend(f"-D{name}={value}" for name, value in options.items())
    command = ("source /etc/profile; export PATH=/ucrt64/bin:/usr/bin:$PATH "
               "CC=/ucrt64/bin/gcc CXX=/ucrt64/bin/g++; "
               + shlex.join(configure)
               + " && cmake --build " + shlex.quote(win_path(build)) + " --parallel 4"
               + " && cmake --install " + shlex.quote(win_path(build)))
    output = run([str(bash), "-lc", command])
    (work / "exiv2-build.log").write_text(output, encoding="utf-8")
    for relative in install_paths:
        source_path = install / relative
        if not source_path.exists():
            raise PreparationError(f"Exiv2 install did not produce {relative}")
        if source_path.is_dir():
            merge_tree(source_path, destination / relative)
        else:
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source_path, target)


def extract_onnx(archive: Path, package: dict[str, Any], destination: Path) -> None:
    prefixes = package["zip_prefixes"]
    included = set(package["include"])
    with zipfile.ZipFile(archive) as source:
        for info in source.infolist():
            name = info.filename
            relative: str | None = None
            for prefix in prefixes:
                if name.startswith(prefix):
                    tail = name[len(prefix):]
                    if prefix.endswith("include/"):
                        relative = "include/" + tail
                    elif tail in included:
                        relative = ("lib/" if tail.endswith(".lib") else "bin/") + tail
                    break
            if relative is None or info.is_dir():
                continue
            path = checked_relative(name)
            if path.as_posix() != name:
                raise PreparationError(f"unsafe ONNX archive path: {name}")
            target = destination / checked_relative(relative)
            target.parent.mkdir(parents=True, exist_ok=True)
            data = source.read(info)
            if target.exists() and target.read_bytes() != data:
                raise PreparationError(f"ONNX package collision: {relative}")
            target.write_bytes(data)
    for name in included:
        if not (destination / "bin" / name).is_file() and name.endswith(".dll"):
            raise PreparationError(f"ONNX archive lacks {name}")


def rewrite_pc_files(prefix: Path) -> None:
    for path in sorted((prefix / "lib/pkgconfig").glob("*.pc")):
        text = path.read_text(encoding="utf-8")
        text, count = re.subn(r"(?m)^prefix\s*=\s*.*$", "prefix=${pcfiledir}/../..", text, count=1)
        if count != 1:
            raise PreparationError(f"pkg-config file has no prefix assignment: {path.name}")
        path.write_text(text, encoding="utf-8", newline="\n")


def write_manifest(prefix: Path, lock: dict[str, Any]) -> None:
    files = []
    for path in sorted(prefix.rglob("*")):
        if path.is_file() and path.name != "SDK_MANIFEST.json":
            files.append({"path": path.relative_to(prefix).as_posix(), "sha256": sha256(path)})
    manifest = {"schema_version": 1, "profile": lock["profile"],
                "components": lock["components"], "files": files}
    (prefix / "SDK_MANIFEST.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")


def prepare(args: argparse.Namespace, lock: dict[str, Any]) -> None:
    prefix: Path = args.prefix.resolve()
    cache: Path = args.cache_dir.resolve()
    msys2: Path = args.msys2_root.resolve()
    if prefix.exists() and any(prefix.iterdir()):
        raise PreparationError(f"refusing nonempty SDK destination: {prefix}; use --check to verify it")
    if prefix == cache or prefix in cache.parents or cache in prefix.parents:
        raise PreparationError("SDK destination and download cache may not overlap")
    if msys2 == prefix or msys2 in prefix.parents or msys2 == cache or msys2 in cache.parents:
        raise PreparationError("SDK destination/cache must remain outside the MSYS2 toolchain")
    cache.mkdir(parents=True, exist_ok=True)
    if not (msys2 / "usr/bin/bash.exe").is_file():
        raise PreparationError(f"MSYS2 bash not found: {msys2 / 'usr/bin/bash.exe'}")
    prefix.parent.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix=".darktable-sdk-build-", dir=prefix.parent))
    staging = temp / "prefix"
    staging.mkdir()
    try:
        for package in lock["packages"]:
            filename = Path(package["url"].split("?", 1)[0]).name
            archive = fetch(package["url"], cache / filename, package["sha256"])
            if package.get("signature_url"):
                sig = fetch(package["signature_url"], cache / (filename + ".sig"), package["signature_sha256"])
                if args.keyring:
                    gpgv = msys2 / "usr/bin/gpgv.exe"
                    # MSYS2 gpgv reads "C:/..." as a key resource URL; give it MSYS paths.
                    run([str(gpgv), "--keyring", msys_path(args.keyring.resolve()), msys_path(sig),
                         msys_path(archive)])
            if package["name"] == "exiv2-source":
                build_exiv2(package, archive, msys2, staging, temp)
            elif package["name"] == "onnxruntime-directml":
                if sha512_bytes(archive.read_bytes()) != package["sha512"]:
                    raise PreparationError("ONNX Runtime NuGet SHA-512 mismatch")
                extract_onnx(archive, package, staging)
            else:
                extract_package(archive, msys2, staging, set(package.get("exclude", [])))
        rewrite_pc_files(staging)
        write_manifest(staging, lock)
        check_prefix(staging, lock, msys2)
        if prefix.exists():
            prefix.rmdir()
        staging.replace(prefix)
    finally:
        shutil.rmtree(temp, ignore_errors=True)
    print(f"Prepared private SDK: {prefix}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, default=DEFAULT_PREFIX,
                        help="output SDK prefix (must be absent or empty)")
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE,
                        help="pinned source/package cache")
    parser.add_argument("--msys2-root", type=Path, default=DEFAULT_MSYS2,
                        help="existing MSYS2 UCRT64 toolchain; never modified")
    parser.add_argument("--keyring", type=Path,
                        help="optional MSYS2 public keyring for gpgv package signature checks")
    parser.add_argument("--check", action="store_true", help="read-only verification of an existing SDK")
    args = parser.parse_args()
    try:
        lock = read_lock()
        if args.check:
            check_prefix(args.prefix.resolve(), lock, args.msys2_root.resolve())
        else:
            prepare(args, lock)
        return 0
    except (PreparationError, OSError, subprocess.SubprocessError, tarfile.TarError,
            zipfile.BadZipFile, urllib.error.URLError) as exc:
        print(f"prepare_windows_sdk: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
