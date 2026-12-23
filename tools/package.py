#!/usr/bin/env python3
"""Make the release's files, and check a finished package.

    python3 tools/package.py build --official <unpacked-official> --stage <stage> --output <folder>
    python3 tools/package.py source --source <prepared-darktable> --output <folder>
    python3 tools/package.py check <zip or unpacked folder>

``build`` writes the Windows zip: the official darktable package, the two
changed files from the stage, and the additions listed in ADDED. Every official
file and both changed ones must have the SHA-256 recorded in ``hosts/``.

``source`` writes the source archive: the darktable tree the two files were
built from, with its submodules and this project's changes in it.

``check`` needs only this folder and a package. It compares every file with the
same records and says which are missing, changed or not expected.

Both archives hold their files in a fixed order, with the date of the darktable
commit, so they do not depend on where or when they were made.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import lzma
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import time
import zipfile

from layout import ROOT, WORK
import prepare

HOST_RECORD = ROOT / "hosts/windows-5.8.0/QUALIFIED_HOST.json"
REPOSITORY = "https://github.com/oldandangry/darktable-nikon-color"
VERSION = re.search(rb"\b\d+\.\d+\.\d+\+nikon\.\d+\b",
                    (ROOT / "src/darktable-5.8.0.patch").read_bytes())[0].decode()
TAG = VERSION.replace("+", "-")
NAME = f"darktable-{TAG}"
PAGE = f"{REPOSITORY}/blob/{TAG}"
COMMIT_TIME = 1797784685  # of the pinned darktable commit

# Files in the package that darktable's own does not have, and their source.
ADDED = {
    "darktable-nikon.cmd": "package/darktable-nikon.cmd",
    "README.txt": "package/README.txt",
    "NOTICE.txt": "NOTICE.md",
    "THIRD-PARTY.txt": "package/THIRD-PARTY.txt",
    "share/darktable/themes/grey-orange.css": "package/themes/grey-orange.css",
}
# Debug information of the official core, which does not fit the changed one.
LEFT_OUT = {"bin/.debug/libdarktable.dll.dbg"}


class PackageError(RuntimeError):
    pass


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def added_file(source: str) -> bytes:
    """An addition as it stands in the package. Text gets Windows line ends,
    and links that only work inside the repository become web addresses."""
    data = (ROOT / source).read_bytes()
    if source.endswith(".css"):
        return data
    text = data.decode("utf-8")
    if source.endswith(".md"):
        text = re.sub(r"\]\(#([^)]+)\)", rf"]({PAGE}/{source}#\1)", text)
        text = re.sub(r"\]\((?!https?://)([^)]+)\)", rf"]({PAGE}/\1)", text)
    for name, value in (("VERSION", VERSION), ("TAG", TAG), ("PAGE", PAGE), ("REPOSITORY", REPOSITORY)):
        text = text.replace(f"@{name}@", value)
    return text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")


def expected() -> dict[str, str]:
    """The SHA-256 of every file the package must hold."""
    record = json.loads(HOST_RECORD.read_text(encoding="utf-8"))
    files = {item["path"]: item["sha256"] for group in ("executables", "dependencies") for item in record[group]}
    if not LEFT_OUT <= files.keys():
        raise PackageError(f"the host record does not list {sorted(LEFT_OUT - files.keys())}")
    for name in LEFT_OUT:
        del files[name]
    additions = {item["path"]: item["sha256"] for item in record["pair"]["promoted"].values()}
    additions.update({name: digest(added_file(source)) for name, source in ADDED.items()})
    if additions.keys() & files.keys():
        raise PackageError(f"an addition would replace {sorted(additions.keys() & files.keys())}")
    return files | additions


def compare(found: dict[str, str]) -> list[str]:
    wanted = expected()
    return ([f"missing: {name}" for name in sorted(wanted.keys() - found.keys())]
            + [f"not expected: {name}" for name in sorted(found.keys() - wanted.keys())]
            + [f"changed: {name}" for name in sorted(wanted.keys() & found.keys()) if wanted[name] != found[name]])


def contents(package: Path) -> dict[str, str]:
    """The SHA-256 of every file in a zip or an unpacked folder."""
    if package.is_dir():
        return {path.relative_to(package).as_posix(): digest(path.read_bytes())
                for path in package.rglob("*") if path.is_file()}
    found = {}
    with zipfile.ZipFile(package) as archive:
        for item in archive.infolist():
            top, _, name = item.filename.partition("/")
            if top != NAME or item.is_dir() or name in found:
                raise PackageError(f"unexpected entry in the zip: {item.filename}")
            found[name] = digest(archive.read(item))
    return found


def report(package: Path) -> int:
    problems = compare(contents(package))
    for line in problems[:20]:
        print(line)
    if len(problems) > 20:
        print(f"and {len(problems) - 20} more")
    print(f"{'FAIL' if problems else 'PASS'}: {package.name} against the records of {VERSION}")
    return 1 if problems else 0


def new_file(output: Path, name: str) -> Path:
    path = output / name
    if path.exists():
        raise PackageError(f"already there: {path}")
    output.mkdir(parents=True, exist_ok=True)
    return path


def build(official: Path, stage: Path, output: Path) -> Path:
    pair = {item["path"] for item in json.loads(HOST_RECORD.read_text(encoding="utf-8"))["pair"]["promoted"].values()}
    target = new_file(output, f"{NAME}-win64.zip")
    date = time.gmtime(COMMIT_TIME)[:6]
    partial = target.with_suffix(".partial")
    try:
        with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED, compresslevel=7) as archive:
            for name, wanted in sorted(expected().items()):
                data = (added_file(ADDED[name]) if name in ADDED
                        else ((stage if name in pair else official) / name).read_bytes())
                if digest(data) != wanted:
                    raise PackageError(f"not the recorded file: {name}")
                item = zipfile.ZipInfo(f"{NAME}/{name}", date)
                item.create_system, item.external_attr = 0, 0x20
                item.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(item, data)
        partial.rename(target)
    finally:
        partial.unlink(missing_ok=True)
    return target


def source_files(source: Path) -> list[str]:
    """The files of a prepared checkout: Git's, the submodules' and the overlay's."""
    manifest = json.loads((ROOT / "src/SOURCE_MANIFEST.json").read_text(encoding="utf-8"))
    names = [f"src/iop/{Path(item['path']).name}" for item in manifest["inputs"]
             if item["path"].endswith((".c", ".h"))]
    modules = [""] + [f"{line.split()[1]}/" for line in subprocess.run(
        ["git", "-C", str(source), "submodule", "status"], check=True, capture_output=True,
        text=True).stdout.splitlines() if not line.startswith("-")]
    for module in modules:
        listed = subprocess.run(["git", "-C", str(source / module), "ls-files", "-z"], check=True,
                                capture_output=True).stdout.decode("utf-8")
        names += [module + name for name in listed.split("\0") if name]
    return sorted({name for name in names if not (source / name).is_dir()})  # a submodule is listed as a folder


