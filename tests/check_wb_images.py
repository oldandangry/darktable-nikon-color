#!/usr/bin/env python3
"""Compare full-size Linux exports with the independent reference at several white balances.

Each state is produced by darktable's own temperature module in the raw
pipeline: requested gains through its "user modified" setting, as-shot ones
through "as shot", which activation selects. darktable then applies the image's
own multipliers and ignores the stored ones, so an as-shot case stores wrong
ones and requires the multipliers that reach colorin to give the Q9 key of the
NEF's own gains. The check keeps its databases private, captures the input and
output of the native colorin call, and compares every pixel with the reference
(compare_capture.py). Nothing multiplies the captured values afterwards.

Each --nef runs at two manual white balances. Each --as-shot-nef runs at its
own as-shot white balance and at one manual one. Every NEF is copied first,
into a folder whose name has a space and non-ASCII letters.
"""
from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

from buffers import remove_spent
from check_host import PARAMS_VERSION, Introspection, activate_history, compile_hook, emit_parameters
from geometry import expected_size as host_size
from reference.nef import read_nef, sha256

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from layout import WORK  # noqa: E402


DEFAULT_BUILD = WORK / "build/linux-580"
DEFAULT_HOST = WORK / "host/linux-source-5.8.0-nikon"
COMPARE_SCRIPT = Path(__file__).resolve().with_name("compare_capture.py")
INPUT_FOLDER = "Räksmörgås 2"

WB_Q9_CASES = ((927, 642), (878, 890))
# The temperature module's "as shot" and "user modified" settings, and stored
# multipliers that "as shot" must ignore.
PRESET_AS_SHOT, PRESET_USER = 0, 2
IGNORED_GAINS = (1.5, 1.0, 1.25)


def patch_temperature(module_path: Path, seed: bytes, q9_pair: tuple[int, int],
                      as_shot: bool = False) -> tuple[bytes, dict[str, object]]:
    """Patch actual temperature params through that module's get_p API."""
    module = ctypes.CDLL(str(module_path))
    info_fn = module.get_introspection
    info_fn.restype = ctypes.POINTER(Introspection)
    info = info_fn().contents
    if info.size < 1 or info.size > 65536:
        raise RuntimeError("temperature module reports an invalid params size")
    if len(seed) != info.size:
        raise RuntimeError(f"stock temperature params have {len(seed)} bytes, module expects {info.size}")
    get_p = module.get_p
    get_p.argtypes = [ctypes.c_void_p, ctypes.c_char_p]
    get_p.restype = ctypes.c_void_p
    params = ctypes.create_string_buffer(info.size)
    ctypes.memmove(params, seed, info.size)
    begin = ctypes.addressof(params)
    end = begin + info.size
    red, blue = q9_pair
    gains = IGNORED_GAINS if as_shot else (red / 512.0, 1.0, blue / 512.0)
    if as_shot and (int(gains[0] * 512), int(gains[2] * 512)) == tuple(q9_pair):
        raise RuntimeError("the stored multipliers of an as-shot case must differ from the NEF's gains")
    values = {"red": gains[0], "green": gains[1], "blue": gains[2], "various": 1.0}
    fields = {}
    for name, value in values.items():
        address = get_p(params, name.encode("ascii"))
        if not address or address < begin or address + ctypes.sizeof(ctypes.c_float) > end:
            raise RuntimeError("temperature get_p returned missing/out-of-range float field " + name)
        pointer = ctypes.cast(address, ctypes.POINTER(ctypes.c_float))
        pointer.contents.value = value
        fields[name] = {"offset": address - begin, "value": pointer.contents.value,
                        "exact_dyadic": float(pointer.contents.value).as_integer_ratio()}
    preset = PRESET_AS_SHOT if as_shot else PRESET_USER
    for name, value, meaning in (("preset", preset, "as shot" if as_shot else "user modified"),
                                 ("late_correction", 0, "off")):
        address = get_p(params, name.encode("ascii"))
        if not address or address < begin or address + ctypes.sizeof(ctypes.c_int) > end:
            raise RuntimeError(f"temperature get_p returned missing/out-of-range {name} field")
        ctypes.cast(address, ctypes.POINTER(ctypes.c_int)).contents.value = value
        fields[name] = {"offset": address - begin, "value": value, "meaning": meaning}
    return params.raw, {"module": str(module_path.resolve()),
                        "params_version": int(info.params_version),
                        "blob_bytes": int(info.size), "seed_sha256": hashlib.sha256(seed).hexdigest(),
                        "fields_set_via_get_p": fields,
                        "untouched_bytes_preserved": True}


