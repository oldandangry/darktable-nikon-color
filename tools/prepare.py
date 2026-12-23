#!/usr/bin/env python3
"""Materialize the tracked Nikon overlay into the admitted darktable checkout."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import subprocess
import sys
from typing import Any

from layout import ROOT


class PreparationError(RuntimeError):
    pass


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _relative_file(root: Path, value: str) -> Path:
    rel = PurePosixPath(value)
    if rel.is_absolute() or not rel.parts or any(part in ("", ".", "..") for part in rel.parts):
        raise PreparationError(f"manifest path must be relative to the folder that holds src: {value!r}")
    path = root.joinpath(*rel.parts)
    if not path.is_file():
        raise PreparationError(f"manifest input is missing or not a file: {value}")
    if not path.resolve().is_relative_to(root.resolve()):
        raise PreparationError(f"manifest input resolves outside that folder: {value}")
    return path


def _run(args: list[str], *, cwd: Path) -> str:
    result = subprocess.run(args, cwd=cwd, text=True, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise PreparationError(
            f"command failed ({result.returncode}): {' '.join(args)}\n{result.stderr.strip()}"
        )
    return result.stdout


def load_manifest(manifest_path: Path) -> tuple[dict[str, Any], Path]:
    manifest_path = manifest_path.resolve(strict=True)
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PreparationError(f"cannot read source manifest {manifest_path}: {exc}") from exc
    if manifest.get("schema_version") != 1:
        raise PreparationError("SOURCE_MANIFEST.json must use schema_version 1")
    return manifest, manifest_path.parent.parent.resolve()


def _check_hash(root: Path, record: dict[str, Any], label: str) -> Path:
    rel = record.get("path")
    expected = record.get("sha256")
    if not isinstance(rel, str) or not isinstance(expected, str) or len(expected) != 64:
        raise PreparationError(f"malformed {label} manifest entry")
    path = _relative_file(root, rel)
    actual = sha256(path)
    if actual.lower() != expected.lower():
        raise PreparationError(f"SHA-256 mismatch for {rel}: expected {expected}, got {actual}")
    return path


def _patch_paths(patch: bytes) -> set[str]:
    paths: set[str] = set()
    for line in patch.decode("utf-8", errors="strict").splitlines():
        if not line.startswith("diff --git "):
            continue
        fields = line.split(" ", 3)
        if len(fields) != 4 or not fields[2].startswith("a/") or not fields[3].startswith("b/"):
            raise PreparationError("patch must use ordinary git diff paths (no adds/deletes/renames)")
        old, new = fields[2][2:], fields[3][2:]
        if old != new:
            raise PreparationError(f"patch renames are not supported: {old} -> {new}")
        paths.add(old)
    return paths


def _submodule_commits(source: Path) -> dict[str, tuple[str, str]]:
    raw = _run(["git", "submodule", "status", "--recursive"], cwd=source)
    result: dict[str, tuple[str, str]] = {}
    for line in raw.splitlines():
        if not line:
            continue
        marker, rest = line[0], line[1:].strip()
        fields = rest.split()
        if len(fields) < 2:
            raise PreparationError(f"unparseable submodule status: {line}")
        result[fields[1]] = (marker, fields[0])
    return result


def _status(source: Path) -> dict[str, str]:
    raw = _run(["git", "status", "--porcelain=v1", "--untracked-files=all"], cwd=source)
    entries: dict[str, str] = {}
    for line in raw.splitlines():
        if len(line) < 4:
            raise PreparationError(f"unparseable git status row: {line!r}")
        code, path = line[:2], line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        entries[path] = code
    return entries


def _diff(source: Path) -> bytes:
    result = subprocess.run(["git", "diff", "--no-ext-diff", "--binary", "HEAD", "--"],
                            cwd=source, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if result.returncode:
        raise PreparationError(result.stderr.decode("utf-8", errors="replace"))
    return result.stdout


def _verify_inputs(manifest: dict[str, Any], project_root: Path) -> tuple[Path, list[tuple[str, Path]]]:
    upstream = manifest.get("upstream", {})
    commit = upstream.get("commit")
    if not isinstance(commit, str) or len(commit) != 40:
        raise PreparationError("manifest upstream.commit must be a full 40-digit commit")
    helpers: list[tuple[str, Path]] = []
    entries = manifest.get("inputs")
    if not isinstance(entries, list) or len(entries) != 5:
        raise PreparationError("manifest inputs must contain exactly the five promoted helper files")
    basenames: set[str] = set()
    for item in entries:
        path = _check_hash(project_root, item, "helper input")
        basename = PurePosixPath(item["path"]).name
        if basename in basenames:
            raise PreparationError(f"helper basenames must be unique: {basename}")
        basenames.add(basename)
        helpers.append((basename, path))
    for item in manifest.get("generator_inputs", []):
        _check_hash(project_root, item, "generator input")

    patch_entry = manifest.get("patch")
    if not isinstance(patch_entry, dict):
        raise PreparationError("manifest patch entry is missing")
    patch_path = _check_hash(project_root, patch_entry, "patch")
    patch_bytes = patch_path.read_bytes()
    managed_paths = patch_entry.get("managed_paths")
    if not isinstance(managed_paths, list) or len(managed_paths) != 9 or len(set(managed_paths)) != 9:
        raise PreparationError("patch.managed_paths must list exactly nine unique host files")
    if set(managed_paths) != _patch_paths(patch_bytes):
        raise PreparationError("patch paths do not match patch.managed_paths")
    if any(not isinstance(p, str) or p.startswith("/") or ".." in PurePosixPath(p).parts
           for p in managed_paths):
        raise PreparationError("patch.managed_paths contains an unsafe path")
    return patch_path, helpers


def prepare(source: Path, manifest_path: Path) -> dict[str, Any]:
    """Prepare source idempotently, or reject any change outside the manifest overlay."""
    source = source.resolve(strict=True)
    manifest, project_root = load_manifest(manifest_path)
    manifest_path = manifest_path.resolve(strict=True)
    patch_path, helpers = _verify_inputs(manifest, project_root)
    upstream = manifest["upstream"]
    head = _run(["git", "rev-parse", "HEAD"], cwd=source).strip()
    if head != upstream["commit"]:
        raise PreparationError(f"source HEAD is {head}; required upstream commit is {upstream['commit']}")
    # A pinned local mirror/worktree can provide the exact upstream commit without
    # retaining upstream's URL as its configured remote. HEAD is the admitted identity;
    # the manifest URL remains provenance, not a required transport configuration.

    expected_submodules = {item["path"]: item["commit"] for item in manifest.get("submodules", [])}
    if any(not isinstance(p, str) or not isinstance(c, str) or len(c) != 40
           for p, c in expected_submodules.items()):
        raise PreparationError("malformed submodule pin")
    actual_submodules = _submodule_commits(source)
    if not set(expected_submodules).issubset(actual_submodules):
        missing = sorted(set(expected_submodules) - set(actual_submodules))
        raise PreparationError("required pinned submodules are not initialized: " + ", ".join(missing))
    for path, commit in expected_submodules.items():
        marker, actual = actual_submodules[path]
        if marker != " " or actual != commit:
            raise PreparationError(f"submodule {path} is not at the pinned clean commit {commit}")
    for path, (marker, actual) in actual_submodules.items():
        if path in expected_submodules or marker == "-":
            continue
        if marker != " " or "-dirty" in actual:
            raise PreparationError(f"unmanifested initialized submodule is modified: {path}")

    patch = patch_path.read_bytes()
    managed_paths = set(manifest["patch"]["managed_paths"])
    helper_targets = {f"src/iop/{name}" for name, _ in helpers}
    receipt_rel = ".nikon-promotion-receipt.json"
    allowed = managed_paths | helper_targets | {receipt_rel}
    entries = _status(source)
    unexpected = sorted(set(entries) - allowed)
    if unexpected:
        sample = "\n  ".join(unexpected[:20])
        raise PreparationError(f"source has unaccounted local changes:\n  {sample}")

    source_diff = _diff(source)
    helper_present: dict[str, bool] = {}
    for basename, helper in helpers:
        target = source / "src" / "iop" / basename
        helper_present[str(target.relative_to(source).as_posix())] = target.exists()
        if target.exists() and (not target.is_file() or target.read_bytes() != helper.read_bytes()):
            raise PreparationError(f"prepared helper differs from its pinned input: {target}")
        rel = f"src/iop/{basename}"
        if rel in entries and entries[rel] != "??":
            raise PreparationError(f"helper copy has an unexpected Git state ({entries[rel]}): {rel}")
    if receipt_rel in entries and entries[receipt_rel] != "??":
        raise PreparationError(f"preparation receipt has an unexpected Git state ({entries[receipt_rel]})")

    if source_diff:
        if source_diff != patch:
            raise PreparationError(
                "source host diff is not exactly the pinned patch; refusing to overwrite it. "
                f"Run `git diff -- {' '.join(manifest['patch']['managed_paths'])}` to inspect."
            )
        missing = [name for name, present in helper_present.items() if not present]
        if missing:
            raise PreparationError("host patch is already applied but helper copies are missing: " + ", ".join(missing))
        if any(code not in (" M", "M ") for path, code in entries.items() if path in managed_paths):
            raise PreparationError("managed host paths have staged or unexpected status")
        return _write_receipt(source, manifest, manifest_path, helpers, managed_paths, already=True)

    if any(path in entries for path in managed_paths):
        raise PreparationError("host source status exists but no matching patch diff was found")
    if receipt_rel in entries or (source / receipt_rel).exists():
        raise PreparationError("preparation receipt exists without the managed host patch")
    if any(helper_present.values()):
        # Exact copies without the associated host patch are an incomplete preparation.
        raise PreparationError("helper files exist without the managed host patch; refusing partial state")
    check = subprocess.run(["git", "apply", "--check", str(patch_path)], cwd=source,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False)
    if check.returncode:
        raise PreparationError("pinned patch does not apply cleanly:\n" + check.stderr.decode("utf-8", errors="replace"))
    _run(["git", "apply", str(patch_path)], cwd=source)
    if _diff(source) != patch:
        # The precondition established a pristine managed tree, so reverting only the
        # managed files restores the state this command changed.
        subprocess.run(["git", "checkout", "--", *sorted(managed_paths)], cwd=source, check=False)
        raise PreparationError("git's resulting diff is not byte-identical to the pinned patch")
    target_dir = source / "src/iop"
    target_dir.mkdir(parents=True, exist_ok=True)
    for basename, helper in helpers:
        (target_dir / basename).write_bytes(helper.read_bytes())
    return _write_receipt(source, manifest, manifest_path, helpers, managed_paths, already=False)


def _write_receipt(source: Path, manifest: dict[str, Any], manifest_path: Path,
                   helpers: list[tuple[str, Path]],
                   managed_paths: set[str], *, already: bool) -> dict[str, Any]:
    receipt_path = source / ".nikon-promotion-receipt.json"
    record = {
        "schema_version": 1,
        "upstream_commit": manifest["upstream"]["commit"],
        "manifest_sha256": sha256(manifest_path),
        "patch_sha256": manifest["patch"]["sha256"],
        "managed_files": {
            path: sha256(source / path) for path in sorted(managed_paths)
        } | {
            f"src/iop/{name}": sha256(source / "src/iop" / name) for name, _ in helpers
        },
        "build": None,
    }
    if receipt_path.exists():
        try:
            prior = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise PreparationError(f"invalid existing preparation receipt {receipt_path}: {exc}") from exc
        refreshed_manifest = prior.get("manifest_sha256") != record["manifest_sha256"]
        compared = (key for key in record if key not in ("build", "manifest_sha256"))
        if any(prior.get(key) != record[key] for key in compared):
            raise PreparationError(f"preparation receipt differs from expected managed state: {receipt_path}")
        # A manifest-only refresh is safe here: callers reach this point only after
        # rechecking every manifest input, the exact pinned patch, and copied helper
        # bytes against the checkout. A build made under the prior manifest is stale.
        record["build"] = None if refreshed_manifest else prior.get("build")
    encoded = (json.dumps(record, indent=2, sort_keys=True) + "\n").encode("utf-8")
    if not receipt_path.exists() or receipt_path.read_bytes() != encoded:
        receipt_path.write_bytes(encoded)
    return {"source": str(source), "already_prepared": already, "receipt": str(receipt_path)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="exact pinned darktable source checkout")
    parser.add_argument("--manifest", type=Path, default=ROOT / "src/SOURCE_MANIFEST.json")
    args = parser.parse_args(argv)
    try:
        result = prepare(args.source, args.manifest)
    except (PreparationError, OSError) as exc:
        print(f"prepare.py: error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
