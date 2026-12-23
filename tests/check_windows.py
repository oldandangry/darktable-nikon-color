#!/usr/bin/env python3
"""Exercise the installed Nikon colorin module through native Windows darktable.

The host must be an explicitly selected private copy or stage, never the
system installation. The probe uses the selected host and Windows system DLL
search paths, and is compiled with the matching colorin ABI headers.

With --version9 the host holds the pair as built by default, whose reader
accepts the Z 8, and the NEF is a version-9 file: the Z 8's or another
version-9 model's. The NEF's as-shot case exports, and so does white balance
other than as shot: manual gains (927/642), a zero red gain (which gives no Q9
key) and disabled white balance. Each keeps its colorin PFMs for
compare_windows_pfm.py, which checks the selector's inputs and blend level.
--refusing-host names a private copy holding a pair of the same source and
core built with NIKON_NEF_ADMIT_Z8=0: there a Z 8 file's as-shot history must
stop the same way (the switch does not affect the other models), and the
import's history exported with Nikon off must give the same pixels on both
hosts. This mirrors check_version9_host.py on Linux.

darktable 5.8.0 writes --dump-pipe images as clipped 16-bit integers. The
exports that need colorin's values therefore run under windows_cli_launcher.c,
which loads windows_cli_hooks.c into the process: it hands colorin's CPU input
and output to darktable's own float32 writer. The host's files are not changed.
With --tiles it also raises the memory factor that colorin reports, because
darktable never tiles colorin by itself.

As-shot cases use the temperature module's "as shot" setting, as activation
does: darktable applies the image's own multipliers and ignores the stored
ones, which the case makes wrong. Every other case uses "user modified".
"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import sys

from buffers import remove_spent
from reference.nef import VERSION9_MODELS, read_nef, sha256


def windows_path(path: Path) -> str:
    result = subprocess.run(["wslpath", "-w", str(path.resolve())],
                            check=True, capture_output=True, text=True)
    # Darktable output templates interpret backslashes as escape characters.
    # Windows file APIs also accept forward-slash drive-qualified paths.
    return result.stdout.strip().replace("\\", "/")


def private_host(host: Path) -> Path:
    resolved = host.resolve()
    forbidden = {"program files", "program files (x86)", "windows", "windowsapps"}
    if any(part.casefold() in forbidden for part in resolved.parts):
        raise ValueError("system installation directories are outside this driver's scope; provide a private host copy")
    for required in (resolved / "bin/darktable-cli.exe", resolved / "bin/darktable.exe",
                     resolved / "bin/libdarktable.dll",
                     resolved / "lib/darktable/plugins/libcolorin.dll",
                     resolved / "lib/darktable/plugins/libtemperature.dll"):
        if not required.is_file():
            raise FileNotFoundError(f"private host is incomplete: {required}")
    return resolved


def host_manifest(host: Path) -> dict[str, str]:
    roots = (host / "bin", host / "lib/darktable/plugins")
    result = {}
    for root in roots:
        for path in sorted(root.iterdir()):
            if path.is_file() and path.suffix.lower() in (".exe", ".dll"):
                result[str(path.relative_to(host)).replace("\\", "/")] = sha256(path)
    return result


def wsl_env(host: Path) -> dict[str, str]:
    win_paths = [host / "bin", Path("/mnt/c/WINDOWS/System32"), Path("/mnt/c/WINDOWS")]
    env = os.environ.copy()
    env["PATH"] = ":".join(str(path) for path in win_paths)
    env["WSLENV"] = "PATH/lp"
    return env


def invoke(exe: Path, argv: list[str], *, env: dict[str, str], timeout: int,
           cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([str(exe), *argv], cwd=str(cwd) if cwd else None,
                          env=env, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


# The launcher and the DLL of the exports that dump colorin's buffers or force tiles.
CLI_HOOKS = ("windows_cli_launcher.exe", "windows_cli_hooks.dll")


def _msys_gcc(build: Path, toolchain: Path, args: list[str]) -> Path:
    win_build = windows_path(build).replace("\\", "/")
    match = re.fullmatch(r"([A-Za-z]):/(.*)", win_build)
    if not match:
        raise ValueError("MSYS2 build must be on a Windows drive accessible to the selected toolchain")
    msys_build = "/" + match.group(1).lower() + "/" + match.group(2)
    shell = ("export MSYSTEM=UCRT64; export PATH=/ucrt64/bin:/usr/bin:$PATH; cd "
             + shlex.quote(msys_build) + "; gcc " + shlex.join(args))
    bash = toolchain / "usr/bin/bash.exe"
    result = subprocess.run([str(bash), "-lc", shell], capture_output=True,
                            text=True, encoding="utf-8", errors="replace", timeout=300)
    if result.returncode:
        raise RuntimeError("native Windows test build failed:\n" + result.stderr)
    return bash


def compile_probe(build: Path, toolchain: Path, destination: Path) -> dict[str, object]:
    """The module probe, and beside it the launcher and hooks for darktable-cli."""
    database = json.loads((build / "compile_commands.json").read_text(encoding="utf-8"))
    item = next((entry for entry in database
                 if entry["file"].replace("\\", "/").endswith("introspection_colorin.c")), None)
    if item is None:
        raise RuntimeError("Windows compile_commands.json has no colorin introspection translation unit")
    words = shlex.split(item["command"].replace("\\", "/"))
    if "-o" not in words:
        raise RuntimeError("colorin compile command has no output option")
    args = words[1:words.index("-o")]
    # These programs do not use OpenMP. Keep the host's full include,
    # ABI, config, and warning flags while avoiding an unnecessary libgomp dep.
    args = [value for value in args if value != "-fopenmp"]
    source, launcher, hooks = Path(__file__).parent, *(destination.with_name(name) for name in CLI_HOOKS)
    extra = ["-Wno-unused-parameter", "-municode"]
    bash = _msys_gcc(build, toolchain, [*args, *extra, windows_path(source / "windows_probe.c"),
                                        "-o", windows_path(destination)])
    _msys_gcc(build, toolchain, [*args, "-shared", windows_path(source / "windows_cli_hooks.c"),
                                 "-o", windows_path(hooks)])
    _msys_gcc(build, toolchain, ["-O2", "-Wall", "-Wextra", "-Werror", "-municode",
                                 windows_path(source / "windows_cli_launcher.c"), "-o", windows_path(launcher)])
    return {"compile_command_source": item["command"], "msys_shell": str(bash), "extra_flags": extra,
            "output": str(destination.resolve()), "sha256": sha256(destination),
            "cli_hooks": {path.name: sha256(path) for path in (launcher, hooks)}}


def probe_call(probe: Path, host: Path, module: Path, env: dict[str, str],
               timeout: int, *args: str) -> dict[str, object]:
    result = invoke(probe, ["--module", windows_path(module),
                            "--core", windows_path(host / "bin/libdarktable.dll"),
                            "--host-bin", windows_path(host / "bin"), *args],
                    env=env, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"native module probe failed ({result.returncode}): "
                           f"{result.stderr or result.stdout}")
    try:
        return json.loads(result.stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        raise RuntimeError("probe did not return its introspection JSON: " + result.stdout) from exc


def describe_module(probe: Path, host: Path, module: Path, env: dict[str, str], timeout: int):
    return probe_call(probe, host, module, env, timeout, "--describe")


def emit_blob(probe: Path, host: Path, module: Path, env: dict[str, str],
              timeout: int, output: Path, *, seed: Path | None = None,
              nikon_colorin: bool = False, setters: list[str] | None = None) -> dict[str, object]:
    args = ["--output", windows_path(output)]
    if seed is not None:
        args += ["--input", windows_path(seed)]
    if nikon_colorin:
        args.append("--nikon-colorin")
    for setter in setters or []:
        args += ["--set", setter]
    return probe_call(probe, host, module, env, timeout, *args)


PARAMS_VERSION = 1009
PRESET_AS_SHOT, PRESET_USER = 0, 2
# Stored multipliers that "as shot" must ignore.
IGNORED_GAINS = (1.5, 1.0, 1.25)


def activate_history(database: Path, colorin_blob: bytes, temperature_blob: bytes,
                     version: int = PARAMS_VERSION, wb_enabled: bool = True) -> dict[str, object]:
    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        history = connection.execute("select * from history order by num").fetchall()
        if not history:
            raise RuntimeError("initial CLI export did not import an image history stack")
        columns = [row[1] for row in connection.execute("pragma table_info(history)")]
        records = [dict(row) for row in history]
        color_rows = [row for row in records if row.get("operation") == "colorin"]
        if color_rows:
            connection.execute("update history set module=?,enabled=1,op_params=? where operation='colorin'",
                               (version, colorin_blob))
        else:
            values = dict(records[-1])
            values.update(num=max(int(row["num"]) for row in records) + 1,
                          operation="colorin", module=version, enabled=1,
                          op_params=colorin_blob, multi_name="",
                          multi_name_hand_edited=0)
            connection.execute("insert into history (" + ",".join(columns) + ") values ("
                               + ",".join("?" for _ in columns) + ")",
                               [values[name] for name in columns])
        temperature_rows = [row for row in records if row.get("operation") == "temperature"]
        if not temperature_rows:
            raise RuntimeError("stock import has no temperature history to edit")
        connection.execute("update history set enabled=?,op_params=? where operation='temperature'",
                           (int(wb_enabled), temperature_blob))
        connection.execute("update history set enabled=0 where operation='channelmixerrgb'")
        connection.execute("update images set history_end=(select max(num)+1 from history)")
        result = {"history_rows": len(history), "had_colorin_row": bool(color_rows),
                  "temperature_rows": len(temperature_rows), "temperature_enabled": wb_enabled,
                  "disabled_channelmixerrgb": True,
                  "colorin_blob_bytes": len(colorin_blob),
                  "temperature_blob_bytes": len(temperature_blob)}
    return result


def history_seed(database: Path, operation: str) -> bytes:
    with sqlite3.connect(database) as connection:
        row = connection.execute("select op_params from history where operation=? order by num desc limit 1",
                                 (operation,)).fetchone()
    if row is None or row[0] is None:
        raise RuntimeError(f"stock import has no {operation} history parameter blob")
    return bytes(row[0])


def corrupt_colour_version(source: Path, destination: Path, context: dict[str, object]) -> dict[str, object]:
    """Copy the NEF with its colour record's first version byte set to 9.

    No supported version starts with 9: 0800-0802 and 0228, and for the Z 7
    and Z 6 a zero first byte. The Python reader (reference/nef.py) must refuse
    the copy too, so the control is known to be unsupported before the module runs."""
    payload_offset = int(context["record_file_offset"])
    original = source.read_bytes()
    version = original[payload_offset:payload_offset + 4]
    if version.decode("ascii", "replace") != context["colour_version"] or version[:1] == b"9":
        raise ValueError("independent parser did not locate the colour record's version at its offset")
    modified = bytearray(original)
    modified[payload_offset] = ord("9")
    destination.write_bytes(modified)
    differences = [i for i, (a, b) in enumerate(zip(original, modified)) if a != b]
    if differences != [payload_offset]:
        raise RuntimeError("invalid-metadata fixture changed bytes outside the version marker")
    try:
        read_nef(destination)
    except ValueError:
        pass
    else:
        raise RuntimeError("the Python reader accepts the invalid-metadata control")
    return {"payload_offset": payload_offset, "changed_version_byte_offset": payload_offset,
            "original": version.decode("ascii"),
            "changed_to": bytes(modified[payload_offset:payload_offset + 4]).decode("ascii"),
            "changed_byte_offsets": differences, "original_sha256": sha256(source),
            "mutated_sha256": sha256(destination), "all_other_bytes_identical": True}


def command_for_export(host: Path, cli: Path, input_nef: Path, output_file: Path,
                       database: Path, case_dir: Path, *, dump: bool) -> list[str]:
    args = [windows_path(input_nef), windows_path(output_file),
            "--width", "0", "--height", "0", "--hq", "false",
            "--apply-custom-presets", "false", "--library", windows_path(database),
            "--core", "--configdir", windows_path(case_dir / "config"),
            "--cachedir", windows_path(case_dir / "cache"),
            "--tmpdir", windows_path(case_dir / "tmp"),
            "--conf", "write_sidecar_files=never",
            "-d", "opencl", "-d", "verbose"]
    if dump:
        args += ["-d", "pipe", "--dump-pipe", "colorin", "--dumpdir",
                 windows_path(case_dir / "dump")]
    return args


def run_export(host: Path, cli: Path, input_nef: Path, output_file: Path,
               database: Path, case_dir: Path, env: dict[str, str],
               timeout: int, *, dump: Path | None = None,
               log_name: str = "darktable-cli.log", conf: tuple[str, ...] = ()) -> dict[str, object]:
    """One darktable-cli export. dump: the folder that holds CLI_HOOKS; colorin's
    CPU input and output are then written to case_dir/dump as float32 PFMs."""
    for name in ("config", "cache", "tmp"):
        (case_dir / name).mkdir(parents=True, exist_ok=True)
    if dump:
        (case_dir / "dump").mkdir(parents=True, exist_ok=True)
    argv = command_for_export(host, cli, input_nef, output_file, database, case_dir, dump=dump is not None)
    for setting in conf:
        argv += ["--conf", setting]
    program = cli
    if dump:
        launcher, hooks = (dump / name for name in CLI_HOOKS)
        program, argv = launcher, [windows_path(hooks), windows_path(cli), *argv]
    result = invoke(program, argv, env=env, timeout=timeout)
    log_text = result.stdout + result.stderr
    log_path = case_dir / log_name
    log_path.write_text(log_text, encoding="utf-8")
    if "windows_cli_launcher:" in log_text:
        raise RuntimeError("the launcher of darktable-cli failed; inspect " + str(log_path))
    opencl_lines = [line for line in log_text.splitlines()
                    if re.search(r"opencl|gpu|device|fallback|processor", line, re.IGNORECASE)]
    return {"argv": [str(program), *argv], "returncode": result.returncode,
            "output_exists": output_file.exists(), "log": str(log_path.resolve()),
            "debug_channels": ["opencl", "verbose"] + (["pipe"] if dump else []),
            "opencl_log_evidence": opencl_lines,
            "log_tail": log_text[-5000:],
            "dump_files": [str(p.resolve()) for p in sorted((case_dir / "dump").rglob("*.pfm"))]
            if dump else []}


def parse_pfm(path: Path) -> dict[str, object]:
    with path.open("rb") as stream:
        magic = stream.readline().decode("ascii").strip()
        dimensions = stream.readline().decode("ascii").strip().split()
        scale = stream.readline().decode("ascii").strip()
        if magic not in ("PF", "Pf") or len(dimensions) != 2:
            raise ValueError(f"unexpected PFM header in {path}")
        width, height = map(int, dimensions)
        channels = 3 if magic == "PF" else 1
        endian = "<" if float(scale) < 0 else ">"
        expected = width * height * channels * 4
        payload = stream.read()
        if width <= 0 or height <= 0 or len(payload) != expected:
            raise ValueError(f"PFM payload size differs from its header: {path}")
    return {"path": str(path.resolve()), "header": magic, "width": width,
            "height": height, "channels": channels, "endianness": "little" if endian == "<" else "big",
            "payload_bytes": expected, "file_bytes": path.stat().st_size,
            "sha256": sha256(path)}


def verify_pfms(case_dir: Path) -> list[dict[str, object]]:
    files = sorted((case_dir / "dump").rglob("*.pfm"))
    if not files:
        raise RuntimeError("darktable emitted no colorin PFM debug buffers")
    kinds = sorted(match[1] for match in map(COLORIN_PFM.search, (path.name for path in files)) if match)
    if kinds != ["in", "out"]:
        raise RuntimeError(f"expected one colorin input and one output PFM, found {[p.name for p in files]}")
    return [parse_pfm(path) for path in files]


# compare_windows_pfm.py reads each valid case's colorin input and output
# PFMs, check_windows_exports.py its input PFM, both exports and the copied
# NEF; each removes the files it is the last reader of when it passes.
COLORIN_PFM = re.compile(r"_colorin_cpu_(in|out)\.pfm$")


# darktable's own debugging level: 1 GB for the pipe, which a full-size export of
# 45 megapixels exceeds in colorin at the memory factor the hooks then report.
TILING_CONF = ("resourcelevel=mini",)
TILED_CALL = re.compile(r"\*tiled\* ptp.*\bcolorin\b.*?(\d+)x(\d+) tiles")


def colorin_tiles(log: str) -> list[int]:
    """The tile count of each tiled colorin call the pipe's log reports."""
    return [int(match[1]) * int(match[2]) for match in map(TILED_CALL.search, log.splitlines()) if match]