def checkpoint_database(database: Path) -> None:
    with sqlite3.connect(database) as connection:
        connection.execute("pragma wal_checkpoint(truncate)")
        connection.execute("pragma journal_mode=delete")


def temperature_seed(database: Path) -> tuple[bytes, int, int]:
    with sqlite3.connect(database) as connection:
        row = connection.execute(
            "select op_params,module,enabled from history where operation='temperature' order by num desc limit 1"
        ).fetchone()
    if row is None or row[0] is None:
        raise RuntimeError("stock CLI database has no temperature parameter history")
    return bytes(row[0]), int(row[1]), int(row[2])


def update_temperature_history(database: Path, blob: bytes) -> None:
    with sqlite3.connect(database) as connection:
        rows = connection.execute("select num from history where operation='temperature'").fetchall()
        if not rows:
            raise RuntimeError("stock import has no temperature history to activate")
        connection.execute("update history set enabled=1,op_params=? where operation='temperature'", (blob,))
        connection.execute("update images set history_end=(select max(num)+1 from history)")


def cli_environment(build: Path, existing: dict[str, str]) -> dict[str, str]:
    env = existing.copy()
    old = env.get("LD_LIBRARY_PATH", "")
    env["LD_LIBRARY_PATH"] = str(build / "bin") + (":" + old if old else "")
    env["OMP_NUM_THREADS"] = env.get("OMP_NUM_THREADS", "8")
    return env


def run_cli(cli: Path, nef: Path, output: Path, database: Path, case_dir: Path,
            env: dict[str, str], hook: Path | None, timeout: int) -> dict[str, object]:
    argv = [str(cli), str(nef), str(output), "--width", "0", "--height", "0",
            "--hq", "false", "--apply-custom-presets", "false", "--core",
            "--library", str(database), "--configdir", str(case_dir / "config"),
            "--cachedir", str(case_dir / "cache"), "--tmpdir", str(case_dir / "tmp"),
            "--disable-opencl", "--conf", "write_sidecar_files=never"]
    child = env.copy()
    if hook is not None:
        child["LD_PRELOAD"] = str(hook)
        child["NIKON_HOST_CAPTURE_DIR"] = str(case_dir / "capture")
    log = case_dir / ("nikon.log" if hook else "stock.log")
    with log.open("wb") as stream:
        completed = subprocess.run(argv, cwd=case_dir, env=child,
                                   stdout=stream, stderr=subprocess.STDOUT,
                                   timeout=timeout)
    return {"argv": argv, "returncode": completed.returncode,
            "output_exists": output.is_file(), "output_bytes": output.stat().st_size if output.exists() else 0,
            "log": str(log.resolve()), "log_sha256": sha256(log)}


def activate_temperature(blob: bytes, colorin_blob: bytes, database: Path, version: int) -> None:
    activate_history(database, colorin_blob, version)
    update_temperature_history(database, blob)


def key_of(gains: list[float]) -> list[int]:
    """The Q9 key of the float multipliers colorin received (%.9g in the sidecar)."""
    red, green, blue = (float(ctypes.c_float(value).value) for value in gains)
    return [int(red * 512.0 / green), int(blue * 512.0 / green)]


