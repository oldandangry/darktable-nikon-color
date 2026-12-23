#!/usr/bin/env python3
"""Check the version-9 cameras on a Linux darktable, with the Z 8 switched on and off.

The host under test holds the pair built from this folder, whose reader
accepts the Z 8 (NIKON_NEF_ADMIT_Z8 is 1) and the other version-9 models. This
check builds a test-only refusing ``colorin``: it recompiles ``nikon_nef.c``
with the build tree's own compile command plus ``-DNIKON_NEF_ADMIT_Z8=0`` and
links it with the tree's other ``colorin`` objects by the tree's own link
command. It installs that module in a private copy of the host. Then, for each
version-9 NEF (a private copy, so no sidecar is read):

1. a stock export on the refusing host gives the import's history;
2. for a Z 8 file only, on the refusing host, a Nikon-on history under "as
   shot" white balance stops with the terminal error and writes no file; the
   switch does not affect the other models;
3. on the host under test, the same history exports at full resolution. "As
   shot" applies darktable's own multipliers and ignores the stored ones, which
   the check makes wrong; those reaching colorin must give the NEF's Q9 key.
   Every ``colorin`` call is captured by the external hook and compared with
   the independent reference (``compare_capture.py``) within
   2e-6 + 2e-6 |reference|; the captured and exported sizes must equal the
   NEF's visible size through LibRaw, oriented, less the host's crop
   (``geometry.py``). For a file recorded in ``fixtures/nikon_states.json``
   the reference's blend level must be the one Nikon's own software chose;
4. on the host under test, white balance other than as shot exports the same
   way: manual gains (927/642), a zero red gain (which gives no Q9 key) and
   disabled white balance. The reference selects at the as-shot key with the
   manual code 3, and for a recorded file its level must be the recorded
   manual one;
5. on the host under test with Nikon off, the export's pixels equal the
   refusing host's stock export. The stock modules are not deterministic run
   to run on every file, so fresh exports alternate on the two hosts, up to
   three each, until one pair is equal (``nikon_off_parity``).

With ``--v8-nef``, a version-8 NEF at its as-shot gains runs on both hosts.
The stock modules before ``colorin`` do not always deliver the same bytes from
run to run, so the refusing run replays the first run's captured ``colorin``
input (the capture hook's ``NIKON_HOST_REPLAY_INPUT``): every call must take
it, and its output must be bit-identical to the first run's. Both runs must
match the reference.

The as-shot -> changed -> restored sequence without a recommit needs a live
pipe; ``check_gui.py --version9`` runs it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys

import numpy as np
from PIL import Image

from buffers import remove_spent
from check_host import PARAMS_VERSION, activate_history, compile_hook, emit_parameters
from check_wb_images import (checkpoint_database, cli_environment, key_of, patch_temperature,
                             prepare_private_database, reference_check,
                             run_cli, temperature_seed, update_temperature_history)
from geometry import expected_size as host_size
from reference.nef import read_nef, sha256
from reference.scene import MANUAL_AUXILIARY
import version9_files

COLORIN_SO = "lib/darktable/plugins/libcolorin.so"
INSTALLED_RUNPATH = b"$ORIGIN/.."
NEF_OBJECT = "lib/darktable/plugins/CMakeFiles/colorin.dir/nikon_nef.c.o"
MANUAL_PAIR = (927, 642)
# A zero red gain gives no Q9 key; a version-9 group keys on the as-shot gains, so it is a manual request.
KEYLESS_PAIR = (0, 512)
# Fresh Nikon-off exports per host before parity fails (nikon_off_parity).
PARITY_ROUNDS = 3
# The terminal error colorin logs (darktable-5.8.0.patch, nikon_process).
UNSUPPORTED = "[colorin] Nikon scene input, metadata or parameters unsupported"
# The recorded version-9 files, with their levels as shot and under any other
# white balance.
RECORDED = version9_files.load()


def installed_runpath(module: bytes, build: Path) -> bytes:
    """The module as CMake installs it: the build tree's RUNPATH string, which
    names its bin folder and then any private dependency prefix, rewritten in
    place to $ORIGIN/.., padded with NULs to its length."""
    found = re.findall(re.escape((str(build / "bin") + ":").encode()) + rb"[^\0]*\0", module)
    new = INSTALLED_RUNPATH + b"\0"
    if len(found) != 1:
        raise RuntimeError("the build module's RUNPATH is not the build tree's")
    return module.replace(found[0], new + b"\0" * (len(found[0]) - len(new)))


def build_refusing_colorin(build: Path, output: Path) -> dict:
    """The candidate's colorin with nikon_nef.c compiled with NIKON_NEF_ADMIT_Z8=0."""
    commands = subprocess.run(["ninja", "-C", str(build), "-t", "commands", COLORIN_SO],
                              check=True, capture_output=True, text=True).stdout.splitlines()
    compile_line = next(line for line in commands if f"-o {NEF_OBJECT}" in line)
    link_line = next(line for line in commands if f"-o {COLORIN_SO}" in line)
    output.mkdir(parents=True)
    obj, module = output / "nikon_nef.c.o", output / "libcolorin.so"
    compile_argv = shlex.split(compile_line)
    if compile_argv[0] != "/usr/bin/gcc":
        raise RuntimeError("unexpected colorin compiler")
    compile_argv = compile_argv[:1] + ["-DNIKON_NEF_ADMIT_Z8=0"] + compile_argv[1:]
    compile_argv[compile_argv.index("-o") + 1] = str(obj)
    if "-MF" in compile_argv:
        compile_argv[compile_argv.index("-MF") + 1] = str(output / "nikon_nef.c.o.d")
    subprocess.run(compile_argv, cwd=build, check=True)
    link = link_line.split("&&", 1)[1].split("&&")[0] if link_line.startswith(":") else link_line
    link_argv = shlex.split(link)
    link_argv[link_argv.index("-o") + 1] = str(module)
    link_argv = [str(obj) if arg == NEF_OBJECT else arg for arg in link_argv]
    link_argv = [a for a in link_argv if not a.startswith("-Wl,--dependency-file=")]
    if str(obj) not in link_argv:
        raise RuntimeError("colorin link command does not take nikon_nef.c.o")
    subprocess.run(link_argv, cwd=build, check=True)
    module.write_bytes(installed_runpath(module.read_bytes(), build))
    return {"compile_argv": compile_argv, "link_argv": link_argv, "module": str(module),
            "installed_runpath": INSTALLED_RUNPATH.decode(), "sha256": sha256(module),
            "candidate_build_sha256": sha256(build / COLORIN_SO)}