def source_archive(source: Path, output: Path) -> Path:
    prepare.prepare(source, ROOT / "src/SOURCE_MANIFEST.json")
    target = new_file(output, f"{NAME}-source.tar.xz")
    partial = target.with_suffix(".partial")
    try:
        with lzma.open(partial, "wb", preset=6) as stream, \
                tarfile.open(fileobj=stream, mode="w", format=tarfile.PAX_FORMAT) as archive:
            for name in source_files(source):
                data = (source / name).read_bytes()
                item = tarfile.TarInfo(f"{NAME}/{name}")
                item.size, item.mtime = len(data), COMMIT_TIME
                item.mode = 0o755 if data.startswith(b"#!") else 0o644
                archive.addfile(item, io.BytesIO(data))
        partial.rename(target)
    finally:
        partial.unlink(missing_ok=True)
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("build", help="write the Windows zip")
    make.add_argument("--official", type=Path, default=WORK / "host/official-5.8.0")
    make.add_argument("--stage", type=Path, default=WORK / "stage/windows")
    archive = commands.add_parser("source", help="write the source archive")
    archive.add_argument("--source", type=Path, default=WORK / "upstream")
    for command in (make, archive):
        command.add_argument("--output", type=Path, default=WORK / "release")
    commands.add_parser("check", help="compare a package with the records").add_argument("package", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "check":
            return report(args.package)
        path = (build(args.official, args.stage, args.output) if args.command == "build"
                else source_archive(args.source, args.output))
    except (PackageError, prepare.PreparationError, OSError, zipfile.BadZipFile) as error:
        print(f"package.py: {error}", file=sys.stderr)
        return 2
    print(f"{digest(path.read_bytes())}  {path.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
