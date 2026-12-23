"""Focused tests for source materialization safety; no production tree is touched."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

TOOL_DIR = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOL_DIR))
import prepare  # noqa: E402
import build as build_tool  # noqa: E402
import package as package_tool  # noqa: E402
import unpack_inno  # noqa: E402


HOST_PATHS = (
    "src/iop/colorin.c",
    "src/iop/CMakeLists.txt",
    "src/develop/pixelpipe_hb.h",
    "src/develop/pixelpipe_hb.c",
    "src/develop/develop.c",
    "src/common/file_location.c",
    "src/common/darktable.c",
    "src/common/dbus.c",
    "tools/get_git_version_string.sh",
)
HELPERS = (
    "nikon_scene.c",
    "nikon_scene.h",
    "nikon_nef.c",
    "nikon_nef.h",
    "nikon_scene_data.h",
)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git(*args: str, cwd: Path) -> str:
    return subprocess.run(["git", *args], cwd=cwd, text=True, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.strip()


class PrepareToolTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="nikon-prepare-test-")
        self.root = Path(self.temp.name)
        self.repo = self.root / "source"
        self.project = self.root / "project"
        self.repo.mkdir()
        self.project.mkdir()
        git("init", "-q", cwd=self.repo)
        git("config", "user.name", "Tooling Test", cwd=self.repo)
        git("config", "user.email", "tooling@example.invalid", cwd=self.repo)
        for rel in HOST_PATHS:
            path = self.repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"baseline: {rel}\n", encoding="utf-8")
        git("add", *HOST_PATHS, cwd=self.repo)
        git("commit", "-qm", "synthetic pinned source", cwd=self.repo)
        self.commit = git("rev-parse", "HEAD", cwd=self.repo)

        helper_dir = self.project / "src"
        helper_dir.mkdir(parents=True)
        inputs = []
        for name in HELPERS:
            path = helper_dir / name
            path.write_text(f"synthetic helper {name}\n", encoding="utf-8")
            inputs.append({"path": f"src/{name}", "sha256": digest(path)})
        data = helper_dir / "data.json"
        data.write_text('{"source":"synthetic"}\n', encoding="utf-8")
        generator = helper_dir / "generate_data.py"
        generator.write_text("# synthetic generator input\n", encoding="utf-8")

        for rel in HOST_PATHS:
            path = self.repo / rel
            path.write_text(path.read_text(encoding="utf-8").replace("baseline", "promoted"), encoding="utf-8")
        patch_bytes = subprocess.run(["git", "diff", "--binary", "HEAD", "--", *HOST_PATHS],
                                     cwd=self.repo, check=True, stdout=subprocess.PIPE).stdout
        self.patch_path = helper_dir / "darktable-5.8.0.patch"
        self.patch_path.write_bytes(patch_bytes)
        git("checkout", "--", *HOST_PATHS, cwd=self.repo)
        self.manifest_path = helper_dir / "SOURCE_MANIFEST.json"
        self.manifest = {
            "schema_version": 1,
            "upstream": {"url": "", "commit": self.commit},
            "submodules": [],
            "inputs": inputs,
            "generator_inputs": [
                {"path": "src/data.json", "sha256": digest(data)},
                {"path": "src/generate_data.py", "sha256": digest(generator)},
            ],
            "patch": {
                "path": "src/darktable-5.8.0.patch",
                "sha256": digest(self.patch_path),
                "managed_paths": list(HOST_PATHS),
            },
        }
        self._write_manifest()

    def tearDown(self) -> None:
        self.temp.cleanup()

    def _write_manifest(self) -> None:
        self.manifest_path.write_text(json.dumps(self.manifest, indent=2) + "\n", encoding="utf-8")

    def test_prepare_is_repeatable_and_recognizes_managed_files(self) -> None:
        first = prepare.prepare(self.repo, self.manifest_path)
        self.assertFalse(first["already_prepared"])
        patch = self.patch_path.read_bytes()
        self.assertEqual(prepare._diff(self.repo), patch)
        for name in HELPERS:
            self.assertEqual((self.repo / "src/iop" / name).read_bytes(),
                             (self.project / "src" / name).read_bytes())
        receipt = self.repo / ".nikon-promotion-receipt.json"
        receipt_bytes = receipt.read_bytes()
        second = prepare.prepare(self.repo, self.manifest_path)
        self.assertTrue(second["already_prepared"])
        self.assertEqual(receipt.read_bytes(), receipt_bytes)

    def test_validated_generator_manifest_refresh_replaces_receipt_without_source_writes(self) -> None:
        prepare.prepare(self.repo, self.manifest_path)
        receipt_path = self.repo / ".nikon-promotion-receipt.json"
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        old_manifest_hash = receipt["manifest_sha256"]
        receipt["build"] = {"toolchain": "stale synthetic build"}
        receipt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n", encoding="utf-8")

        generator = self.project / "src/generate_data.py"
        generator.write_text("# refreshed, hash-verified generator input\n", encoding="utf-8")
        self.manifest["generator_inputs"][1]["sha256"] = digest(generator)
        self._write_manifest()
        patch_before = prepare._diff(self.repo)
        result = prepare.prepare(self.repo, self.manifest_path)
        refreshed = json.loads(receipt_path.read_text(encoding="utf-8"))

        self.assertTrue(result["already_prepared"])
        self.assertNotEqual(refreshed["manifest_sha256"], old_manifest_hash)
        self.assertEqual(refreshed["manifest_sha256"], digest(self.manifest_path))
        self.assertIsNone(refreshed["build"])
        self.assertEqual(prepare._diff(self.repo), patch_before)

    def test_unaccounted_host_edit_refuses_without_overwriting(self) -> None:
        prepare.prepare(self.repo, self.manifest_path)
        path = self.repo / "src/iop/colorin.c"
        path.write_text(path.read_text(encoding="utf-8") + "local unaccounted edit\n", encoding="utf-8")
        before = path.read_bytes()
        with self.assertRaisesRegex(prepare.PreparationError, "not exactly the pinned patch"):
            prepare.prepare(self.repo, self.manifest_path)
        self.assertEqual(path.read_bytes(), before)

    def test_unaccounted_path_refuses(self) -> None:
        path = self.repo / "src/iop/other.c"
        path.write_text("local edit\n", encoding="utf-8")
        with self.assertRaisesRegex(prepare.PreparationError, "unaccounted local changes"):
            prepare.prepare(self.repo, self.manifest_path)

    def test_tampered_helper_and_patch_are_detected(self) -> None:
        prepare.prepare(self.repo, self.manifest_path)
        target = self.repo / "src/iop/nikon_scene.c"
        target.write_text("altered helper\n", encoding="utf-8")
        with self.assertRaisesRegex(prepare.PreparationError, "prepared helper differs"):
            prepare.prepare(self.repo, self.manifest_path)
        self.manifest["inputs"][0]["sha256"] = "0" * 64
        self._write_manifest()
        with self.assertRaisesRegex(prepare.PreparationError, "SHA-256 mismatch"):
            prepare.prepare(self.repo, self.manifest_path)

    def test_wrong_source_pin_refuses_before_mutation(self) -> None:
        self.manifest["upstream"]["commit"] = "1" * 40
        self._write_manifest()
        with self.assertRaisesRegex(prepare.PreparationError, "required upstream commit"):
            prepare.prepare(self.repo, self.manifest_path)
        self.assertFalse((self.repo / "src/iop/nikon_scene.c").exists())

    def test_manifest_path_escape_is_rejected(self) -> None:
        self.manifest["inputs"][0]["path"] = "../../outside.c"
        self._write_manifest()
        with self.assertRaisesRegex(prepare.PreparationError, "manifest path must be relative"):
            prepare.prepare(self.repo, self.manifest_path)


class WindowsSdkTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="nikon-sdk-test-")
        self.prefix = Path(self.temp.name) / "prefix"
        self.prefix.mkdir()
        self.lock_path = Path(self.temp.name) / "sdk.lock.json"
        self.manifest = {
            "schema_version": 1,
            "profile": build_tool.WINDOWS_PROFILE,
            "components": [{"name": "synthetic development fixture", "version": "test"}],
            "files": [],
        }
        for name in ("include/exiv2/exiv2.hpp", "lib/libexiv2.dll.a",
                     "lib/pkgconfig/exiv2.pc", "lib/cmake/OpenEXR/OpenEXRConfig.cmake"):
            path = self.prefix / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("synthetic SDK file: " + name, encoding="utf-8")
            self.manifest["files"].append({"path": name, "sha256": digest(path)})
        self.write_manifest()
        self.lock_path.write_text(json.dumps({key: self.manifest[key]
                                              for key in ("schema_version", "profile", "components")}),
                                  encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write_manifest(self) -> None:
        (self.prefix / "SDK_MANIFEST.json").write_text(json.dumps(self.manifest), encoding="utf-8")

    def test_sdk_record_binds_the_verified_manifest(self) -> None:
        record = build_tool._windows_sdk(self.prefix, self.lock_path)
        self.assertEqual(record["manifest_sha256"], digest(self.prefix / "SDK_MANIFEST.json"))
        self.assertEqual(record["components"], self.manifest["components"])

    def test_modified_sdk_file_is_refused(self) -> None:
        (self.prefix / "include/exiv2/exiv2.hpp").write_text("changed header", encoding="utf-8")
        with self.assertRaisesRegex(build_tool.BuildError, "SDK file SHA-256 mismatch"):
            build_tool._windows_sdk(self.prefix, self.lock_path)

    def test_sdk_path_escape_is_refused_before_reading(self) -> None:
        self.manifest["files"][0]["path"] = "../outside.hpp"
        self.write_manifest()
        with self.assertRaisesRegex(build_tool.BuildError, "unsafe or duplicate SDK path"):
            build_tool._windows_sdk(self.prefix, self.lock_path)

    def test_unaccounted_sdk_header_is_refused(self) -> None:
        (self.prefix / "include/exiv2/unaccounted.hpp").write_text("extra header", encoding="utf-8")
        with self.assertRaisesRegex(build_tool.BuildError, "unaccounted or missing files"):
            build_tool._windows_sdk(self.prefix, self.lock_path)

    def test_relabelled_sdk_version_is_refused(self) -> None:
        self.manifest["components"][0]["version"] = "different"
        self.write_manifest()
        with self.assertRaisesRegex(build_tool.BuildError, "component inventory differs"):
            build_tool._windows_sdk(self.prefix, self.lock_path)

    def test_toolchain_must_match_the_lock(self) -> None:
        gcc, cmake = "mingw-w64-ucrt-x86_64-gcc", "mingw-w64-ucrt-x86_64-cmake"
        lock = json.loads(self.lock_path.read_text(encoding="utf-8"))
        with self.assertRaisesRegex(build_tool.BuildError, "names no toolchain packages"):
            build_tool._check_toolchain(f"{gcc} 16.2.0-7\n", self.lock_path)
        lock["toolchain"] = {gcc: "16.2.0-7", cmake: "4.5.2-1"}
        self.lock_path.write_text(json.dumps(lock), encoding="utf-8")
        installed = f"bash 5.3-1\n{gcc} 16.2.0-7\n{cmake} 4.5.2-1\n"
        self.assertEqual(build_tool._check_toolchain(installed, self.lock_path), 2)
        for changed, message in ((installed.replace("16.2.0-7", "16.2.0-6"), "gcc 16.2.0-6 .locked 16.2.0-7"),
                                 (f"{gcc} 16.2.0-7\n", "cmake absent .locked 4.5.2-1"),
                                 (installed + "mingw-w64-ucrt-x86_64-extra 1-1\n", "extra 1-1 .locked absent")):
            with self.assertRaisesRegex(build_tool.BuildError, message):
                build_tool._check_toolchain(changed, self.lock_path)

    def test_the_tracked_lock_pins_the_windows_profile(self) -> None:
        lock = json.loads((TOOL_DIR / "windows-sdk.lock.json").read_text(encoding="utf-8"))
        self.assertEqual(lock["profile"], build_tool.WINDOWS_PROFILE)
        self.assertEqual(lock["toolchain"]["mingw-w64-ucrt-x86_64-gcc"], "16.2.0-7")

    def test_reproducible_flags_hide_every_local_path(self) -> None:
        flags = build_tool._reproducible_flags({"/sdk": "C:/x/sdk", "/darktable/source": "C:/x/src"})
        self.assertIn("-DCMAKE_C_FLAGS=-ffile-prefix-map=C:/x/sdk=/sdk -ffile-prefix-map=C:/x/src=/darktable/source",
                      flags)
        self.assertIn("-DCMAKE_MODULE_LINKER_FLAGS=-Wl,--no-insert-timestamp", flags)
        with self.assertRaisesRegex(build_tool.BuildError, "must not contain spaces"):
            build_tool._reproducible_flags({"/sdk": "C:/x y/sdk"})


class InstallerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="nikon-installer-test-")
        self.root = Path(self.temp.name)
        self.app = self.root / "app"
        self.package = self.root / "package"
        self.backup = self.root / "backup" / "windows-exact"
        self.app.mkdir()
        self.package.mkdir()
        self.tool = Path(__file__).resolve().parents[1] / "tools/install.sh"
        self.paths = {
            "core": "bin/libdarktable.dll",
            "colorin": "lib/darktable/plugins/libcolorin.dll",
            "gui": "bin/darktable.exe",
            "cli": "bin/darktable-cli.exe",
            "dep": "bin/libdarktable.dll.a",
        }
        self.original = {}
        self.promoted = {}
        for name in ("core", "colorin"):
            old = f"original binary {name}".encode()
            new = f"promoted binary {name}".encode()
            self._write(self.app, self.paths[name], old)
            self._write(self.package, self.paths[name], new)
            self.original[name] = {"path": self.paths[name], "sha256": hashlib.sha256(old).hexdigest()}
            self.promoted[name] = {"path": self.paths[name], "sha256": hashlib.sha256(new).hexdigest()}
        self.host_frozen = []
        for name in ("gui", "cli", "dep"):
            content = f"unchanged {name}".encode()
            self._write(self.app, self.paths[name], content)
            self.host_frozen.append({"path": self.paths[name], "sha256": hashlib.sha256(content).hexdigest()})
        (self.package / "PACKAGE_MANIFEST.json").write_text(json.dumps({
            "schema_version": 1,
            "build_status": "candidate",
            "files": {name: record for name, record in self.promoted.items()},
        }), encoding="utf-8")
        self.qualification_status = "qualified"
        self.include_qualification = True
        self.host_manifest = self.root / "host.json"
        self._write_manifest()

    def tearDown(self) -> None:
        self.temp.cleanup()

    @staticmethod
    def _write(root: Path, relative: str, content: bytes) -> None:
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def _write_manifest(self) -> None:
        manifest = {
            "schema_version": 1,
            "host_id": "synthetic-windows-test",
            "executables": self.host_frozen[:2],
            "dependencies": self.host_frozen[2:],
            "pair": {"original": self.original, "promoted": self.promoted},
        }
        if self.include_qualification:
            evidence = {}
            for check in ("loader", "cli", "gui"):
                rel = f"evidence/{check}.json"
                content = f"synthetic {check} test evidence".encode()
                self._write(self.root, rel, content)
                evidence[check] = {"result": "pass", "path": rel,
                                   "sha256": hashlib.sha256(content).hexdigest()}
            manifest["qualification"] = {
                "status": self.qualification_status,
                "host_id": manifest["host_id"],
                "package_manifest_sha256": digest(self.package / "PACKAGE_MANIFEST.json"),
                "evidence": evidence,
            }
        self.host_manifest.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    def _run_installer(self, action: str, *, package: bool = False, backup: Path | None = None,
                       failure_mode: str | None = None):
        args = ["bash", str(self.tool), action, "--app-root", str(self.app),
                "--backup-root", str(backup or self.backup), "--host-manifest", str(self.host_manifest)]
        if package:
            args += ["--package-root", str(self.package)]
        env = None
        if failure_mode:
            hook_dir = self.root / "python-hooks"
            hook_dir.mkdir(exist_ok=True)
            (hook_dir / "sitecustomize.py").write_text(
                "import os\nfrom pathlib import Path\n"
                "import shutil\n"
                f"_copy_mode = {failure_mode!r}\n"
                "_copy2 = shutil.copy2\n"
                "def _injected_copy2(src, dst, *args, **kwargs):\n"
                "    if _copy_mode == 'copy-failure' and Path(dst).name.startswith('.nikon-pair-'):\n"
                "        raise OSError('injected temporary-copy failure')\n"
                "    return _copy2(src, dst, *args, **kwargs)\n"
                "shutil.copy2 = _injected_copy2\n"
                "_replace = os.replace\n_count = 0\n"
                "def _injected_replace(src, dst):\n"
                "    global _count\n    _count += 1\n"
                f"    mode = {failure_mode!r}\n"
                "    if mode == 'second-replacement' and _count == 2:\n"
                "        raise OSError('injected second replacement failure')\n"
                "    result = _replace(src, dst)\n"
                "    if (mode == 'post-verification' and _count == 1 and "
                "Path(dst).name == 'libdarktable.dll' and "
                "not Path(src).name.startswith('.nikon-pair-before-')):\n"
                "        Path(dst).write_bytes(b'injected post-copy corruption')\n"
                "    return result\n"
                "os.replace = _injected_replace\n", encoding="utf-8")
            env = os.environ.copy()
            env["PYTHONPATH"] = str(hook_dir) + os.pathsep + env.get("PYTHONPATH", "")
        return subprocess.run(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              check=False, env=env)

    def test_install_restore_and_idempotence_preserve_host_executable_and_dependency(self) -> None:
        installed = self._run_installer("install", package=True)
        self.assertEqual(installed.returncode, 0, installed.stderr)
        for name, item in self.promoted.items():
            self.assertEqual(digest(self.app / item["path"]), item["sha256"])
        for item in self.host_frozen:
            self.assertEqual(digest(self.app / item["path"]), item["sha256"])
        self.assertEqual(digest(self.backup / self.original["core"]["path"]), self.original["core"]["sha256"])
        self.assertEqual(self._run_installer("install", package=True).returncode, 0)
        restored = self._run_installer("restore")
        self.assertEqual(restored.returncode, 0, restored.stderr)
        for name, item in self.original.items():
            self.assertEqual(digest(self.app / item["path"]), item["sha256"])
        for item in self.host_frozen:
            self.assertEqual(digest(self.app / item["path"]), item["sha256"])

    def test_mixed_and_unknown_pairs_refuse_without_mutation(self) -> None:
        self._write(self.app, self.paths["core"], b"promoted binary core")
        before = (self.app / self.paths["core"]).read_bytes()
        result = self._run_installer("install", package=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("mixed or unknown", result.stderr)
        self.assertEqual((self.app / self.paths["core"]).read_bytes(), before)
        self.assertFalse(self.backup.exists())

    def test_restore_refuses_edited_promoted_pair(self) -> None:
        self.assertEqual(self._run_installer("install", package=True).returncode, 0)
        target = self.app / self.paths["colorin"]
        target.write_bytes(b"user edit")
        before = target.read_bytes()
        result = self._run_installer("restore")
        self.assertEqual(result.returncode, 2)
        self.assertIn("mixed or unknown", result.stderr)
        self.assertEqual(target.read_bytes(), before)

    def test_backup_must_be_outside_loader_root(self) -> None:
        result = self._run_installer("install", package=True, backup=self.app / "backup")
        self.assertEqual(result.returncode, 2)
        self.assertIn("outside app-root", result.stderr)
        self.assertEqual(digest(self.app / self.original["core"]["path"]), self.original["core"]["sha256"])

    def test_unqualified_or_unbound_candidate_refuses_before_mutation(self) -> None:
        for status in ("candidate", "unsupported"):
            self.qualification_status = status
            self._write_manifest()
            result = self._run_installer("install", package=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn("not qualified", result.stderr)
            self.assertFalse(self.backup.exists())
            self.assertEqual(digest(self.app / self.original["core"]["path"]),
                             self.original["core"]["sha256"])
        self.qualification_status = "qualified"
        self._write_manifest()
        self.include_qualification = False
        self._write_manifest()
        missing = self._run_installer("install", package=True)
        self.assertEqual(missing.returncode, 2)
        self.assertIn("not qualified", missing.stderr)
        self.assertFalse(self.backup.exists())

    def test_qualification_must_bind_exact_package_manifest(self) -> None:
        manifest = json.loads(self.host_manifest.read_text(encoding="utf-8"))
        manifest["qualification"]["package_manifest_sha256"] = "0" * 64
        self.host_manifest.write_text(json.dumps(manifest), encoding="utf-8")
        result = self._run_installer("install", package=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("qualified package manifest", result.stderr)
        self.assertFalse(self.backup.exists())

    def test_unsupported_pair_can_still_be_restored(self) -> None:
        self.assertEqual(self._run_installer("install", package=True).returncode, 0)
        self.qualification_status = "unsupported"
        self._write_manifest()
        restored = self._run_installer("restore")
        self.assertEqual(restored.returncode, 0, restored.stderr)
        for name, item in self.original.items():
            self.assertEqual(digest(self.app / item["path"]), item["sha256"])

    def test_replacement_failures_restore_exact_original_pair(self) -> None:
        for mode in ("copy-failure", "second-replacement", "post-verification"):
            result = self._run_installer("install", package=True, failure_mode=mode)
            self.assertEqual(result.returncode, 2, result.stderr)
            for name, item in self.original.items():
                self.assertEqual(digest(self.app / item["path"]), item["sha256"])
            self.assertEqual(list(self.app.rglob(".nikon-pair-*.tmp")), [])
            self.assertEqual(list(self.app.rglob(".nikon-pair-before-*.tmp")), [])

    @unittest.skipUnless(shutil.which("powershell.exe") and shutil.which("wslpath"),
                         "Windows PowerShell interop is not available")
    def test_powershell_install_restore_with_unicode_app_path(self) -> None:
        # Put the synthetic fixture on a Windows-visible drive for PowerShell interop.
        with tempfile.TemporaryDirectory(prefix="nikon-ps-installer-", dir=Path(__file__).resolve().parents[1]) as tmp:
            root = Path(tmp)
            app = root / "Z7 Δ app"
            package = root / "package"
            backup = root / "external-backup"
            app.mkdir()
            package.mkdir()
            pair = {"original": {}, "promoted": {}}
            for name, rel in (("core", "bin/libdarktable.dll"),
                              ("colorin", "lib/darktable/plugins/libcolorin.dll")):
                old, new = f"old {name}".encode(), f"new {name}".encode()
                self._write(app, rel, old)
                self._write(package, rel, new)
                pair["original"][name] = {"path": rel, "sha256": hashlib.sha256(old).hexdigest()}
                pair["promoted"][name] = {"path": rel, "sha256": hashlib.sha256(new).hexdigest()}
            frozen = []
            for rel, data in (("bin/darktable.exe", b"GUI unchanged"),
                              ("bin/darktable-cli.exe", b"CLI unchanged"),
                              ("bin/zlib1.dll", b"dependency unchanged")):
                self._write(app, rel, data)
                frozen.append({"path": rel, "sha256": hashlib.sha256(data).hexdigest()})
            (package / "PACKAGE_MANIFEST.json").write_text(json.dumps({
                "schema_version": 1,
                "build_status": "candidate",
                "files": pair["promoted"],
            }), encoding="utf-8")
            evidence = {}
            for check in ("loader", "cli", "gui"):
                rel = f"evidence/{check}.json"
                content = f"synthetic {check} test evidence".encode()
                self._write(root, rel, content)
                evidence[check] = {"result": "pass", "path": rel,
                                   "sha256": hashlib.sha256(content).hexdigest()}
            host = root / "host.json"
            host.write_text(json.dumps({
                "schema_version": 1,
                "host_id": "synthetic-windows-unicode",
                "executables": frozen[:2],
                "dependencies": frozen[2:],
                "pair": pair,
                "qualification": {
                    "status": "qualified",
                    "host_id": "synthetic-windows-unicode",
                    "package_manifest_sha256": digest(package / "PACKAGE_MANIFEST.json"),
                    "evidence": evidence,
                },
            }), encoding="utf-8")

            def winpath(path: Path) -> str:
                return subprocess.run(["wslpath", "-w", str(path)], check=True, text=True,
                                      stdout=subprocess.PIPE).stdout.strip()

            script = Path(__file__).resolve().parents[1] / "tools/install.ps1"
            common = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                      "-File", winpath(script)]
            args = common + ["install", "-AppRoot", winpath(app), "-BackupRoot", winpath(backup),
                             "-HostManifest", winpath(host), "-PackageRoot", winpath(package)]
            installed = subprocess.run(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(installed.returncode, 0, installed.stderr or installed.stdout)
            for item in pair["promoted"].values():
                self.assertEqual(digest(app / item["path"]), item["sha256"])
            for item in frozen:
                self.assertEqual(digest(app / item["path"]), item["sha256"])

            restored = subprocess.run(common + ["restore", "-AppRoot", winpath(app),
                                               "-BackupRoot", winpath(backup),
                                               "-HostManifest", winpath(host)],
                                      text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(restored.returncode, 0, restored.stderr or restored.stdout)
            for item in pair["original"].values():
                self.assertEqual(digest(app / item["path"]), item["sha256"])
            for item in frozen:
                self.assertEqual(digest(app / item["path"]), item["sha256"])

            installed = subprocess.run(args, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(installed.returncode, 0, installed.stderr or installed.stdout)
            edited = app / pair["promoted"]["colorin"]["path"]
            edited.write_bytes(b"manual edit after install")
            before = edited.read_bytes()
            refused = subprocess.run(common + ["restore", "-AppRoot", winpath(app),
                                               "-BackupRoot", winpath(backup),
                                               "-HostManifest", winpath(host)],
                                     text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(refused.returncode, 2)
            self.assertIn("mixed or unknown", refused.stderr)
            self.assertEqual(edited.read_bytes(), before)


class BuildVersionTests(unittest.TestCase):
    def test_build_refuses_source_build_stage_overlap_before_mutation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nikon-build-path-test-") as tmp:
            root = Path(tmp)
            source = root / "source"
            source.mkdir()
            cases = (
                (source / "nested-build", root / "stage"),
                (root / "build", source / "nested-stage"),
                (root / "shared", root / "shared/stage"),
            )
            for build_dir, stage in cases:
                with self.subTest(build=build_dir, stage=stage):
                    with self.assertRaisesRegex(build_tool.BuildError, "paths must be separate"):
                        build_tool.build(source, build_dir, stage, "linux", None,
                                         root / "missing-manifest.json", None)
            self.assertEqual(list(source.iterdir()), [])

    def test_package_manifest_names_no_local_folder(self) -> None:
        record = {"toolchain": "msys2", "source": "/local/src", "build_directory": "/local/build",
                  "windows_sdk": {"prefix": "/local/sdk", "manifest_sha256": "0" * 64}}
        public = build_tool._public_record(record)
        self.assertNotIn("/local/", json.dumps(public))
        self.assertEqual(public, {"toolchain": "msys2", "windows_sdk": {"manifest_sha256": "0" * 64}})
        self.assertEqual(record["windows_sdk"]["prefix"], "/local/sdk")

    def test_stale_version_invalidation_removes_only_version_object_and_core(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nikon-version-build-test-") as tmp:
            build_dir = Path(tmp)
            bin_dir = build_dir / "bin"
            object_dir = bin_dir / "CMakeFiles/lib_darktable.dir"
            object_dir.mkdir(parents=True)
            generated = bin_dir / "version_gen.c"
            generated.write_text('const char darktable_package_version[] = "5.8.0+nikon.1";\n', encoding="ascii")
            core = bin_dir / "libdarktable.dll"
            core.write_bytes(b"binary unknown-version")
            obj = object_dir / "version_gen.c.obj"
            obj.write_bytes(b"synthetic stale object")

            version = build_tool._embedded_darktable_version(build_dir, windows=True)
            self.assertEqual(version, "5.8.0+nikon.1")
            self.assertFalse(core.exists())
            self.assertFalse(obj.exists())
            self.assertTrue(generated.exists())


class PackageTests(unittest.TestCase):
    """A package of a few small files, against a record made for them."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="nikon-package-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.official, self.stage, self.output = (self.root / name for name in ("official", "stage", "output"))
        core, colorin = "bin/libdarktable.dll", "lib/darktable/plugins/libcolorin.dll"
        plain = ["bin/darktable.exe", "share/data.txt", *package_tool.LEFT_OUT]
        for name in [*plain, core, colorin]:
            InstallerTests._write(self.official, name, f"official {name}".encode())
        for name in (core, colorin):
            InstallerTests._write(self.stage, name, f"changed {name}".encode())
        listed = [{"path": name, "sha256": digest(self.official / name)} for name in plain]
        record = self.root / "host.json"
        record.write_text(json.dumps({
            "executables": listed[:1], "dependencies": listed[1:],
            "pair": {"promoted": {key: {"path": name, "sha256": digest(self.stage / name)}
                                  for key, name in (("core", core), ("colorin", colorin))}}}), encoding="utf-8")
        patcher = mock.patch.object(package_tool, "HOST_RECORD", record)
        patcher.start()
        self.addCleanup(patcher.stop)

    def build(self) -> Path:
        return package_tool.build(self.official, self.stage, self.output)

    def test_the_package_holds_exactly_what_the_record_and_the_additions_say(self) -> None:
        archive = self.build()
        found = package_tool.contents(archive)
        self.assertEqual(package_tool.compare(found), [])
        self.assertFalse(package_tool.LEFT_OUT & found.keys())
        self.assertEqual(found["bin/libdarktable.dll"], digest(self.stage / "bin/libdarktable.dll"))
        with zipfile.ZipFile(archive) as opened:
            opened.extractall(self.root / "unpacked")
        self.assertEqual(package_tool.contents(self.root / "unpacked" / package_tool.NAME), found)
        first = archive.read_bytes()
        archive.unlink()
        self.assertEqual(self.build().read_bytes(), first)

    def test_a_file_that_is_not_the_recorded_one_stops_the_build(self) -> None:
        InstallerTests._write(self.official, "share/data.txt", b"edited")
        with self.assertRaisesRegex(package_tool.PackageError, "not the recorded file: share/data.txt"):
            self.build()
        self.assertEqual(list(self.output.iterdir()), [])

    def test_check_names_missing_changed_and_added_files(self) -> None:
        found = package_tool.contents(self.build())
        del found["share/data.txt"]
        found["bin/darktable.exe"] = "0" * 64
        found["bin/other.dll"] = "0" * 64
        self.assertEqual(package_tool.compare(found), ["missing: share/data.txt", "not expected: bin/other.dll",
                                                       "changed: bin/darktable.exe"])

    def test_the_added_texts_have_no_open_field_or_local_link(self) -> None:
        for name, source in package_tool.ADDED.items():
            data = package_tool.added_file(source)
            if name.endswith(".css"):
                continue
            with self.subTest(name=name):
                self.assertNotRegex(data.decode("utf-8"), r"@[A-Z]+@|\]\((?!https://)|\[\[release")
                self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))
        self.assertTrue(package_tool.added_file("package/darktable-nikon.cmd").isascii())