def captures(case_dir: Path) -> list[dict]:
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted((case_dir / "capture").glob("call_*.json"))]


def new_case(root: Path, name: str, stock_db: Path) -> tuple[Path, Path]:
    case_dir = root / name
    for directory in ("config", "cache", "tmp", "capture"):
        (case_dir / directory).mkdir(parents=True)
    database = case_dir / "library.db"
    prepare_private_database(stock_db, database)
    return case_dir, database


def set_temperature(database: Path, blob: bytes | None, enabled: bool = True) -> None:
    """Write the temperature history; blob None keeps the import's parameters."""
    if blob is not None:
        update_temperature_history(database, blob)
    if not enabled:
        import sqlite3
        with sqlite3.connect(database) as connection:
            connection.execute("update history set enabled=0 where operation='temperature'")


def expect_failure(name: str, case_dir: Path, result: dict, message: str) -> dict:
    records = captures(case_dir)
    if result["output_exists"]:
        raise RuntimeError(f"{name}: the export published a file")
    if message not in Path(result["log"]).read_text(encoding="utf-8", errors="replace"):
        raise RuntimeError(f"{name}: colorin did not log {message!r}")
    if not records or not all(r["terminal_error"] for r in records):
        raise RuntimeError(f"{name}: colorin did not stop every call with the terminal error")
    zero = True
    for r in records:
        out = np.fromfile(case_dir / "capture" / f"call_{r['call']:06d}_output.f32", dtype="<f4")
        zero &= bool(np.all(out.reshape(-1, 4)[:, :3] == 0.0))
    if not zero:
        raise RuntimeError(f"{name}: a failed colorin call left camera RGB in its output")
    return {"returncode": result["returncode"], "output_written": False, "colorin_calls": len(records),
            "logged": message,
            "terminal_shutdown": True, "rgb_zero_filled": True,
            "wb": [r["wb"] for r in records], "wb_enabled": [r["wb_enabled"] for r in records]}


def tiff_pixels(path: Path) -> np.ndarray:
    with Image.open(path) as image:
        return np.asarray(image)


def pixel_digest(path: Path) -> str:
    return hashlib.sha256(np.ascontiguousarray(tiff_pixels(path)).tobytes()).hexdigest()


