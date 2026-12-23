#!/usr/bin/env python3
"""Build and stage only the promoted colorin/core-library pair."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
from typing import Any

from layout import ROOT, WORK
from prepare import PreparationError, prepare, sha256


WINDOWS_PROFILE = "darktable-5.8.0-windows-x64"


class BuildError(RuntimeError):
    pass


def _run(args: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    proc = subprocess.Popen(args, cwd=cwd, env=env, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, bufsize=1)
    captured: list[str] = []
    assert proc.stdout is not None
    for line in proc.stdout:
        captured.append(line)
        sys.stdout.write(line)
        sys.stdout.flush()
    returncode = proc.wait()
    output = "".join(captured)
    if returncode:
        raise BuildError(f"command failed ({returncode}): {' '.join(args)}\n{output[-12000:]}")
    return output


def _cache(path: Path) -> dict[str, str]:
    cache = path / "CMakeCache.txt"
    if not cache.is_file():
        return {}
    result: dict[str, str] = {}
    for line in cache.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("//") or line.startswith("#") or ":" not in line or "=" not in line:
            continue
        lhs, value = line.split("=", 1)
        key = lhs.split(":", 1)[0]
        result[key] = value
    return result


def _same_path(left: str, right: Path, windows: bool) -> bool:
    if windows:
        normalize = lambda value: value.replace("\\", "/").rstrip("/").casefold()
        return normalize(left) == normalize(str(right).replace("\\", "/"))
    return Path(left).resolve() == right.resolve()


def _paths_overlap(left: Path, right: Path) -> bool:
    return left == right or left in right.parents or right in left.parents


def _msys_path(root: Path, value: Path) -> str:
    text = str(value.resolve()).replace("\\", "/")
    # cygpath inside MSYS treats WSL's /mnt/c prefix as a path below its own root.
    # Convert this common mounted-drive form directly to the equivalent Win32 path.
    if len(text) >= 7 and text.startswith("/mnt/") and text[6] == "/":
        return text[5].upper() + ":" + text[6:]
    cygpath = root / "usr/bin/cygpath.exe"
    if cygpath.exists():
        out = _run([str(cygpath), "-m", str(value)]).strip()
        return out
    # C:/... paths are accepted by MSYS2 CMake when cygpath is unavailable.
    return text


def _msys_run(root: Path, command: str) -> str:
    bash = root / "usr/bin/bash.exe"
    if not bash.is_file():
        raise BuildError(f"MSYS2 bash not found: {bash}")
    env = os.environ.copy()
    env["MSYSTEM"] = "UCRT64"
    env["CC"] = "/ucrt64/bin/gcc"
    env["CXX"] = "/ucrt64/bin/g++"
    return _run([str(bash), "-lc", "source /etc/profile; export PATH=/ucrt64/bin:/usr/bin:$PATH; " + command], env=env)


def _configure_linux(source: Path, build: Path, opencl: bool) -> None:
    env = os.environ.copy()
    env["CC"] = "/usr/bin/gcc"
    env["CXX"] = "/usr/bin/g++"
    _run(["cmake", "-S", str(source), "-B", str(build), "-G", "Ninja",
          "-DCMAKE_BUILD_TYPE=Release", f"-DUSE_OPENCL={'ON' if opencl else 'OFF'}", "-DUSE_LUA=OFF",
          "-DUSE_GMIC=OFF", "-DUSE_IMAGEMAGICK=OFF", "-DBUILD_PRINT=OFF",
          "-DBUILD_TESTING=OFF", "-DBUILD_DOCS=OFF"], env=env)


def _windows_sdk(prefix: Path, lock_path: Path | None = None) -> dict[str, Any]:
    """Admit the isolated SDK used to retain the official 5.8.0 host ABI."""
    prefix = prefix.resolve(strict=True)
    manifest_path = prefix / "SDK_MANIFEST.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BuildError(f"cannot read Windows SDK manifest {manifest_path}: {exc}") from exc
    if manifest.get("schema_version") != 1 or manifest.get("profile") != WINDOWS_PROFILE:
        raise BuildError("unsupported Windows SDK profile")
    lock_path = lock_path or Path(__file__).with_name("windows-sdk.lock.json")
    try:
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BuildError(f"cannot read fixed Windows SDK lock {lock_path}: {exc}") from exc
    inventory = lambda rows: [(item.get("name"), item.get("version")) for item in rows]
    if (lock.get("schema_version") != 1 or lock.get("profile") != manifest["profile"]
            or inventory(manifest.get("components", [])) != inventory(lock.get("components", []))):
        raise BuildError("Windows SDK component inventory differs from the fixed profile lock")
    records = manifest.get("files")
    if not isinstance(records, list) or not records:
        raise BuildError("Windows SDK manifest must identify its files")
    seen = set()
    for item in records:
        relative = item.get("path")
        if not isinstance(relative, str) or "\\" in relative:
            raise BuildError("SDK paths must be relative POSIX paths")
        path = Path(relative)
        if path.is_absolute() or ".." in path.parts or not path.parts or relative in seen:
            raise BuildError(f"unsafe or duplicate SDK path: {relative!r}")
        target = (prefix / path).resolve(strict=True)
        if not target.is_relative_to(prefix) or not target.is_file():
            raise BuildError(f"SDK file escapes its prefix: {relative}")
        if sha256(target) != item.get("sha256"):
            raise BuildError(f"SDK file SHA-256 mismatch: {relative}")
        seen.add(relative)
    required = {"include/exiv2/exiv2.hpp", "lib/libexiv2.dll.a",
                "lib/pkgconfig/exiv2.pc", "lib/cmake/OpenEXR/OpenEXRConfig.cmake"}
    if not required.issubset(seen):
        raise BuildError("Windows SDK lacks required Exiv2/OpenEXR development files")
    actual = {path.relative_to(prefix).as_posix() for path in prefix.rglob("*")
              if path.is_file() and path != manifest_path}
    if actual != seen:
        raise BuildError("Windows SDK contains unaccounted or missing files")
    return {"prefix": str(prefix), "manifest_sha256": sha256(manifest_path),
            "lock_sha256": sha256(lock_path),
            "profile": manifest["profile"], "components": manifest.get("components", [])}


def _check_toolchain(installed: str, lock_path: Path | None = None) -> int:
    """Compare `pacman -Q` of the MSYS2 toolchain with the packages the profile was locked against."""
    lock_path = lock_path or Path(__file__).with_name("windows-sdk.lock.json")
    locked = json.loads(lock_path.read_text(encoding="utf-8")).get("toolchain")
    if not isinstance(locked, dict) or not locked:
        raise BuildError("the Windows SDK lock names no toolchain packages")
    rows = dict(line.split(" ", 1) for line in installed.splitlines()
                if line.startswith("mingw-w64-ucrt-x86_64-") and " " in line)
    different = sorted(f"{name} {rows.get(name, 'absent')} (locked {locked.get(name, 'absent')})"
                       for name in rows.keys() | locked.keys() if rows.get(name) != locked.get(name))
    if different:
        raise BuildError("the MSYS2 toolchain differs from the lock: " + ", ".join(different[:8]))
    return len(locked)


def _reproducible_flags(paths: dict[str, str]) -> list[str]:
    """Keep local paths and the link time out of the pair, so that a rebuild can be compared by hash.

    GCC compares these prefixes without regard to case or slash direction on Windows. The last
    matching map wins, so a directory inside another one must follow it."""
    # objcopy, which splits off the debug file, writes the link time back unless SOURCE_DATE_EPOCH is
    # set; build() sets it to the source commit's date.
    maps = " ".join(f"-ffile-prefix-map={path}={name}" for name, path in paths.items())
    if any(character.isspace() for path in paths.values() for character in path):
        raise BuildError("the Windows source, build, SDK and toolchain paths must not contain spaces")
    return [f"-DCMAKE_C_FLAGS={maps}", f"-DCMAKE_CXX_FLAGS={maps}",
            *(f"-DCMAKE_{kind}_LINKER_FLAGS=-Wl,--no-insert-timestamp" for kind in ("SHARED", "MODULE", "EXE"))]


def _configure_msys2(source: Path, build: Path, root: Path, opencl: bool,
                     sdk_prefix: Path | None = None) -> None:
    src_arg = _msys_path(root, source)
    build_arg = _msys_path(root, build)
    command = ("cmake -S " + shlex.quote(src_arg) + " -B " + shlex.quote(build_arg)
               + " -G Ninja -DCMAKE_BUILD_TYPE=Release -DUSE_OPENCL="
               + ("ON" if opencl else "OFF") + (" -DUSE_LUA=ON" if sdk_prefix else " -DUSE_LUA=OFF")
               + " -DUSE_GMIC=OFF -DUSE_IMAGEMAGICK=OFF -DBUILD_PRINT=" + ("ON" if sdk_prefix else "OFF")
               + " -DBUILD_TESTING=OFF -DBUILD_DOCS=OFF")
    if sdk_prefix:
        prefix = _msys_path(root, sdk_prefix)
        flags = _reproducible_flags({"/msys64": _msys_path(root, root), "/sdk": prefix,
                                     "/darktable/source": src_arg, "/darktable/build": build_arg})
        # BINARY_PACKAGE_BUILD is the package's own setting: without it the pair is compiled with
        # -march=native and runs only on processors like the one it was built on.
        command += " -DBINARY_PACKAGE_BUILD=ON " + shlex.join(flags)
        command += (" -DCMAKE_PREFIX_PATH=" + shlex.quote(prefix)
                    + " -DExiv2_INCLUDE_DIR=" + shlex.quote(prefix + "/include")
                    + " -DExiv2_LIBRARY=" + shlex.quote(prefix + "/lib/libexiv2.dll.a")
                    + " -DOpenEXR_DIR=" + shlex.quote(prefix + "/lib/cmake/OpenEXR")
                    + " -DImath_DIR=" + shlex.quote(prefix + "/lib/cmake/Imath")
                    + " -DDONT_USE_INTERNAL_LUA=ON -DUSE_OPENEXR=ON -DUSE_AVIF=ON -DUSE_HEIF=ON"
                    + " -DUSE_AI=ON -DUSE_CAMERA_SUPPORT=ON -DUSE_MAP=ON -DONNXRUNTIME_OFFLINE=ON"
                    + " -DOpenCV_DIR=" + shlex.quote(prefix + "/lib/cmake/opencv5")
                    + " -DUSE_OPENCV=ON -DUSE_MCP=ON"
                    + " -DUSE_JXL=ON -DUSE_OPENJPEG=ON -DUSE_ICU=ON -DUSE_LIBSECRET=ON"
                    + " -D_ORT_DLL=" + shlex.quote(prefix + "/bin/onnxruntime.dll"))
        command = ("export PKG_CONFIG_PATH=" + shlex.quote(prefix + "/lib/pkgconfig")
                   + "; " + command)
    _msys_run(root, command)


def _compiler_identity(value: str, windows: bool, root: Path | None) -> str:
    if not value:
        raise BuildError("configured CMAKE_C_COMPILER is missing")
    if windows and root:
        version = _msys_run(root, shlex.quote(value) + " --version")
    else:
        version = _run([value, "--version"])
    return version.splitlines()[0].strip() if version.splitlines() else value


def _embedded_darktable_version(build_dir: Path, windows: bool) -> str:
    generated = build_dir / "bin/version_gen.c"
    if not generated.is_file():
        raise BuildError(f"version source was not generated: {generated}")
    match = re.search(rb'darktable_package_version\[\]\s*=\s*"([^"\r\n]+)"', generated.read_bytes())
    if not match:
        raise BuildError(f"cannot read darktable_package_version from {generated}")
    expected = match.group(1).decode("ascii")
    core_name = "libdarktable.dll" if windows else "libdarktable.so"
    candidates = sorted(path for path in build_dir.rglob(core_name)
                        if path.is_file() and "CMakeFiles" not in path.parts and "_deps" not in path.parts)
    if len(candidates) != 1:
        raise BuildError(f"expected one linked {core_name} under {build_dir}, found {len(candidates)}")
    core = candidates[0]
    if expected.encode("ascii") not in core.read_bytes():
        objects = sorted(path for path in build_dir.rglob("version_gen.c.*")
                         if path.is_file() and path.suffix.lower() in (".obj", ".o")
                         and "lib_darktable.dir" in path.parts)
        if len(objects) != 1:
            raise BuildError(f"core version is stale and expected one version_gen object, found {len(objects)}")
        print(f"Core library lacks generated version {expected}; rebuilding its version object and link output.")
        objects[0].unlink()
        core.unlink()
        return expected
    return expected


def _verify_embedded_version(build_dir: Path, windows: bool, expected: str) -> None:
    core_name = "libdarktable.dll" if windows else "libdarktable.so"
    candidates = sorted(path for path in build_dir.rglob(core_name)
                        if path.is_file() and "CMakeFiles" not in path.parts and "_deps" not in path.parts)
    if len(candidates) != 1 or expected.encode("ascii") not in candidates[0].read_bytes():
        raise BuildError(f"linked core does not contain generated darktable version {expected}")


def _public_record(build_record: dict[str, Any]) -> dict[str, Any]:
    """The build record without this computer's folders, for the manifest that goes with the pair."""
    record = {key: value for key, value in build_record.items() if key not in ("source", "build_directory")}
    if "windows_sdk" in record:
        record["windows_sdk"] = {key: value for key, value in record["windows_sdk"].items() if key != "prefix"}
    return record


