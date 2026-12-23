#!/usr/bin/env bash
set -euo pipefail

if ! command -v python3 >/dev/null 2>&1; then
  echo "install.sh: python3 is required to validate the pinned package manifest" >&2
  exit 2
fi

exec python3 - "$@" <<'PY'
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sys
import tempfile


class Refusal(Exception):
    pass


def load(path):
    try:
        # install.ps1 writes its backup manifest with a UTF-8 byte-order mark.
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError) as exc:
        raise Refusal(f"cannot read manifest {path}: {exc}") from exc


def safe_rel(value):
    if not isinstance(value, str):
        raise Refusal("manifest path is not a string")
    rel = PurePosixPath(value.replace("\\", "/"))
    if rel.is_absolute() or not rel.parts or any(p in ("", ".", "..") for p in rel.parts):
        raise Refusal(f"unsafe manifest path: {value!r}")
    if ":" in value or "\x00" in value:
        raise Refusal(f"unsafe manifest path: {value!r}")
    return Path(*rel.parts)


def hash_file(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def verify(path, expected, label):
    if not isinstance(expected, str) or len(expected) != 64:
        raise Refusal(f"{label} has an invalid SHA-256")
    if not path.is_file():
        raise Refusal(f"{label} is missing: {path}")
    actual = hash_file(path)
    if actual.lower() != expected.lower():
        raise Refusal(f"{label} hash mismatch at {path}: expected {expected}, got {actual}")


def resolve_under(root, item):
    rel = safe_rel(item["path"])
    path = root / rel
    if not path.resolve(strict=False).is_relative_to(root.resolve()):
        raise Refusal(f"manifest path escapes root: {item['path']}")
    return path


def check_host_unchanged(app, manifest):
    for group in ("executables", "dependencies"):
        records = manifest.get(group)
        if not isinstance(records, list):
            raise Refusal(f"host manifest {group} must be a list")
        for record in records:
            verify(resolve_under(app, record), record["sha256"], group[:-1])


def pair_records(manifest, state):
    result = manifest.get("pair", {}).get(state)
    if not isinstance(result, dict) or set(result) != {"core", "colorin"}:
        raise Refusal(f"host manifest pair.{state} must declare core and colorin")
    for name, item in result.items():
        if not isinstance(item.get("sha256"), str) or len(item["sha256"]) != 64:
            raise Refusal(f"host manifest pair.{state}.{name} has an invalid sha256")
        safe_rel(item.get("path"))
    return result


def classify(app, records):
    matches = []
    for kind in ("original", "promoted"):
        expected = records[kind]
        ok = True
        for name in ("core", "colorin"):
            try:
                verify(resolve_under(app, expected[name]), expected[name]["sha256"], name)
            except Refusal:
                ok = False
                break
        if ok:
            matches.append(kind)
    if len(matches) == 1:
        return matches[0]
    if len(matches) == 2:
        raise Refusal("original and promoted pair hashes are indistinguishable; host manifest is invalid")
    raise Refusal("application has a mixed or unknown library pair; no files changed")


def package_pair(package, promoted):
    package_manifest = load(package / "PACKAGE_MANIFEST.json")
    if package_manifest.get("schema_version") != 1:
        raise Refusal("unsupported package manifest schema")
    files = package_manifest.get("files", {})
    for name in ("core", "colorin"):
        item = files.get(name)
        if not isinstance(item, dict) or item.get("path") != promoted[name]["path"]:
            raise Refusal(f"package {name} path does not match the selected host")
        if item.get("sha256", "").lower() != promoted[name]["sha256"].lower():
            raise Refusal(f"package {name} hash does not match the declared host pair")
        verify(resolve_under(package, item), item["sha256"], f"package {name}")
    return package_manifest


def require_qualification(host_manifest_path, manifest, package_manifest_path):
    qualification = manifest.get("qualification")
    if not isinstance(qualification, dict) or qualification.get("status") != "qualified":
        status = qualification.get("status", "missing") if isinstance(qualification, dict) else "missing"
        raise Refusal(f"host/package combination is not qualified for installation (status: {status})")
    if qualification.get("host_id") != manifest["host_id"]:
        raise Refusal("qualification host_id does not match this host manifest")
    expected_package_hash = qualification.get("package_manifest_sha256")
    if not isinstance(expected_package_hash, str) or len(expected_package_hash) != 64:
        raise Refusal("qualified host manifest must bind a package manifest SHA-256")
    verify(package_manifest_path, expected_package_hash, "qualified package manifest")
    evidence = qualification.get("evidence")
    required = {"loader", "cli", "gui"}
    if not isinstance(evidence, dict) or not required.issubset(evidence):
        raise Refusal("qualification evidence must include loader, cli, and gui records")
    evidence_root = host_manifest_path.resolve(strict=True).parent
    for check in sorted(required):
        record = evidence[check]
        if not isinstance(record, dict) or record.get("result") != "pass":
            raise Refusal(f"qualification {check} evidence must be a path/hash record")
        path = resolve_under(evidence_root, record)
        verify(path, record.get("sha256"), f"qualification {check} evidence")


def backup_inventory(backup, original):
    manifest_path = backup / "backup-manifest.json"
    prior = load(manifest_path)
    if prior.get("schema_version") != 1 or prior.get("original") != original:
        raise Refusal("existing external backup does not match the selected original pair")
    for name in ("core", "colorin"):
        item = original[name]
        copy = backup / safe_rel(item["path"])
        verify(copy, item["sha256"], f"backup {name}")
    found = {p.relative_to(backup).as_posix() for p in backup.rglob("*") if p.is_file()}
    expected = {safe_rel(original[n]["path"]).as_posix() for n in ("core", "colorin")}
    expected.add("backup-manifest.json")
    if found != expected:
        raise Refusal("external backup contains unexpected files")


def save_backup(app, backup, original):
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.mkdir()
    try:
        for name in ("core", "colorin"):
            item = original[name]
            src = resolve_under(app, item)
            dst = backup / safe_rel(item["path"])
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            verify(dst, item["sha256"], f"backup {name}")
        (backup / "backup-manifest.json").write_text(
            json.dumps({"schema_version": 1, "original": original}, indent=2, sort_keys=True) + "\n",
            encoding="utf-8")
    except BaseException:
        shutil.rmtree(backup, ignore_errors=True)
        raise


def replace_pair(app, records, source_root, pair_manifest, expected_state):
    saved = {}
    temporary = {}
    scratch = []
    replaced = set()
    preserve_snapshots = False
    try:
        for name in ("core", "colorin"):
            target = resolve_under(app, records[name])
            source = resolve_under(source_root, records[name])
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=".nikon-pair-", suffix=".tmp", dir=target.parent)
            os.close(fd)
            tmp = Path(tmp_name)
            temporary[name] = tmp
            scratch.append(tmp)
            shutil.copy2(source, tmp)
            verify(tmp, records[name]["sha256"], f"replacement {name}")
            if target.is_file():
                snap_fd, snap_name = tempfile.mkstemp(prefix=".nikon-pair-before-", suffix=".tmp",
                                                       dir=target.parent)
                os.close(snap_fd)
                snap = Path(snap_name)
                scratch.append(snap)
                shutil.copy2(target, snap)
                if snap.read_bytes() != target.read_bytes():
                    raise Refusal(f"could not snapshot the current {name} before replacement")
                saved[name] = (snap, hash_file(snap))
            else:
                saved[name] = None
        for name in ("core", "colorin"):
            os.replace(temporary[name], resolve_under(app, records[name]))
            replaced.add(name)
        for name in ("core", "colorin"):
            verify(resolve_under(app, records[name]), records[name]["sha256"], f"installed {name}")
        if classify(app, pair_manifest) != expected_state:
            raise Refusal(f"{expected_state} pair did not verify after replacement")
    except BaseException:
        rollback_errors = []
        for name, snapshot in saved.items():
            target = resolve_under(app, records[name])
            try:
                if name not in replaced:
                    if snapshot is not None:
                        verify(target, snapshot[1], f"unchanged after failed replacement {name}")
                    continue
                if snapshot is None:
                    target.unlink(missing_ok=True)
                else:
                    snap, expected_hash = snapshot
                    os.replace(snap, target)
                    verify(target, expected_hash, f"rolled back {name}")
            except BaseException as exc:
                recovery = snapshot[0] if snapshot is not None else "no prior file"
                rollback_errors.append(f"{name}: {exc} (recovery copy: {recovery})")
        if rollback_errors:
            preserve_snapshots = True
            raise Refusal("pair replacement failed and rollback verification failed: "
                           + "; ".join(rollback_errors))
        raise
    finally:
        retained = {record[0] for record in saved.values() if record is not None} if preserve_snapshots else set()
        cleanup = [tmp for tmp in scratch if tmp not in retained]
        for tmp in cleanup:
            if tmp.exists():
                tmp.unlink()