def nikon_off_parity(name: str, root: Path, stock_db: Path, stock_tif: Path, export) -> dict:
    """With Nikon off the candidate host's export must equal the refusing host's bit for bit.

    The stock modules before colorin are not deterministic run to run on every
    file: one Z 9 file's Nikon-off exports differ by one unit in one to three
    pixels between runs on one host, and runs on the two hosts are also often
    identical. So fresh exports alternate, candidate then
    refusing, up to PARITY_ROUNDS each, and parity holds once any candidate
    export equals any refusing export, the stock-setup export included."""
    refusing = {"stock_setup": pixel_digest(stock_tif)}
    candidate: dict[str, str] = {}
    runs = []
    for round_ in range(PARITY_ROUNDS):
        for host_name, digests in (("candidate", candidate), ("refusing", refusing)):
            label = "nikon_off" if (host_name, round_) == ("candidate", 0) else f"nikon_off_{host_name}_{round_}"
            case_dir, database = new_case(root, label, stock_db)
            result = export(host_name, case_dir, database)
            if result["returncode"] or not result["output_exists"]:
                raise RuntimeError(f"{name}: the Nikon-off export {label} failed")
            digests[label] = pixel_digest(case_dir / "stock.tif")
            runs.append({**result, "host": host_name, "label": label, "pixel_sha256": digests[label]})
            match = sorted({(c, r) for c, a in candidate.items() for r, b in refusing.items() if a == b})
            if match:
                return {"pixels_equal_refusing_stock": True, "equal_pair": list(match[0]), "runs": runs,
                        "distinct_candidate_pixels": len(set(candidate.values())),
                        "distinct_refusing_pixels": len(set(refusing.values()))}
    raise RuntimeError(f"{name}: no Nikon-off export on the candidate host equals one on the refusing host in "
                       f"{PARITY_ROUNDS} rounds")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--build", type=Path, required=True, help="the candidate's native build tree")
    parser.add_argument("--host", type=Path, required=True, help="private host holding the candidate pair")
    parser.add_argument("--nef", type=Path, action="append", required=True, help="a version-9 NEF")
    parser.add_argument("--v8-nef", type=Path, action="append", default=[],
                        help="a supported version-8 NEF for parity between the two builds")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--keep-buffers", action="store_true")
    args = parser.parse_args()
    try:
        build, host = args.build.resolve(), args.host.resolve()
        output = args.output.resolve()
        output.mkdir(parents=True, exist_ok=False)
        if (host / COLORIN_SO).read_bytes() != installed_runpath((build / COLORIN_SO).read_bytes(), build):
            raise RuntimeError("the host's colorin is not the build tree's, as installed")
        refusing = build_refusing_colorin(build, output / "refusing")
        refusing_host = output / "host-refusing"
        shutil.copytree(host, refusing_host, symlinks=True)
        shutil.copyfile(refusing["module"], refusing_host / COLORIN_SO)
        hosts = {"candidate": host, "refusing": refusing_host}
        env = cli_environment(build, os.environ)
        hook = output / "capture_host.so"
        hook_argv = compile_hook(build, hook)
        blob_path = output / f"colorin-{PARAMS_VERSION}.bin"
        emit_parameters(host / COLORIN_SO, blob_path)
        colorin_blob = blob_path.read_bytes()
        temperature_module = host / "lib/darktable/plugins/libtemperature.so"
        cli = {name: root / "bin/darktable-cli" for name, root in hosts.items()}
        originals = {str(p.resolve()): sha256(p) for p in args.nef + args.v8_nef}

        def private_copy(nef: Path, root: Path) -> Path:
            (root / "input").mkdir(parents=True)
            copy = root / "input" / nef.name
            shutil.copyfile(nef, copy)
            return copy

        def stock_setup(nef: Path, root: Path):
            setup = root / "stock_setup"
            for name in ("config", "cache", "tmp"):
                (setup / name).mkdir(parents=True)
            result = run_cli(cli["refusing"], nef, setup / "stock.tif", setup / "library.db", setup, env, None,
                             args.timeout)
            if result["returncode"] or not result["output_exists"]:
                raise RuntimeError(f"stock setup export failed: {result['log']}")
            checkpoint_database(setup / "library.db")
            return setup / "library.db", setup / "stock.tif", result

        def nikon_run(nef, root, name, stock_db, host_name, pair, as_shot=False, wb_enabled=True, replay=None):
            case_dir, database = new_case(root, name, stock_db)
            seed, _, _ = temperature_seed(stock_db)
            blob, report = patch_temperature(temperature_module, seed, pair, as_shot)
            activate_history(database, colorin_blob)
            set_temperature(database, blob, wb_enabled)
            child = env if replay is None else {**env, "NIKON_HOST_REPLAY_INPUT": str(replay)}
            result = run_cli(cli[host_name], nef, case_dir / "nikon.tif", database, case_dir, child, hook,
                             args.timeout)
            result.update(host=host_name, wb_q9=list(pair), as_shot_setting=as_shot, wb_enabled=wb_enabled,
                          temperature_params=report, replayed_input=None if replay is None else str(replay))
            return case_dir, result

        version9_results = {}
        for source in args.nef:
            context, digest = read_nef(source), sha256(source)
            z8 = context["model"] == "NIKON Z 8"
            if context["group"] not in version9_files.GROUPS:
                raise RuntimeError(f"{source.name}: not a version-9 file")
            root = output / (("z8_" if z8 else "v9_") + source.stem)
            nef = private_copy(source, root)
            pair = (int(context["rgb"][0] * 512), int(context["rgb"][2] * 512))
            if [pair[0] / 512, 1.0, pair[1] / 512] != context["rgb"]:
                raise RuntimeError(f"{source.name}: as-shot gains are not exact Q9 values")
            expected_size, geometry = host_size(nef, context["model"], context["nef_compression"])
            stock_db, stock_tif, stock = stock_setup(nef, root)
            record = {"nef_sha256": digest, "group": context["group"], "selector_context": {k: context[k] for k in (
                "model", "colour_version", "auxiliary", "gate", "white_balance_text")},
                "as_shot_q9": list(pair), "geometry": geometry, "stock_setup": stock}

            if z8:
                case_dir, result = nikon_run(nef, root, "refused_z8_off", stock_db, "refusing", pair,
                                             as_shot=True)
                record["refused_z8_off"] = {**result, **expect_failure(f"{source.name} Z 8 off",
                                                                              case_dir, result, UNSUPPORTED)}

            # (name, run arguments, the key colorin's gains give, manual context)
            for name, kwargs, applied_key, manual in (
                    ("as_shot", {"pair": pair, "as_shot": True}, list(pair), False),
                    ("manual_wb", {"pair": MANUAL_PAIR}, list(MANUAL_PAIR), True),
                    ("wb_without_key", {"pair": KEYLESS_PAIR}, None, True),
                    # Disabled white balance reaches colorin as unity gains.
                    ("wb_disabled", {"pair": pair, "as_shot": True, "wb_enabled": False}, [512, 512], True)):
                label = f"{source.name} {name}"
                case_dir, result = nikon_run(nef, root, name, stock_db, "candidate", **kwargs)
                calls = captures(case_dir)
                if result["returncode"] or not result["output_exists"] or not calls:
                    raise RuntimeError(f"{label}: the export failed: {result['log']}")
                if any(c["stopped"] or c["wb_enabled"] != kwargs.get("wb_enabled", True) or c["nikon_scene"] != 1
                       for c in calls):
                    raise RuntimeError(f"{label}: a colorin call failed or ran with Nikon off")
                if name == "as_shot" and any(key_of(c["wb"]) != list(pair) for c in calls):
                    raise RuntimeError(f"{label}: darktable's as-shot multipliers {calls[0]['wb']} do not give the "
                                       f"NEF's key {list(pair)}")
                for c in calls:
                    c["wb_q9_requested"] = applied_key
                comparisons = reference_check(nef, case_dir, calls, args.timeout)
                recorded = version9_files.expected(RECORDED, digest, manual)
                for capture in (c["capture"] for c in comparisons):
                    selector = (capture["selector_q9_rb"], capture["selector_auxiliary"], capture["selector_gate"])
                    wanted = (list(pair), MANUAL_AUXILIARY, 0) if manual \
                        else (list(pair), context["auxiliary"], context["gate"])
                    if selector != wanted or capture["as_shot_context"] == manual:
                        raise RuntimeError(f"{label}: the reference selected {selector}, expected {wanted}")
                    if recorded is not None and capture["blend"] != recorded["blend"]:
                        raise RuntimeError(f"{label}: the reference's level {capture['blend']} is not "
                                           f"{recorded['blend']} ({recorded['source']})")
                full = max(calls, key=lambda c: c["width"] * c["height"])
                exported = list(tiff_pixels(case_dir / "nikon.tif").shape[1::-1])
                if [full["width"], full["height"]] != expected_size or exported != expected_size:
                    raise RuntimeError(f"{label}: colorin {full['width']}x{full['height']} and export "
                                       f"{exported} differ from the host's size {expected_size} (geometry.py)")
                record[name] = {**result, "colorin_calls": len(calls), "captures": calls, "reference": comparisons,
                                "recorded_blend": recorded, "colorin_size": [full["width"], full["height"]],
                                "export_size": exported}

            record["nikon_off"] = nikon_off_parity(source.name, root, stock_db, stock_tif,
                                                   lambda host_name, case_dir, database: run_cli(
                                                       cli[host_name], nef, case_dir / "stock.tif", database,
                                                       case_dir, env, None, args.timeout))
            version9_results[root.name] = record

        v8_results = {}
        for source in args.v8_nef:
            root = output / ("v8_" + source.stem)
            nef = private_copy(source, root)
            context, digest = read_nef(nef), sha256(nef)
            pair = (int(context["rgb"][0] * 512), int(context["rgb"][2] * 512))
            stock_db, _, stock = stock_setup(nef, root)
            runs, replay = {}, None
            for host_name in hosts:
                case_dir, result = nikon_run(nef, root, host_name, stock_db, host_name, pair, as_shot=True, replay=replay)
                calls = captures(case_dir)
                if result["returncode"] or not result["output_exists"] or not calls:
                    raise RuntimeError(f"{source.name}: the {host_name} export failed")
                if replay is None:
                    if len(calls) != 1:
                        raise RuntimeError(f"{source.name}: {len(calls)} candidate colorin calls, expected one")
                    replay = root / "replay_input.f32"
                    shutil.copyfile(case_dir / "capture" / "call_000000_input.f32", replay)
                elif not all(c.get("replayed") for c in calls):
                    raise RuntimeError(f"{source.name}: a refusing-build colorin call did not take the replayed "
                                       "input")
                for c in calls:
                    c["wb_q9_requested"] = list(pair)
                    c["input_sha256"] = sha256(case_dir / "capture" / f"call_{c['call']:06d}_input.f32")
                    c["output_sha256"] = sha256(case_dir / "capture" / f"call_{c['call']:06d}_output.f32")
                runs[host_name] = {**result, "captures": calls,
                                   "reference": reference_check(nef, case_dir, calls, args.timeout)}
            pairs = list(zip(runs["candidate"]["captures"], runs["refusing"]["captures"], strict=True))
            if len(pairs) != 1 or any(a["input_sha256"] != b["input_sha256"]
                                      or a["output_sha256"] != b["output_sha256"] for a, b in pairs):
                raise RuntimeError(f"{source.name}: identical colorin input gave different output across builds")
            v8_results[source.stem] = {"nef_sha256": digest, "group": context["group"], "as_shot_q9": list(pair),
                                       "stock_setup": stock, "runs": runs, "calls": len(pairs),
                                       "input_sha256": pairs[0][0]["input_sha256"],
                                       "output_sha256": pairs[0][0]["output_sha256"],
                                       "identical_input_gave_identical_output": True}

        after = {str(p.resolve()): sha256(p) for p in args.nef + args.v8_nef}
        if after != originals:
            raise RuntimeError("an original NEF changed")
        report = {"schema": "nikon-darktable-version9-host/2", "status": "pass", "build": str(build),
                  "hosts": {k: str(v) for k, v in hosts.items()}, "refusing_colorin": refusing,
                  "capture_hook_compile_argv": hook_argv,
                  "colorin_blob": {"version": PARAMS_VERSION, "sha256": hashlib.sha256(colorin_blob).hexdigest()},
                  "version9": version9_results, "version8": v8_results, "original_nef_hashes": originals,
                  "limitations": [
                      "the refusing colorin is a test artifact: the candidate's objects with nikon_nef.c "
                      "recompiled with NIKON_NEF_ADMIT_Z8=0; it refuses the Z 8 only",
                      "headless CLI exports: each case is a fresh pipe; the live as-shot -> changed -> "
                      "restored sequence is check_gui.py --version9",
                      "Nikon-off parity compares with the refusing build's stock export, not a stock module; the stock "
                      "modules are not deterministic run to run on every file, so it needs one equal pair "
                      "among up to three fresh exports per host",
                      "version-8 parity replays the candidate's colorin input into the refusing build; it "
                      "compares the two builds, not the stock modules before colorin"]}
        (output / "RESULTS.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(json.dumps({"status": "pass", "version9": list(version9_results), "version8": list(v8_results),
                          "refusing_colorin": refusing["sha256"]}, indent=2))
        if not args.keep_buffers:
            remove_spent(sorted({*output.glob("*/input/*"), *output.glob("*/*/capture/*.f32"),
                                 *output.glob("*/*/*.tif"), *output.glob("v8_*/replay_input.f32")}))
        return 0
    except (OSError, RuntimeError, ValueError, KeyError, StopIteration, subprocess.CalledProcessError,
            subprocess.TimeoutExpired) as exc:
        print(json.dumps({"status": "error", "error": f"{type(exc).__name__}: {exc}"}, indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
