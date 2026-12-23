#!/usr/bin/env python3
"""Audit Windows PE imports against an unchanged host and a candidate core.

This is a static import/export check; it does not load DLLs or modify the host.
It requires GNU objdump (`objdump -p`) for the named export table because some
PE export tables are parsed incorrectly by generic Python PE libraries.
"""
from __future__ import annotations

import argparse
import collections
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess

import pefile


WINDOWS_DLLS = {
    "advapi32.dll", "bcrypt.dll", "bcryptprimitives.dll", "combase.dll",
    "comctl32.dll", "comdlg32.dll", "crypt32.dll", "d3d12.dll", "dwmapi.dll",
    "dxgi.dll", "gdi32.dll", "gdi32full.dll", "imm32.dll", "kernel32.dll",
    "kernelbase.dll", "mscms.dll", "msvcp_win.dll", "msvcrt.dll", "ntdll.dll", "ole32.dll",
    "oleaut32.dll", "rpcrt4.dll", "sechost.dll", "shell32.dll", "shlwapi.dll",
    "ucrtbase.dll", "user32.dll", "win32u.dll", "windowscodecs.dll", "winmm.dll",
    "winspool.drv", "ws2_32.dll", "wldap32.dll", "version.dll", "winhttp.dll", "wininet.dll",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def pe_imports(path: Path) -> dict[str, set[str]]:
    pe = pefile.PE(str(path), fast_load=False)
    result: dict[str, set[str]] = collections.defaultdict(set)
    for directory in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT"):
        for library in getattr(pe, directory, []):
            name = library.dll.decode("utf-8", "replace").casefold()
            for symbol in library.imports:
                value = (symbol.name.decode("utf-8", "replace")
                         if symbol.name else f"#{symbol.ordinal}")
                result[name].add(value)
    return dict(result)


@lru_cache(maxsize=None)
def exports(path: Path, objdump: str) -> tuple[set[str], set[int]]:
    output = subprocess.run([objdump, "-p", str(path)], check=True,
                            capture_output=True, text=True, errors="replace").stdout
    eat_marker = "Export Address Table -- Ordinal Base"
    names_marker = "[Ordinal/Name Pointer] Table"
    if eat_marker not in output or names_marker not in output:
        raise RuntimeError(f"objdump did not expose complete export tables: {path}")
    eat_section = output.split(eat_marker, 1)[1].split(names_marker, 1)[0]
    ordinals = set()
    for line in eat_section.splitlines():
        match = re.match(r"^\s*\[\s*\d+\]\s+\+base\[\s*(\d+)\]", line)
        if match:
            ordinals.add(int(match.group(1)))

    marker = "[Ordinal/Name Pointer] Table"
    lines = output.split(marker, 1)[1].splitlines()[1:]
    exports: set[str] = set()
    for line in lines:
        # The spaces inside [ 8196] matter: matching `\[\d+\]` misses these.
        match = re.match(r"^\s*\[\s*\d+\]\s+(.+?)\s*$", line)
        if not match:
            if exports:
                break
            continue
        exports.add(match.group(1))
    if not exports or not ordinals:
        raise RuntimeError(f"objdump returned an empty named export table: {path}")
    return exports, ordinals


def unresolved_imports(imports: set[str], available: tuple[set[str], set[int]]) -> list[str]:
    names, ordinals = available
    absent = []
    for symbol in imports:
        if symbol.startswith("#"):
            try:
                present = int(symbol[1:]) in ordinals
            except ValueError:
                present = False
        else:
            present = symbol in names
        if not present:
            absent.append(symbol)
    return sorted(absent)


def is_windows_dll(name: str) -> bool:
    return (name.startswith(("api-ms-win-", "ext-ms-win-"))
            or name in WINDOWS_DLLS)


def pe_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*")
                  if path.is_file() and path.suffix.casefold() in (".dll", ".exe"))


def external_dependency_audit(imports: dict[str, set[str]], host_bin: Path,
                              objdump: str, *, skip: set[str] | None = None
                              ) -> list[dict[str, object]]:
    host_by_name = {path.name.casefold(): path for path in host_bin.glob("*.dll")}
    external = []
    for dll, symbols in sorted(imports.items()):
        if dll in (skip or set()) or is_windows_dll(dll):
            continue
        host_dll = host_by_name.get(dll)
        if host_dll is None:
            external.append({"dll": dll, "status": "missing_host_basename",
                             "symbols": len(symbols), "unresolved_symbols": []})
            continue
        available = exports(host_dll, objdump)
        absent = unresolved_imports(symbols, available)
        external.append({"dll": dll, "status": "resolved" if not absent else "missing_symbols",
                         "symbols": len(symbols), "unresolved_symbols": absent})
    return external