def capture_records(case_dir: Path, q9_pair: tuple[int, int], as_shot: bool) -> list[dict[str, object]]:
    records = []
    for sidecar in sorted((case_dir / "capture").glob("call_*.json")):
        item = json.loads(sidecar.read_text(encoding="utf-8"))
        if item.get("nikon_scene") != 1 or item.get("stopped"):
            raise RuntimeError(f"colorin did not run with Nikon on: {sidecar}")
        if not item.get("wb_enabled"):
            raise RuntimeError(f"captured temperature stage is disabled: {sidecar}")
        expected = [q9_pair[0] / 512.0, 1.0, q9_pair[1] / 512.0]
        if as_shot and key_of(item["wb"]) != list(q9_pair):
            raise RuntimeError(f"darktable's as-shot multipliers {item['wb']} give the key {key_of(item['wb'])}, "
                               f"the NEF's gains {list(q9_pair)}")
        item["wb_minus_dyadic"] = max(abs(float(got) - wanted) for got, wanted in zip(item["wb"], expected))
        if not as_shot and item["wb_minus_dyadic"] > 1.0e-7:
            raise RuntimeError(f"captured WB {item['wb']} differs from requested raw dyadics {expected}")
        if item.get("tiled"):
            raise RuntimeError("full-image WB check unexpectedly used tiled colorin processing")
        pixels = int(item["width"]) * int(item["height"])
        for kind in ("input", "output"):
            path = case_dir / "capture" / f"call_{int(item['call']):06d}_{kind}.f32"
            if path.stat().st_size != pixels * 16:
                raise RuntimeError(f"captured {kind} buffer does not match float4 dimensions: {path}")
        records.append({**item, "capture_json": str(sidecar.resolve()),
                        "input_sha256": sha256(case_dir / "capture" / f"call_{int(item['call']):06d}_input.f32"),
                        "output_sha256": sha256(case_dir / "capture" / f"call_{int(item['call']):06d}_output.f32")})
    if not records:
        raise RuntimeError("Nikon export produced no actual colorin boundary captures")
    return records