def spent_buffers(case_dir: Path, *, colorin_read_later: bool) -> list[Path]:
    """A passed case's image files that no later step reads.

    No step reads the stock setup export or a stage dump other than colorin's
    input and output after this run, which records each dump's hash. Nothing
    reads the unsupported-version control's colorin dumps either."""
    dumps = sorted((case_dir / "dump").rglob("*.pfm"))
    if colorin_read_later:
        dumps = [path for path in dumps if not COLORIN_PFM.search(path.name)]
    return [case_dir / "stock.tif", *dumps]


def create_case_dirs(case: Path) -> None:
    case.mkdir(parents=True, exist_ok=False)
    for name in ("config", "cache", "tmp", "dump"):
        (case / name).mkdir()


def colorin_refusal(case_dir: Path, log: str, reason: str) -> dict[str, object]:
    """A refused version-9 case stopped in colorin with this reason's terminal error.

    colorin's input was dumped, so the pipe reached colorin; its log names the
    reason; and any colorin output dump holds zero RGB, never camera RGB."""
    dumps = sorted((case_dir / "dump").rglob("*.pfm"))
    inputs = [p for p in dumps if p.name.endswith("_colorin_cpu_in.pfm")]
    outputs = [p for p in dumps if p.name.endswith("_colorin_cpu_out.pfm")]
    if not inputs:
        raise RuntimeError(f"{case_dir.name}: the pipe did not reach colorin")
    message = REFUSALS[reason]
    if message not in log:
        raise RuntimeError(f"{case_dir.name}: colorin did not log {message!r}")
    zero_outputs = []
    for path in outputs:
        with path.open("rb") as stream:
            for _ in range(3):
                stream.readline()
            payload = stream.read()
        zero_outputs.append(not any(payload))  # +0.0 floats are all-zero bytes
    if not all(zero_outputs):
        raise RuntimeError(f"{case_dir.name}: a refused colorin call left nonzero RGB")
    return {"reason": reason, "logged": message, "colorin_input_dumps": len(inputs),
            "colorin_output_dumps": len(outputs), "colorin_output_dumps_zero": True}