def candidate_pair_audit(module: Path, core: Path, host_bin: Path,
                         objdump: str) -> dict[str, object]:
    core_exports = exports(core, objdump)
    module_imports = pe_imports(module)
    module_core = module_imports.get("libdarktable.dll", set())
    module_missing = unresolved_imports(module_core, core_exports)
    core_imports = pe_imports(core)
    core_external = external_dependency_audit(core_imports, host_bin, objdump,
                                               skip={"libdarktable.dll"})
    module_external = external_dependency_audit(module_imports, host_bin, objdump,
                                                 skip={"libdarktable.dll"})
    return {
        "core": {"path": str(core), "sha256": sha256(core),
                 "named_export_count": len(core_exports[0]),
                 "ordinal_count": len(core_exports[1])},
        "module": {"path": str(module), "sha256": sha256(module),
                   "libdarktable_import_count": len(module_core),
                   "unresolved_core_imports": module_missing},
        "core_external_dependencies": core_external,
        "module_external_dependencies": module_external,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, required=True,
                        help="unchanged private host root")
    parser.add_argument("--candidate-core", type=Path, required=True)
    parser.add_argument("--candidate-colorin", type=Path, required=True)
    parser.add_argument("--objdump", default=shutil.which("objdump"),
                        help="GNU objdump executable; defaults to PATH lookup")
    parser.add_argument("--json-out", type=Path,
                        help="write the complete report here")
    parser.add_argument("--strict", action="store_true",
                        help="exit 1 for baseline or candidate-pair incompatibility")
    args = parser.parse_args()
    host = args.host.resolve()
    core_path, module_path = args.candidate_core.resolve(), args.candidate_colorin.resolve()
    host_core = host / "bin/libdarktable.dll"
    host_bin = host / "bin"
    if not args.objdump:
        parser.error("GNU objdump not found; pass --objdump")
    for required in (host_core, core_path, module_path):
        if not required.is_file():
            parser.error(f"required PE file does not exist: {required}")

    original_exports = exports(host_core, args.objdump)
    candidate_exports = exports(core_path, args.objdump)
    baseline = []
    stock_against_candidate = []
    binary_count = 0
    skipped = []
    for path in pe_files(host):
        try:
            imports = pe_imports(path).get("libdarktable.dll", set())
        except (pefile.PEFormatError, OSError) as exc:
            skipped.append({"path": str(path.relative_to(host)).replace("\\", "/"),
                            "error": str(exc)})
            continue
        if not imports:
            continue
        binary_count += 1
        missing_original = unresolved_imports(imports, original_exports)
        if missing_original:
            baseline.append({"path": str(path.relative_to(host)).replace("\\", "/"),
                             "import_count": len(imports),
                             "unresolved_original_core_imports": missing_original})
        missing_candidate = unresolved_imports(imports, candidate_exports)
        if missing_candidate:
            stock_against_candidate.append({
                "path": str(path.relative_to(host)).replace("\\", "/"),
                "import_count": len(imports),
                "unresolved_candidate_core_imports": missing_candidate})

    pair = candidate_pair_audit(module_path, core_path, host_bin, args.objdump)
    report = {
        "schema": "nikon-darktable-windows-import-export-audit/1",
        "host": str(host),
        "objdump": args.objdump,
        "baseline_original_host": {
            "core_sha256": sha256(host_core),
            "core_named_export_count": len(original_exports[0]),
            "core_ordinal_count": len(original_exports[1]),
            "binaries_importing_libdarktable": binary_count,
            "unresolved_importers": baseline,
            "skipped_pe_files": skipped,
            "status": "pass" if not baseline and not skipped and binary_count else "incomplete_or_incompatible",
        },
        "stock_host_binaries_against_candidate_core": {
            "unresolved_importers": stock_against_candidate,
            "status": "pass" if not stock_against_candidate and not skipped and binary_count else "incomplete_or_incompatible",
        },
        "candidate_pair": pair,
        "limitations": [
            "Checks direct import tables and named/ordinal export presence; it does not walk arbitrary third-party dependency closure or validate forwarded-export targets.",
            "Windows API and API-set DLLs are exempt from host/bin basename checks because the OS loader supplies them.",
        ],
    }
    serialized = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(serialized, encoding="utf-8")
    print(serialized, end="")
    if args.strict:
        bad_external = any(
            dep["status"] != "resolved"
            for dependency_set in (pair["core_external_dependencies"],
                                   pair["module_external_dependencies"])
            for dep in dependency_set)
        if (baseline or stock_against_candidate or skipped or not binary_count
                or not pair["module"]["libdarktable_import_count"]
                or pair["module"]["unresolved_core_imports"] or bad_external):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