def reference_check(nef: Path, case_dir: Path, records: list[dict[str, object]],
                    timeout: int) -> list[dict[str, object]]:
    results = []
    for record in records:
        call = int(record["call"])
        input_path = case_dir / "capture" / f"call_{call:06d}_input.f32"
        output_path = case_dir / "capture" / f"call_{call:06d}_output.f32"
        report_path = case_dir / "capture" / f"call_{call:06d}_reference.json"
        # The run removes its buffers itself once every case has passed.
        argv = [sys.executable, str(COMPARE_SCRIPT),
                "--input-f32", str(input_path), "--output-f32", str(output_path),
                "--metadata-json", str(case_dir / "capture" / f"call_{call:06d}.json"),
                "--nef", str(nef), "--report", str(report_path), "--keep-buffers"]
        completed = subprocess.run(argv, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", timeout=timeout)
        if completed.returncode:
            raise RuntimeError("the comparison with the reference failed: "
                               + completed.stderr + completed.stdout[-2000:])
        comparison = json.loads(report_path.read_text(encoding="utf-8"))
        if comparison["capture"]["q9_rb_truncated"] != record["wb_q9_requested"]:
            raise RuntimeError("the captured white balance gives another Q9 key than the requested one")
        results.append(comparison)
    return results


def prepare_private_database(stock_database: Path, case_database: Path) -> None:
    checkpoint_database(stock_database)
    case_database.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(stock_database, case_database)


def run_image_contexts(label: str, source_nef: Path, output_root: Path,
                       cli: Path, colorin_module: Path, temperature_module: Path,
                       hook: Path, colorin_blob: bytes, colorin_version: int,
                       env: dict[str, str], timeout: int,
                       q9_cases: tuple[tuple[int, int], ...] = WB_Q9_CASES,
                       as_shot_pair: tuple[int, int] | None = None) -> dict[str, object]:
    image_root = output_root / label
    image_root.mkdir()
    source_hash = sha256(source_nef)
    original_nef = source_nef
    # A copy without a sidecar, which would replace the fixture's history when
    # darktable-cli finds the image again.
    source_nef = image_root / "input" / INPUT_FOLDER / original_nef.name
    source_nef.parent.mkdir(parents=True)
    shutil.copyfile(original_nef, source_nef)
    if sha256(source_nef) != source_hash:
        raise RuntimeError(f"private copy of {original_nef} differs from the original")
    context = read_nef(source_nef)
    expected_size, geometry = host_size(source_nef, context["model"], context["nef_compression"])
    setup = image_root / "stock_setup"
    for name in ("config", "cache", "tmp"):
        (setup / name).mkdir(parents=True)
    stock_db = setup / "library.db"
    stock_output = setup / "stock.tif"
    stock_result = run_cli(cli, source_nef, stock_output, stock_db, setup, env, None, timeout)
    if stock_result["returncode"] or not stock_result["output_exists"]:
        raise RuntimeError(f"stock setup export failed for {label}: {stock_result['log']}")
    seed, temperature_module_id, was_enabled = temperature_seed(stock_db)
    cases = []
    for q9_pair in q9_cases:
        as_shot = q9_pair == as_shot_pair
        name = f"wb_{q9_pair[0]}_{q9_pair[1]}"
        case_dir = image_root / name
        case_dir.mkdir()
        for directory in ("config", "cache", "tmp", "capture"):
            (case_dir / directory).mkdir()
        database = case_dir / "library.db"
        prepare_private_database(stock_db, database)
        temp_blob, temp_report = patch_temperature(temperature_module, seed, q9_pair, as_shot)
        activate_temperature(temp_blob, colorin_blob, database, colorin_version)
        output = case_dir / "nikon.tif"
        native = run_cli(cli, source_nef, output, database, case_dir, env, hook, timeout)
        if native["returncode"] or not native["output_exists"]:
            raise RuntimeError(f"Nikon full-image export failed for {label}/{name}: {native['log']}")
        captures = capture_records(case_dir, q9_pair, as_shot)
        sizes = {(c["width"], c["height"]) for c in captures if not c["tiled"]}
        if sizes != {tuple(expected_size)}:
            raise RuntimeError(f"{label}: capture dimensions are {sizes}, expected {expected_size} (geometry.py)")
        for item in captures:
            item["wb_q9_requested"] = list(q9_pair)
        comparisons = reference_check(source_nef, case_dir, captures, timeout)
        cases.append({"name": name, "wb_q9": list(q9_pair), "as_shot_setting": as_shot,
                      "requested_temperature_rgb": [q9_pair[0] / 512.0, 1.0, q9_pair[1] / 512.0],
                      "source_temperature_module_id": temperature_module_id,
                      "source_temperature_enabled": was_enabled,
                      "temperature_params": temp_report,
                      "history_database": str(database.resolve()),
                      "stock_setup": stock_result,
                      "native_export": native,
                      "captures": captures,
                      "reference": comparisons})
    return {"label": label, "source_nef": str(original_nef.resolve()),
            "processed_nef": str(source_nef.resolve()),
            "source_sha256": source_hash, "source_nef_unchanged": sha256(original_nef) == source_hash,
            "geometry": geometry, "stock_setup": stock_result, "cases": cases}


def spent_buffers(output: Path) -> list[Path]:
    """Every image file of a passing run: its comparison, the last reader of each
    capture, has passed, and nothing reads the TIFFs or NEF copies."""
    return sorted([*output.glob("*/stock_setup/stock.tif"), *output.glob("*/input/*/*"),
                   *output.glob("*/wb_*/nikon.tif"), *output.glob("*/wb_*/capture/*.f32")])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--build", type=Path, default=DEFAULT_BUILD)
    parser.add_argument("--host", type=Path, default=DEFAULT_HOST, help="the Linux darktable with the module")
    parser.add_argument("--nef", type=Path, action="append", default=[],
                        help="run this NEF at the two manual white balances")
    parser.add_argument("--as-shot-nef", type=Path, action="append", default=[],
                        help="run this NEF at its own as-shot white balance and at a manual one")
    parser.add_argument("--output", type=Path, default=WORK / "build/evidence/linux-wb-contexts")
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--keep-buffers", action="store_true",
                        help="keep the captured float buffers, TIFFs and NEF copies; by default a "
                             "passing run removes them")
    args = parser.parse_args()
    try:
        build, host = args.build.resolve(), args.host.resolve()
        cli = host / "bin/darktable-cli"
        colorin_module = host / "lib/darktable/plugins/libcolorin.so"
        temperature_module = host / "lib/darktable/plugins/libtemperature.so"
        manual_nefs = [path.resolve() for path in args.nef]
        as_shot_nefs = [path.resolve() for path in args.as_shot_nef]
        nefs = [*manual_nefs, *as_shot_nefs]
        labels = [path.stem for path in nefs]
        if not nefs or len(set(labels)) != len(labels):
            raise ValueError("give at least one --nef or --as-shot-nef, each file name once")
        for path in (build / "compile_commands.json", cli, colorin_module, temperature_module, *nefs):
            if not path.exists():
                raise FileNotFoundError(path)
        output = args.output.resolve()
        output.mkdir(parents=True, exist_ok=False)
        env = cli_environment(build, os.environ)
        hook = output / "capture_host.so"
        compile_argv = compile_hook(build, hook)
        colorin_blob_path = output / f"colorin-{PARAMS_VERSION}.bin"
        emit_parameters(colorin_module, colorin_blob_path)
        colorin_blob = colorin_blob_path.read_bytes()
        # The originals and their sidecars must not change.
        input_paths = nefs + [sidecar for path in nefs if (sidecar := Path(str(path) + ".xmp")).is_file()]
        input_hashes = {str(path): sha256(path) for path in input_paths}
        run = (output, cli, colorin_module, temperature_module, hook, colorin_blob, PARAMS_VERSION, env, args.timeout)
        manual_results = {nef.stem: run_image_contexts(nef.stem, nef, *run) for nef in manual_nefs}
        as_shot_results = {}
        for nef in as_shot_nefs:
            context = read_nef(nef)
            pair = (int(context["rgb"][0] * 512), int(context["rgb"][2] * 512))
            if [pair[0] / 512.0, 1.0, pair[1] / 512.0] != context["rgb"]:
                raise RuntimeError(f"{nef.name}: as-shot gains are not exact Q9 values")
            result = run_image_contexts(nef.stem, nef, *run, q9_cases=(pair, (927, 642)), as_shot_pair=pair)
            for case in result["cases"]:
                want = context["auxiliary"] if tuple(case["wb_q9"]) == pair else 3
                if any(c["capture"]["selector_auxiliary"] != want for c in case["reference"]):
                    raise RuntimeError(f"{nef.name} {case['name']}: the reference's code is not {want}")
            result["selector_context"] = {k: context[k] for k in ("model", "group", "colour_version", "auxiliary",
                                                                  "gate", "white_balance_text")}
            as_shot_results[nef.stem] = result
        if input_hashes != {str(path): sha256(path) for path in input_paths}:
            raise RuntimeError("one or more original NEF files changed")
        report = {"schema": "nikon-darktable-full-image-wb-contexts/2",
                  "status": "pass", "host": str(host),
                  "build": str(build), "colorin_module": str(colorin_module),
                  "temperature_module": str(temperature_module),
                  "capture_hook_compile_argv": compile_argv,
                  "colorin_params_version": PARAMS_VERSION,
                  "colorin_params_blob": {"path": str(colorin_blob_path.resolve()),
                                          "bytes": len(colorin_blob),
                                          "sha256": sha256(colorin_blob_path)},
                  "manual_images": manual_results,
                  "as_shot_images": as_shot_results,
                  "original_nef_hashes": input_hashes,
                  "original_nefs_unchanged": True,
                  "scope": ["stock raw import followed by actual temperature history edits",
                            "demosaic and white balance rerun for each Q9 context",
                            "full-resolution images, at the size geometry.py derives",
                            "as-shot cases through the temperature module's as-shot setting, whose multipliers "
                            "are darktable's own and must give the NEF's Q9 key",
                            "native captured float4 outputs compared with the independent reference"],
                  "limitations": ["channelmixerrgb is disabled in the private fixture to isolate colorin",
                                 "headless CLI boundary only; no GUI, undo, or display path coverage"]}
        (output / "RESULTS.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n",
                                               encoding="utf-8")
        print(json.dumps(report, indent=2, sort_keys=True))
        if not args.keep_buffers:
            remove_spent(spent_buffers(output))
        return 0
    except (OSError, RuntimeError, ValueError, KeyError, sqlite3.Error,
            subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