# The terminal error colorin logs (darktable-5.8.0.patch, nikon_process).
REFUSALS = {"unsupported_model": "[colorin] Nikon scene input, metadata or parameters unsupported"}


def run_case(host: Path, cli: Path, probe: Path, input_nef: Path,
             case_dir: Path, env: dict[str, str], probe_env: dict[str, str],
             colorin_info: dict[str, object], temperature_info: dict[str, object],
             timeout: int, wb: tuple[int, int], *, invalid_metadata: bool = False,
             export_exr: bool = False, as_shot: bool = False, wb_enabled: bool = True,
             refusal: str | None = None, tiles: bool = False) -> dict[str, object]:
    """One export case. invalid_metadata: the Nikon export must fail without
    output; with refusal, it must stop in colorin with that reason's error.
    tiles: the host must split the Nikon export's colorin call."""
    create_case_dirs(case_dir)
    database = case_dir / "library.db"
    stock_out = case_dir / "stock.tif"
    stock = run_export(host, cli, input_nef, stock_out, database, case_dir, env,
                       timeout)
    if stock["returncode"] or not stock_out.is_file():
        raise RuntimeError("stock setup export failed; inspect " + str(stock["log"]))

    color_seed = history_seed(database, "colorin")
    temp_seed = history_seed(database, "temperature")
    seed_color_path = case_dir / "stock-colorin-params.bin"
    seed_temp_path = case_dir / "stock-temperature-params.bin"
    seed_color_path.write_bytes(color_seed)
    seed_temp_path.write_bytes(temp_seed)
    color_seed_arg = seed_color_path if len(color_seed) == int(colorin_info["size"]) else None
    if len(temp_seed) != int(temperature_info["size"]):
        raise RuntimeError("stock temperature blob size differs from native module introspection")
    color_params = case_dir / f"colorin-{PARAMS_VERSION}.bin"
    temp_params = case_dir / "temperature-wb.bin"
    color_created = emit_blob(probe, host, host / "lib/darktable/plugins/libcolorin.dll",
                               probe_env, timeout, color_params, seed=color_seed_arg,
                               nikon_colorin=True)
    red, blue = wb
    gains = (red / 512.0, 1.0, blue / 512.0)
    stored = IGNORED_GAINS if as_shot else gains
    setters = [f"red=float:{stored[0]:.10g}", "green=float:1", f"blue=float:{stored[2]:.10g}",
               "various=float:1", f"preset=int:{PRESET_AS_SHOT if as_shot else PRESET_USER}",
               "late_correction=int:0"]
    temperature_created = emit_blob(probe, host,
                                    host / "lib/darktable/plugins/libtemperature.dll",
                                    probe_env, timeout, temp_params, seed=seed_temp_path,
                                    setters=setters)
    activation = activate_history(database, color_params.read_bytes(), temp_params.read_bytes(),
                                  wb_enabled=wb_enabled)
    output_file = case_dir / "nikon-output.tif"
    if tiles:
        env = {**env, "NIKON_CLI_FORCE_TILES": "1", "WSLENV": env["WSLENV"] + ":NIKON_CLI_FORCE_TILES"}
    native = run_export(host, cli, input_nef, output_file, database, case_dir, env,
                        timeout, dump=probe.parent, conf=TILING_CONF if tiles else ())
    tile_counts = colorin_tiles(Path(native["log"]).read_text(encoding="utf-8"))
    if tiles and (not tile_counts or min(tile_counts) < 2):
        raise RuntimeError(f"{case_dir.name}: the host did not tile colorin: {tile_counts}")
    refused = None
    if invalid_metadata:
        if native["returncode"] == 0 or native["output_exists"]:
            raise RuntimeError("the Nikon export did not fail without publishing output")
        if refusal is not None:
            refused = colorin_refusal(case_dir, Path(native["log"]).read_text(encoding="utf-8"), refusal)
        pfm_records = []
    else:
        if native["returncode"] or not output_file.is_file():
            raise RuntimeError("Nikon export failed; inspect " + str(native["log"]))
        pfm_records = verify_pfms(case_dir)
    exr_export = None
    if export_exr and not invalid_metadata:
        exr_file = case_dir / "nikon-output.exr"
        exr_export = run_export(host, cli, input_nef, exr_file, database,
                                case_dir, env, timeout,
                                log_name="darktable-cli-exr.log")
        if exr_export["returncode"] or not exr_file.is_file():
            raise RuntimeError("Nikon EXR export failed; inspect " + str(exr_export["log"]))
    return {"wb_q9_rb": list(wb), "wb_rgb": list(gains), "as_shot_setting": as_shot,
            "stored_wb_rgb": list(stored), "colorin_params_version": PARAMS_VERSION,
            "stock_export": stock, "native_export": native,
            "native_exr_export": exr_export,
            "colorin_probe": color_created, "temperature_probe": temperature_created,
            "colorin_seed_bytes": len(color_seed), "colorin_seed_used": color_seed_arg is not None,
            "temperature_seed_bytes": len(temp_seed), "history_activation": activation,
            "pfm_buffers": pfm_records, "invalid_metadata_case": invalid_metadata,
            "wb_enabled": wb_enabled, "colorin_refusal": refused, "colorin_tiles": tile_counts}