def _inno_encode(buf: bytearray, addr_offset: int) -> None:
    """The compiler's direction of Inno's TransformCallInstructions, for one buffer."""
    if len(buf) < 5:
        return
    limit, i = len(buf) - 4, 0
    while i < limit:
        if buf[i] in (0xE8, 0xE9):
            i += 1
            if buf[i + 3] in (0x00, 0xFF):
                addr = (addr_offset + i + 4) & 0xFFFFFF
                rel = buf[i] | (buf[i + 1] << 8) | (buf[i + 2] << 16)
                if rel & 0x800000:
                    buf[i + 3] ^= 0xFF
                rel = (rel + addr) & 0xFFFFFFFF
                buf[i:i + 3] = bytes((rel & 0xFF, (rel >> 8) & 0xFF, (rel >> 16) & 0xFF))
            i += 4
        else:
            i += 1


class InnoUnpackTests(unittest.TestCase):
    """The installer reader; a full synthetic installer is not built here."""

    def test_call_filter_round_trips_per_buffer(self) -> None:
        import random
        rng = random.Random(562)
        original = bytearray(rng.getrandbits(8) for _ in range(3 * unpack_inno.FILE_BUFFER + 77))
        for _ in range(4000):  # plant call/jump opcodes with both high-byte forms
            at = rng.randrange(len(original) - 5)
            original[at] = rng.choice((0xE8, 0xE9))
            original[at + 4] = rng.choice((0x00, 0xFF))
        encoded = bytearray(original)
        for offset in range(0, len(encoded), unpack_inno.FILE_BUFFER):
            piece = encoded[offset:offset + unpack_inno.FILE_BUFFER]
            _inno_encode(piece, offset)
            encoded[offset:offset + unpack_inno.FILE_BUFFER] = piece
        self.assertNotEqual(encoded, original)
        for offset in range(0, len(encoded), unpack_inno.FILE_BUFFER):
            piece = encoded[offset:offset + unpack_inno.FILE_BUFFER]
            unpack_inno.undo_call_filter(piece, offset)
            encoded[offset:offset + unpack_inno.FILE_BUFFER] = piece
        self.assertEqual(encoded, original)

    def test_refuses_input_without_a_valid_offset_table(self) -> None:
        with self.assertRaises(unpack_inno.UnpackError):
            unpack_inno.parse(b"MZ" + bytes(4096))
        forged = bytearray(b"MZ" + bytes(256) + unpack_inno.OFFSET_TABLE_ID + bytes(52) + bytes(256))
        with self.assertRaises(unpack_inno.UnpackError):  # ID present, CRC wrong
            unpack_inno.parse(bytes(forged))

    def test_refuses_other_setup_versions(self) -> None:
        import struct
        import zlib
        body = bytearray(4096)
        body[1024:1024 + 29] = b"Inno Setup Setup Data (6.4.0)"
        fields = struct.pack("<IqqIiqqI", 2, len(body), 0, 0, 0, 1024, 2048, 0)
        table = unpack_inno.OFFSET_TABLE_ID + fields
        table += struct.pack("<I", zlib.crc32(table) & 0xFFFFFFFF)
        body[100:100 + len(table)] = table
        with self.assertRaisesRegex(unpack_inno.UnpackError, "6.4.0"):
            unpack_inno.parse(bytes(body))


if __name__ == "__main__":
    unittest.main()