def main():
    parser = argparse.ArgumentParser(description="Install or restore one qualified exact-host darktable library pair")
    parser.add_argument("action", choices=("install", "restore"))
    parser.add_argument("--app-root", required=True, type=Path)
    parser.add_argument("--backup-root", required=True, type=Path,
                        help="external directory outside app-root; kept outside loader paths")
    parser.add_argument("--host-manifest", required=True, type=Path)
    parser.add_argument("--package-root", type=Path,
                        help="staged pair plus PACKAGE_MANIFEST.json (install only)")
    args = parser.parse_args()
    app = args.app_root.resolve(strict=True)
    backup = args.backup_root.resolve(strict=False)
    if backup == app or app in backup.parents:
        raise Refusal("backup-root must be outside app-root and its loader paths")
    manifest = load(args.host_manifest)
    if manifest.get("schema_version") != 1 or not manifest.get("host_id"):
        raise Refusal("unsupported exact-host manifest")
    original = pair_records(manifest, "original")
    promoted = pair_records(manifest, "promoted")
    check_host_unchanged(app, manifest)
    state = classify(app, {"original": original, "promoted": promoted})

    if args.action == "install":
        if not args.package_root:
            raise Refusal("--package-root is required for install")
        package = args.package_root.resolve(strict=True)
        package_manifest_path = package / "PACKAGE_MANIFEST.json"
        package_pair(package, promoted)
        require_qualification(args.host_manifest, manifest, package_manifest_path)
        if state == "promoted":
            backup_inventory(backup, original)
            print("matching pair already installed; exact external backup verified")
            return 0
        if backup.exists():
            backup_inventory(backup, original)
        else:
            save_backup(app, backup, original)
        replace_pair(app, promoted, package, {"original": original, "promoted": promoted}, "promoted")
        print("installed qualified exact-host colorin/core pair; executable and dependencies verified unchanged")
        return 0

    if not backup.is_dir():
        raise Refusal("external original-pair backup is missing")
    backup_inventory(backup, original)
    if state == "original":
        print("original pair already restored; external backup verified")
        return 0
    replace_pair(app, original, backup, {"original": original, "promoted": promoted}, "original")
    print("restored exact original pair; executable and dependencies verified unchanged")
    return 0


try:
    raise SystemExit(main())
except (Refusal, OSError) as exc:
    print(f"install.sh: refused: {exc}", file=sys.stderr)
    raise SystemExit(2)
PY