def _write_receipt(source: Path, receipt: dict[str, Any]) -> None:
    path = source / ".nikon-promotion-receipt.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BuildError(f"cannot update preparation receipt {path}: {exc}") from exc
    data["build"] = receipt
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def build(source: Path, build_dir: Path, stage: Path, toolchain: str,
          msys2_root: Path | None, manifest_path: Path, opencl: bool | None,
          sdk_prefix: Path | None = None, jobs: int = 4) -> dict[str, Any]:
    source, build_dir, stage = source.resolve(strict=True), build_dir.resolve(), stage.resolve()
    for left_name, left, right_name, right in (
        ("source", source, "build", build_dir),
        ("source", source, "stage", stage),
        ("build", build_dir, "stage", stage),
    ):
        if _paths_overlap(left, right):
            raise BuildError(f"{left_name} and {right_name} paths must be separate and non-nested: {left}, {right}")
    if stage.exists() and any(stage.iterdir()):
        raise BuildError(f"stage directory must be empty: {stage}")
    manifest, project_root = __import__("prepare").load_manifest(manifest_path)
    if toolchain not in ("linux", "msys2"):
        raise BuildError("toolchain must be linux or msys2")
    windows = toolchain == "msys2"
    sdk_record = None
    if sdk_prefix:
        if not windows:
            raise BuildError("--sdk-prefix applies only to native MSYS2 Windows builds")
        sdk_prefix = sdk_prefix.resolve(strict=True)
        if any(_paths_overlap(sdk_prefix, other) for other in (source, build_dir, stage)):
            raise BuildError("SDK, source, build and stage paths must be separate and non-nested")
        sdk_record = _windows_sdk(sdk_prefix)
    if opencl is None:
        opencl = windows
    if sdk_prefix and not opencl:
        raise BuildError("the official Windows profile requires OpenCL-enabled host ABI")
    if windows and msys2_root is None:
        raise BuildError("--msys2-root is required with --toolchain msys2")
    if windows:
        msys2_root = msys2_root.resolve(strict=True)
    if sdk_record:
        sdk_record["toolchain_packages"] = _check_toolchain(
            _msys_run(msys2_root, "pacman -Q | grep ^mingw-w64-ucrt"))

    # Enforce the tracked source identity before invoking CMake.
    prepare(source, manifest_path)
    build_dir.mkdir(parents=True, exist_ok=True)
    cache = _cache(build_dir)
    if not cache:
        if windows:
            _configure_msys2(source, build_dir, msys2_root, opencl, sdk_prefix)
        else:
            _configure_linux(source, build_dir, opencl)
        cache = _cache(build_dir)
    if not cache:
        raise BuildError(f"CMake did not create {build_dir / 'CMakeCache.txt'}")

    home = cache.get("CMAKE_HOME_DIRECTORY", "")
    expected_home = Path(_msys_path(msys2_root, source)) if windows else source
    if not _same_path(home, expected_home, windows):
        raise BuildError(f"build tree points at {home!r}, expected {source}")
    if cache.get("CMAKE_GENERATOR") != "Ninja":
        raise BuildError("build tree must use the pinned Ninja generator")
    if cache.get("CMAKE_BUILD_TYPE", "").casefold() != "release":
        raise BuildError("build tree must use CMAKE_BUILD_TYPE=Release")
    options = {"USE_LUA": "ON" if sdk_prefix else "OFF", "BUILD_PRINT": "ON" if sdk_prefix else "OFF",
               "USE_GMIC": "OFF", "USE_IMAGEMAGICK": "OFF",
               "BUILD_TESTING": "OFF", "BUILD_DOCS": "OFF"}
    if sdk_prefix:
        options.update({"BINARY_PACKAGE_BUILD": "ON", "USE_OPENCV": "ON", "USE_MCP": "ON"})
    wrong = []
    for key, value in options.items():
        allowed = ("ON", "TRUE", "1") if value == "ON" else ("OFF", "FALSE", "0")
        if cache.get(key, "").upper() not in allowed:
            wrong.append(f"{key}={cache.get(key, '<unset>')}")
    if wrong:
        raise BuildError("build tree has non-admitted options: " + ", ".join(wrong))
    if sdk_prefix:
        prefix = _msys_path(msys2_root, sdk_prefix)
        for key in ("Exiv2_INCLUDE_DIR", "Exiv2_LIBRARY", "OpenEXR_DIR", "Imath_DIR", "libavif_DIR",
                    "OpenCV_DIR"):
            value = cache.get(key, "").replace("\\", "/").casefold()
            if not value.startswith(prefix.casefold().rstrip("/") + "/"):
                raise BuildError(f"{key} is outside the admitted SDK: {cache.get(key)!r}")
        heif_config = cache.get("libheif_DIR", "").replace("\\", "/").casefold()
        if not heif_config.startswith(prefix.casefold().rstrip("/") + "/"):
            for key in ("libheif_INCLUDE_DIR", "libheif_LIBRARY"):
                if not cache.get(key, "").replace("\\", "/").casefold().startswith(prefix.casefold() + "/"):
                    raise BuildError(f"{key} is outside the admitted SDK: {cache.get(key)!r}")
        if cache.get("Exiv2_PKGCONF_VERSION") != "0.27.7":
            raise BuildError("the official Windows profile requires Exiv2 0.27.7 headers and API")
        if (cache.get("Lua54_FOUND", "").upper() not in ("ON", "TRUE", "1")
                or cache.get("Lua54_VERSION") != "5.4.9"):
            raise BuildError("the official Windows profile requires its external Lua 5.4.9 SDK")
        for key in ("Lua54_INCLUDEDIR", "Lua54_LIBDIR"):
            value = cache.get(key, "").replace("\\", "/").casefold()
            if not value.startswith(prefix.casefold().rstrip("/") + "/"):
                raise BuildError(f"{key} is outside the admitted SDK: {cache.get(key)!r}")
        for key in ("Gphoto2_INCLUDE_DIR", "Gphoto2_LIBRARY", "Gphoto2_PORT_LIBRARY",
                    "_ORT_HEADER", "_ORT_LIBRARY"):
            value = cache.get(key, "").replace("\\", "/").casefold()
            if not value.startswith(prefix.casefold().rstrip("/") + "/"):
                raise BuildError(f"{key} is outside the admitted SDK: {cache.get(key)!r}")
        for key in ("USE_AI", "USE_CAMERA_SUPPORT", "USE_MAP", "OSMGpsMap_FOUND"):
            if cache.get(key, "").upper() not in ("ON", "TRUE", "1"):
                raise BuildError(f"official host capability is missing: {key}={cache.get(key)!r}")
        database = json.loads((build_dir / "compile_commands.json").read_text(encoding="utf-8"))
        module_command = next((item.get("command", "") for item in database
                               if item["file"].replace("\\", "/").endswith("introspection_colorin.c")), "")
        definitions = set(re.findall(r"(?:^|\s)-D([A-Za-z_][A-Za-z_0-9]*)", module_command))
        required_definitions = {
            "HAVE_AI", "HAVE_GPHOTO2", "HAVE_GRAPHICSMAGICK", "HAVE_ICU", "HAVE_LIBAVIF",
            "HAVE_LIBHEIF", "HAVE_LIBJXL", "HAVE_LIBSECRET", "HAVE_MAP", "HAVE_OPENCL",
            "HAVE_OPENCV", "HAVE_OPENEXR", "HAVE_OPENJPEG", "HAVE_PRINT", "USE_LUA",
        }
        if not required_definitions.issubset(definitions):
            raise BuildError("official host compile capabilities are missing: "
                             + ", ".join(sorted(required_definitions - definitions)))
        if any("-march=" in item.get("command", "") for item in database):
            raise BuildError("the build targets a particular processor instead of the package's generic one")
    c_compiler = cache.get("CMAKE_C_COMPILER", "")
    cxx_compiler = cache.get("CMAKE_CXX_COMPILER", "")
    if windows:
        compiler_root = _msys_path(msys2_root, msys2_root / "ucrt64/bin").replace("\\", "/").casefold()
        for compiler in (c_compiler, cxx_compiler):
            normalized = compiler.replace("\\", "/").casefold()
            if not normalized.startswith(compiler_root + "/"):
                raise BuildError(f"compiler is outside the pinned MSYS2 UCRT64 toolchain: {compiler}")
    else:
        if Path(c_compiler).resolve() != Path("/usr/bin/gcc").resolve():
            raise BuildError(f"Linux C compiler is not /usr/bin/gcc: {c_compiler}")
        if Path(cxx_compiler).resolve() != Path("/usr/bin/g++").resolve():
            raise BuildError(f"Linux C++ compiler is not /usr/bin/g++: {cxx_compiler}")

    requested_opencl = "ON" if opencl else "OFF"
    cached_opencl = cache.get("USE_OPENCL", "").upper()
    if cached_opencl not in ("ON", "OFF", "TRUE", "FALSE", "1", "0"):
        raise BuildError(f"build tree has no explicit admitted USE_OPENCL option: {cached_opencl!r}")
    if (cached_opencl in ("ON", "TRUE", "1")) != opencl:
        # Source, generator, build mode, compiler and every other option have already
        # been checked above. This is the only admitted in-place reconfiguration.
        before_reconfigure = cache.copy()
        if windows:
            _configure_msys2(source, build_dir, msys2_root, opencl, sdk_prefix)
        else:
            _configure_linux(source, build_dir, opencl)
        cache = _cache(build_dir)
        if cache.get("USE_OPENCL", "").upper() != requested_opencl:
            raise BuildError("CMake did not adopt the requested USE_OPENCL setting")
        stable_keys = ["CMAKE_GENERATOR", "CMAKE_BUILD_TYPE", "CMAKE_C_COMPILER", "CMAKE_CXX_COMPILER",
                       *options.keys()]
        if any(cache.get(key) != before_reconfigure.get(key) for key in stable_keys):
            raise BuildError("CMake changed a non-OpenCL build setting during the admitted reconfigure")
        if not _same_path(cache.get("CMAKE_HOME_DIRECTORY", ""), expected_home, windows):
            raise BuildError("source home changed while reconfiguring the OpenCL setting")

    if windows:
        epoch = _run(["git", "-C", str(source), "log", "-1", "--format=%ct"]).strip()
        compile_pair = (f"export SOURCE_DATE_EPOCH={int(epoch)}; cmake --build "
                        + shlex.quote(_msys_path(msys2_root, build_dir))
                        + " --parallel " + str(jobs) + " --target colorin lib_darktable")
        _msys_run(msys2_root, compile_pair)
        darktable_version = _embedded_darktable_version(build_dir, windows)
        if not any(darktable_version.encode("ascii") in path.read_bytes() for path in build_dir.rglob("libdarktable.dll") if path.is_file()):
            _msys_run(msys2_root, compile_pair)
            _verify_embedded_version(build_dir, windows, darktable_version)
        # Query tool versions in the same pinned MSYS2 environment.
        cmake_version = _msys_run(msys2_root, "cmake --version").splitlines()[0]
        ninja_version = _msys_run(msys2_root, "ninja --version").splitlines()[0]
        compiler = _compiler_identity(cache.get("CMAKE_C_COMPILER", ""), True, msys2_root)
        stage_core, stage_iop = Path("bin/libdarktable.dll"), Path("lib/darktable/plugins/libcolorin.dll")
    else:
        _run(["cmake", "--build", str(build_dir), "--parallel", str(jobs), "--target", "colorin", "lib_darktable"])
        darktable_version = _embedded_darktable_version(build_dir, windows)
        if not any(darktable_version.encode("ascii") in path.read_bytes() for path in build_dir.rglob("libdarktable.so") if path.is_file()):
            _run(["cmake", "--build", str(build_dir), "--parallel", str(jobs), "--target", "colorin", "lib_darktable"])
            _verify_embedded_version(build_dir, windows, darktable_version)
        cmake_version = _run(["cmake", "--version"]).splitlines()[0]
        ninja_version = _run(["ninja", "--version"]).splitlines()[0]
        compiler = _compiler_identity(cache.get("CMAKE_C_COMPILER", ""), False, None)
        stage_core, stage_iop = Path("lib/darktable/libdarktable.so"), Path("lib/darktable/plugins/libcolorin.so")

    if sdk_record and _windows_sdk(sdk_prefix)["manifest_sha256"] != sdk_record["manifest_sha256"]:
        raise BuildError("Windows SDK changed during the build; refusing to stage the pair")
    stage.mkdir(parents=True, exist_ok=True)
    if windows:
        cmake_build = _msys_path(msys2_root, build_dir)
        prefix = _msys_path(msys2_root, stage)
        _msys_run(msys2_root, "cmake --install " + shlex.quote(cmake_build)
                  + " --prefix " + shlex.quote(prefix) + " --component NikonPair")
    else:
        _run(["cmake", "--install", str(build_dir), "--prefix", str(stage), "--component", "NikonPair"])
    staged_core, staged_iop = stage / stage_core, stage / stage_iop
    expected_files = {stage_core.as_posix(), stage_iop.as_posix()}
    actual_files = {path.relative_to(stage).as_posix() for path in stage.rglob("*") if path.is_file()}
    if actual_files != expected_files:
        raise BuildError(f"CMake NikonPair install did not produce exactly the expected library pair; "
                         f"found: {sorted(actual_files)}")
    if not staged_core.is_file() or not staged_iop.is_file():
        raise BuildError("CMake NikonPair component omitted a required library")
    staged = {
        stage_core.as_posix(): sha256(staged_core),
        stage_iop.as_posix(): sha256(staged_iop),
    }
    build_record = {
        "toolchain": toolchain,
        "source": str(source),
        "build_directory": str(build_dir),
        "cmake_generator": cache.get("CMAKE_GENERATOR"),
        "build_type": cache.get("CMAKE_BUILD_TYPE"),
        "compiler": compiler,
        "darktable_version": darktable_version,
        "cmake": cmake_version,
        "ninja": ninja_version,
        "options": {"USE_OPENCL": requested_opencl, **options},
        "cmake_reported_versions": {
            key: value for key, value in sorted(cache.items())
            if key.casefold().endswith("_version") and value
        },
        "configuration_sha256": {
            name: sha256(build_dir / name)
            for name in ("CMakeCache.txt", "compile_commands.json", "bin/config.h")
            if (build_dir / name).is_file()
        },
        "artifacts": staged,
    }
    if sdk_record:
        build_record["windows_sdk"] = sdk_record
        for key in ("USE_AI", "USE_CAMERA_SUPPORT", "USE_MAP", "USE_GRAPHICSMAGICK",
                    "USE_AVIF", "USE_HEIF", "USE_OPENEXR", "USE_JXL", "USE_OPENJPEG",
                    "USE_ICU", "USE_LIBSECRET", "DONT_USE_INTERNAL_LUA"):
            build_record["options"][key] = cache.get(key)
    _write_receipt(source, build_record)
    package_manifest = {
        "schema_version": 1,
        "build_status": "candidate",
        "qualification_note": "A successful build and stage do not qualify an exact host package.",
        "source_manifest_sha256": sha256(manifest_path),
        "upstream_commit": manifest["upstream"]["commit"],
        "toolchain": _public_record(build_record),
        "files": {
            "core": {"path": stage_core.as_posix(), "sha256": staged[stage_core.as_posix()]},
            "colorin": {"path": stage_iop.as_posix(), "sha256": staged[stage_iop.as_posix()]},
        },
    }
    (stage / "PACKAGE_MANIFEST.json").write_text(
        json.dumps(package_manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"stage": str(stage), "files": package_manifest["files"], "build": build_record}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--build", required=True, type=Path)
    parser.add_argument("--stage", required=True, type=Path)
    parser.add_argument("--toolchain", choices=("linux", "msys2"), required=True)
    parser.add_argument("--opencl", choices=("on", "off"), default=None,
                        help="OpenCL ABI selection; defaults off for Linux and on for MSYS2 Windows")
    parser.add_argument("--msys2-root", type=Path, default=WORK / "toolchain/msys64-5.8.0")
    parser.add_argument("--manifest", type=Path, default=ROOT / "src/SOURCE_MANIFEST.json")
    parser.add_argument("--sdk-prefix", type=Path,
                        help="hash-verified isolated SDK for the unchanged official Windows 5.8.0 host")
    parser.add_argument("--jobs", type=int, default=4, help="parallel compile jobs (default 4)")
    args = parser.parse_args(argv)
    try:
        result = build(args.source, args.build, args.stage, args.toolchain,
                       args.msys2_root if args.toolchain == "msys2" else None, args.manifest,
                       None if args.opencl is None else args.opencl == "on", args.sdk_prefix, args.jobs)
    except (BuildError, PreparationError, OSError) as exc:
        print(f"build.py: error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