def tiff_pixels(path: Path):
    import numpy as np
    from PIL import Image
    with Image.open(path) as image:
        return np.asarray(image)


def checkpoint(database: Path) -> None:
    with sqlite3.connect(database) as connection:
        connection.execute("pragma wal_checkpoint(TRUNCATE)")


def nikon_off_parity(refusing_host: Path, host: Path, input_nef: Path, case_dir: Path,
                     timeout: int) -> dict[str, object]:
    """The import's history (Nikon off) exported on the refusing host, then the
    same catalog copy on the default host: the pixels must be equal."""
    runs = {}
    for name, root in (("refusing", refusing_host), ("default", host)):
        sub = case_dir / name
        for directory in ("config", "cache", "tmp"):
            (sub / directory).mkdir(parents=True)
        if name == "default":
            shutil.copyfile(case_dir / "refusing" / "library.db", sub / "library.db")
        result = run_export(root, root / "bin/darktable-cli.exe", input_nef, sub / "stock.tif",
                            sub / "library.db", sub, wsl_env(root), timeout)
        if result["returncode"] or not (sub / "stock.tif").is_file():
            raise RuntimeError(f"the Nikon-off export on the {name} host failed; inspect {result['log']}")
        if name == "refusing":
            checkpoint(sub / "library.db")
        result["tiff_sha256"] = sha256(sub / "stock.tif")
        runs[name] = result
    with sqlite3.connect(case_dir / "refusing" / "library.db") as connection:
        nikon_rows = connection.execute("select count(*) from history where operation='colorin' "
                                        "and module=?", (PARAMS_VERSION,)).fetchone()[0]
    a, b = (tiff_pixels(case_dir / name / "stock.tif") for name in ("refusing", "default"))
    if a.shape != b.shape or not (a == b).all():
        raise RuntimeError("Nikon-off pixels on the default host differ from the refusing host's")
    return {"runs": runs, "history_colorin_1009_rows": nikon_rows, "shape": list(a.shape),
            "pixels_equal": True,
            "meaning": "the import's history, Nikon off, exported on the refusing host and then from the "
                       "same catalog copy on the default host"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", type=Path, required=True,
                        help="private app copy or private staged package root")
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--msys2-root", type=Path, required=True)
    parser.add_argument("--nef", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True,
                        help="new external evidence directory; must not already exist")
    parser.add_argument("--timeout", type=int, default=1200)
    parser.add_argument("--probe-only", action="store_true",
                        help="compile and inspect module APIs, but do not export images")
    parser.add_argument("--export-exr", action="store_true",
                        help="also export each valid Nikon WB case as OpenEXR")
    parser.add_argument("--as-shot", action="store_true",
                        help="also run the NEF's own as-shot Q9 pair")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--refused", action="store_true",
                      help="the build must refuse this camera: run only the NEF's as-shot Q9 "
                           "pair and require the Nikon export to fail without publishing output")
    mode.add_argument("--version9", action="store_true",
                      help="the NEF is a version-9 file and the pair is built by default: its as-shot, manual, "
                           "keyless and disabled white-balance cases export")
    parser.add_argument("--tiles", action="store_true",
                        help="also run 927/642 with darktable limited to 1 GB and colorin's memory factor raised, "
                             "which must split colorin's call into tiles (case tiles_927_642); needs a file of "
                             "about 45 megapixels")
    parser.add_argument("--refusing-host", type=Path,
                        help="with --version9: private copy holding a pair of the same source and core "
                             "built with NIKON_NEF_ADMIT_Z8=0, which must refuse a Z 8 file and give "
                             "the same Nikon-off pixels")
    parser.add_argument("--keep-buffers", action="store_true",
                        help="keep every image file; by default a passing run removes those "
                             "that neither compare_windows_pfm.py nor check_windows_exports.py reads")
    args = parser.parse_args()
    if args.tiles and (args.refused or args.probe_only):
        parser.error("--tiles needs exports")
    if args.version9 and (args.refusing_host is None or args.probe_only):
        parser.error("--version9 needs --refusing-host, and exports")
    if args.refusing_host is not None and not args.version9:
        parser.error("--refusing-host applies to --version9 only")
    output_created = False
    spent: list[Path] = []
    try:
        host = private_host(args.host)
        build, toolchain = args.build.resolve(), args.msys2_root.resolve()
        source_nef = args.nef.resolve()
        if not source_nef.is_file():
            raise FileNotFoundError(source_nef)
        output = args.output.resolve()
        if output.is_relative_to(host) or host.is_relative_to(output):
            raise ValueError("output and private host must be disjoint")
        output.mkdir(parents=True, exist_ok=False)
        output_created = True
        probe_dir = output / "probe"
        probe_dir.mkdir()
        candidate = host_manifest(host)
        (output / "HOST_BEFORE.json").write_text(json.dumps(candidate, indent=2, sort_keys=True) + "\n")
        probe_path = probe_dir / "windows_probe.exe"
        compile_record = compile_probe(build, toolchain, probe_path)
        cli = host / "bin/darktable-cli.exe"
        cli_result = invoke(cli, ["--version"], env=wsl_env(host), timeout=60)
        if cli_result.returncode:
            raise RuntimeError("private native CLI version check failed: " + cli_result.stderr)
        version_output = cli_result.stdout + cli_result.stderr
        if "darktable 5.8.0" not in version_output:
            raise RuntimeError("private CLI is not darktable 5.8.0: " + version_output)
        probe_env = wsl_env(host)
        colorin_info = describe_module(probe_path, host,
                                       host / "lib/darktable/plugins/libcolorin.dll",
                                       probe_env, 120)
        temperature_info = describe_module(probe_path, host,
                                           host / "lib/darktable/plugins/libtemperature.dll",
                                           probe_env, 120)
        if int(colorin_info["params_version"]) != PARAMS_VERSION:
            raise RuntimeError(f"private colorin module does not expose params version {PARAMS_VERSION}")
        if args.probe_only:
            report = {"schema": "nikon-darktable-windows-native-probe/1",
                      "status": "probe_pass", "host": str(host), "cli_version": version_output.strip(),
                      "compile": compile_record, "colorin": colorin_info,
                      "temperature": temperature_info,
                      "gate": "probe-only; pixel exports and failure case not run"}
        else:
            context, nef_hash = read_nef(source_nef), sha256(source_nef)
            input_dir = output / "input" / "Kåbo 2"
            input_dir.mkdir(parents=True)
            copied_nef = input_dir / source_nef.name
            shutil.copyfile(source_nef, copied_nef)
            if sha256(copied_nef) != nef_hash:
                raise RuntimeError("Unicode-path NEF copy changed source bytes")
            env = wsl_env(host)
            wb_cases = []
            # (Q9 pair, case directory, white balance enabled, as-shot setting)
            pairs = [((927, 642), "wb_927_642", True, False), ((878, 890), "wb_878_890", True, False)]
            if args.as_shot or args.refused or args.version9:
                levels = context["wb_levels"]
                ratios = [levels[0] * 512 / levels[1], levels[2] * 512 / levels[3]]
                if any(r != int(r) for r in ratios):
                    raise RuntimeError("as-shot gains are not exact Q9 values")
                as_shot = (int(ratios[0]), int(ratios[1]))
                pairs.append((as_shot, f"wb_as_shot_{as_shot[0]}_{as_shot[1]}", True, True))
            refusing = None
            if args.version9:
                if context["model"] not in VERSION9_MODELS:
                    raise RuntimeError(f"--version9 needs a version-9 NEF, not one of the {context['model']}")
                refusing_host = private_host(args.refusing_host)
                if (refusing_host == host or output.is_relative_to(refusing_host)
                        or refusing_host.is_relative_to(output)):
                    raise ValueError("refusing host, host and output must be disjoint")
                refusing_before = host_manifest(refusing_host)
                core, module = "bin/libdarktable.dll", "lib/darktable/plugins/libcolorin.dll"
                if refusing_before[core] != candidate[core] or refusing_before[module] == candidate[module]:
                    raise RuntimeError("the refusing host must hold the same core and another colorin")
                refusing_env = wsl_env(refusing_host)
                tag = f"{as_shot[0]}_{as_shot[1]}"
                # White balance other than as shot selects at the as-shot key with the manual code.
                pairs = [((927, 642), "wb_927_642", True, False), ((0, 512), "wb_0_512", True, False),
                         (as_shot, f"wb_disabled_{tag}", False, True), pairs[-1]]
                refusing = {
                    "host": str(refusing_host),
                    "pair": {"core": refusing_before[core], "colorin": refusing_before[module]}}
                if context["model"] == "NIKON Z 8":
                    label = f"refused_z8_off_{tag}"
                    refusing["refused_z8_off"] = run_case(
                        refusing_host, refusing_host / "bin/darktable-cli.exe", probe_path, copied_nef,
                        output / label, refusing_env, refusing_env, colorin_info, temperature_info, args.timeout,
                        as_shot, invalid_metadata=True, as_shot=True, refusal="unsupported_model")
                    spent += spent_buffers(output / label, colorin_read_later=False)
                refusing["nikon_off"] = nikon_off_parity(refusing_host, host, copied_nef, output / "nikon_off",
                                                   args.timeout)
                spent += [output / "nikon_off" / name / "stock.tif" for name in ("refusing", "default")]
                if host_manifest(refusing_host) != refusing_before:
                    raise RuntimeError("the refusing host's executables or DLLs changed during validation")
            if args.refused:
                pair, label, _, _ = pairs[-1]
                label = "refused_" + label
                refused = run_case(host, cli, probe_path, copied_nef, output / label, env,
                                   probe_env, colorin_info, temperature_info, args.timeout,
                                   pair, invalid_metadata=True, as_shot=True)
                spent = [copied_nef, *spent_buffers(output / label, colorin_read_later=False)]
                pairs = []
            for pair, label, enabled, as_shot_setting in pairs:
                wb_cases.append(run_case(host, cli, probe_path, copied_nef,
                                         output / label, env, probe_env,
                                         colorin_info, temperature_info, args.timeout, pair,
                                         export_exr=args.export_exr, as_shot=as_shot_setting,
                                         wb_enabled=enabled))
            if not args.refused:
                bad_dir = output / "invalid_metadata"
                bad_dir.mkdir()
                corrupt = bad_dir / copied_nef.name
                corruption = corrupt_colour_version(copied_nef, corrupt, context)
                invalid_case = run_case(host, cli, probe_path, corrupt, bad_dir / "case",
                                        env, probe_env, colorin_info, temperature_info,
                                        args.timeout, (927, 642), invalid_metadata=True)
                spent += [corrupt, *spent_buffers(bad_dir / "case", colorin_read_later=False)]
            tiled_case = None
            if args.tiles and pairs:
                tiled_case = run_case(host, cli, probe_path, copied_nef, output / "tiles_927_642", env, probe_env,
                                      colorin_info, temperature_info, args.timeout, (927, 642), tiles=True)
                spent += [*spent_buffers(output / "tiles_927_642", colorin_read_later=True),
                          output / "tiles_927_642/nikon-output.tif"]
            for _, label, _, _ in pairs:
                spent += spent_buffers(output / label, colorin_read_later=True)
            report = {"schema": "nikon-darktable-windows-native-validation/2",
                      "status": "pass", "host": str(host), "cli_version": version_output.strip(),
                      "compile": compile_record, "colorin": colorin_info,
                      "temperature": temperature_info,
                      "source": {"nef": str(source_nef), "sha256": nef_hash,
                                 "model": context["model"], "colour_group": context["group"],
                                 "colour_version": context["colour_version"],
                                 "nef_compression": context["nef_compression"],
                                 "body_q14": context["body_q14"], "colour_record_offset": context["record_file_offset"],
                                 "original_nef_untouched": True},
                      "wb_cases": wb_cases, "tiled_case": tiled_case}
            if args.version9:
                report.update({
                      "mode": "version9",
                      "invalid_metadata": {"mutation": corruption, "case": invalid_case},
                      "refusing_build": refusing,
                      "scope": ["native Windows CLI and plugin dynamic loading",
                                "the default pair exports a version-9 NEF as shot and with manual "
                                "gains, a zero red gain and disabled white balance; the colorin PFMs are "
                                "kept for compare_windows_pfm.py and the exports for "
                                "check_windows_exports.py",
                                "a pair of the same source built with NIKON_NEF_ADMIT_Z8=0 stops a Z 8 file's "
                                "as-shot history the same way",
                                "the import's history with Nikon off gives equal pixels on both hosts",
                                "an unsupported colour-record version fails without publishing TIFF"],
                      "limitations": ["headless CLI only; each case is a fresh pipe. The live as-shot -> changed "
                                      "-> restored sequence is check_windows_gui.py --version9",
                                      "the CLI's default OpenCL setting is preserved; the Nikon stage is CPU-only",
                                      "a refusal is judged from the export's exit, the missing TIFF, colorin's "
                                      "logged error and its dumps; there is no capture hook on Windows",
                                      "Nikon-off parity compares the two builds, not a pinned stock module",
                                      "PFM RGB buffers are kept for compare_windows_pfm.py"]})
            elif args.refused:
                report.update({
                      "refused_case": refused,
                      "scope": ["native Windows CLI and plugin dynamic loading",
                                "the build refuses this camera at its as-shot white balance: the Nikon "
                                "export fails without publishing TIFF"],
                      "limitations": ["headless CLI only; no GUI, undo, or user interaction coverage",
                                     "refusal only: no Nikon pixels are produced or compared"]})
            else:
                report.update({
                      "invalid_metadata": {"mutation": corruption, "case": invalid_case},
                      "scope": ["native Windows CLI and plugin dynamic loading",
                                "ordinary H-only Nikon path through native Windows RGB pixels",
                                "an unsupported colour-record version fails without publishing TIFF",
                                "TIFF and optional OpenEXR export when --export-exr is selected"],
                      "limitations": ["headless CLI only; no GUI, undo, or user interaction coverage",
                                     "the CLI's default OpenCL setting is preserved; debug logs record runtime availability, device selection and fallbacks",
                                     "OpenCL build support alone is not treated as evidence of GPU use by the CPU-only Nikon colorin module",
                                     "PFM RGB buffers are kept for compare_windows_pfm.py"]})
        after = host_manifest(host)
        (output / "HOST_AFTER.json").write_text(json.dumps(after, indent=2, sort_keys=True) + "\n")
        if candidate != after:
            raise RuntimeError("private host executable/DLL manifest changed during validation")
        report["host_hashes_unchanged"] = True
        report["host_file_count"] = len(candidate)
        report["original_nef_hash_after"] = sha256(source_nef)
        report["original_nef_unchanged"] = report.get("source", {}).get("sha256", sha256(source_nef)) == sha256(source_nef)
        (output / "RESULTS.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
        print(json.dumps(report, indent=2, sort_keys=True))
    except (OSError, ValueError, KeyError, RuntimeError, sqlite3.Error,
            subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
        try:
            if not output_created:
                raise RuntimeError("no fresh output directory created")
            after = host_manifest(host) if "host" in locals() else {}
            output_dir = args.output.resolve()
            (output_dir / "HOST_AFTER.json").write_text(json.dumps(after, indent=2, sort_keys=True) + "\n")
            before_path = output_dir / "HOST_BEFORE.json"
            before = json.loads(before_path.read_text(encoding="utf-8")) if before_path.exists() else {}
            error_report = {"schema": "nikon-darktable-windows-native-validation/2",
                            "status": "error", "error": str(exc),
                            "host": str(host) if "host" in locals() else None,
                            "host_hashes_unchanged": before == after if before else None,
                            "host_file_count": len(before) if before else None,
                            "original_nef": str(args.nef.resolve()),
                            "original_nef_sha256": sha256(args.nef.resolve()) if args.nef.is_file() else None,
                            "private_host_only": True}
            (output_dir / "RESULTS.json").write_text(json.dumps(error_report, indent=2, sort_keys=True) + "\n")
        except Exception:
            pass
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2), file=sys.stderr)
        return 2
    # After the passing receipt, so a failed removal cannot replace it.
    if not args.keep_buffers:
        remove_spent(spent)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
