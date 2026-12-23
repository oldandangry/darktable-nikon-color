#!/usr/bin/env python3
"""Run the scene goldens through the C helper as the Windows (UCRT) compiler builds it.

The same goldens as test_core.py: every version-8 and version-9 colour group,
in binary64 and through the float RGBA path. Runs in WSL with an MSYS2 tree
(tools/prepare_windows_sdk.py)."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shlex
import struct
import subprocess
import sys
import tempfile

from test_core import FIXTURES, GROUPS, INCLUDE, SOURCE, VERSION9, _assert_close, fixture, version8_cases

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from layout import WORK  # noqa: E402


RUNNER = Path(__file__).with_name("windows_core_runner.c")
MSYS = WORK / "toolchain/msys64-5.8.0"
EVIDENCE = WORK / "build/evidence/windows-core-math"
GOLDENS = ("scene_inputs.json", "scene_golden_version8.json", "scene_golden_version9.json")
ALPHA_BITS = 0x7FC12345


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _msys_path(path: Path) -> str:
    value = str(path.resolve())
    if value.startswith("/mnt/") and value[6:7] == "/":
        return "/" + value[len("/mnt/"):]
    raise ValueError(f"path is outside the Windows drives: {path}")


def _compile(bash: Path, exe: Path) -> str:
    command = "export PATH=/ucrt64/bin:/usr/bin:$PATH; " + " ".join(shlex.quote(part) for part in (
        "gcc", "-std=c11", "-O2", "-fno-fast-math", "-ffp-contract=off",
        "-Wall", "-Wextra", "-Werror", "-I" + _msys_path(INCLUDE),
        _msys_path(SOURCE), _msys_path(RUNNER), "-lm", "-o", _msys_path(exe),
    ))
    # A shell is required for MSYS2's UCRT environment; all paths are fixed local paths.
    completed = subprocess.run([str(bash), "-lc", command], check=True, text=True, capture_output=True)
    version = subprocess.run(
        [str(bash), "-lc", "export PATH=/ucrt64/bin:/usr/bin:$PATH; gcc --version | head -1"],
        check=True, text=True, capture_output=True,
    ).stdout.strip()
    if completed.stdout.strip() or completed.stderr.strip():
        raise RuntimeError(f"unexpected compiler output: {completed.stdout}{completed.stderr}")
    return version


def _row(body, q9, group, auxiliary, gate, blend, camera, rec2020, rec2020_f32=None) -> tuple:
    rgb = tuple(struct.unpack("<f", struct.pack("<f", float(v)))[0] for v in camera)
    return (body, q9, group, auxiliary, gate, int(blend), tuple(float(v) for v in camera),
            [*rgb, struct.unpack("<f", struct.pack("<I", ALPHA_BITS))[0]], rec2020, rec2020_f32)


def _version8_records(inputs: dict, golden: dict) -> tuple[list[tuple], int]:
    rows, selectors = [], 0
    for name, source, case, count in version8_cases(inputs, golden):
        selectors += 1
        for camera, rec2020 in zip(source["camera_inputs"][:count], case["rec2020"], strict=True):
            rows.append(_row(source["body_q14"], case["q9_rb"], GROUPS[name], case["auxiliary"], case["gate"],
                             case["blend"], camera, rec2020))
    return rows, selectors


def _version9_records(inputs: dict, record: dict, group: int) -> tuple[list[tuple], int]:
    """A version-9 group's bodies, as test_core.py reads them: the synthetic
    bodies' own inputs, or the first synthetic body's for the sample body."""
    rows, selectors = [], 0
    base = len(inputs["base_probes"])
    synthetic = {body["name"]: body["camera_inputs"] for body in inputs["bodies"]}
    for body in record["bodies"]:
        pixels = synthetic.get(body["name"], inputs["bodies"][0]["camera_inputs"])
        for case in body["cases"]:
            selectors += 1
            vectors = (pixels if case["inputs"] == "all" else pixels[:base]) + body["seam_inputs"]
            rounded = case.get("rec2020_float32_input")
            for i, (camera, rec2020) in enumerate(zip(vectors, case["rec2020"], strict=True)):
                rows.append(_row(body["body_q14"], case["q9_rb"], group, case["auxiliary"], case["gate"],
                                 case["blend"], camera, rec2020, rounded[i] if rounded else None))
    return rows, selectors


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--msys-root", type=Path, default=MSYS)
    parser.add_argument("--evidence-dir", type=Path, default=EVIDENCE)
    args = parser.parse_args()
    bash = args.msys_root / "usr/bin/bash.exe"
    inputs = fixture("scene_inputs.json", "nikon-scene-inputs/1")
    rows, version8_selectors = _version8_records(
        inputs, fixture("scene_golden_version8.json", "nikon-scene-golden-version8/1"))
    version8_samples = len(rows)
    golden = fixture("scene_golden_version9.json", "nikon-scene-golden-version9/1")
    version9_selectors = 0
    for name in VERSION9:
        group_rows, count = _version9_records(inputs, golden["groups"][name], GROUPS[name])
        rows += group_rows
        version9_selectors += count
    if (version8_selectors, version9_selectors) != (70, 72):
        raise AssertionError(f"unexpected fixture scope: {version8_selectors} and {version9_selectors} selectors")
    selector_count = version8_selectors + version9_selectors

    args.evidence_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="windows-scene-math-", dir=args.evidence_dir) as tmp:
        tmp_path = Path(tmp)
        exe, input_path, output_path = tmp_path / "scene_runner.exe", tmp_path / "input.bin", tmp_path / "output.bin"
        compiler = _compile(bash, exe)
        with input_path.open("wb") as stream:
            stream.write(struct.pack("<I", len(rows)))
            for body, q9, group, auxiliary, gate, _blend, camera, rgba, _expected, _f32 in rows:
                stream.write(struct.pack("<9h2iiii3d4f", *body, *q9, group, auxiliary, gate, *camera, *rgba))
        command = " ".join(shlex.quote(part) for part in (_msys_path(exe), _msys_path(input_path), _msys_path(output_path)))
        subprocess.run([str(bash), "-lc", command], check=True, capture_output=True)
        data = output_path.read_bytes()
        if len(data) != 4 + len(rows) * 80:
            raise AssertionError(f"unexpected output length: {len(data)}")
        count, = struct.unpack_from("<I", data)
        if count != len(rows):
            raise AssertionError(f"native runner returned {count} records")
        max_abs = 0.0
        max_pixel_delta = 0.0
        f32_checked = 0
        for i, (body, q9, group, _auxiliary, _gate, blend, _camera, rgba, expected, expected_f32) in enumerate(rows):
            offset = 4 + i * 80
            status, actual_blend, actual_r, actual_b = struct.unpack_from("<4i", data, offset)
            expected_native = struct.unpack_from("<3d", data, offset + 16)
            expected_wrapper = struct.unpack_from("<3d", data, offset + 40)
            out_r, out_g, out_b, _out_a = struct.unpack_from("<4f", data, offset + 64)
            if status != 0 or (actual_blend, actual_r, actual_b) != (blend, *q9):
                raise AssertionError(f"row {i} prepare/pixel status or exact selector mismatch")
            for got, wanted in zip(expected_native, expected):
                _assert_close(got, float(wanted))
                max_abs = max(max_abs, abs(got - float(wanted)))
            actual = (out_r, out_g, out_b)
            for got, wanted in zip(actual, expected_wrapper):
                wanted_f32, = struct.unpack("<f", struct.pack("<f", wanted))
                try:
                    _assert_close(got, wanted_f32, float32=True)
                except AssertionError as error:
                    raise AssertionError(f"row {i}, group {group}, level {blend}, Q9 {q9}, body {body}: {error}") from error
                max_pixel_delta = max(max_pixel_delta, abs(got - wanted_f32))
            if expected_f32 is not None:
                # The golden's own result for the float32-rounded input.
                for got, wanted in zip(actual, expected_f32):
                    _assert_close(got, float(wanted), float32=True)
                f32_checked += 1
            alpha_bits, = struct.unpack("<I", struct.pack("<f", _out_a))
            if alpha_bits != ALPHA_BITS:
                raise AssertionError(f"row {i} alpha payload changed: 0x{alpha_bits:08x}")
        # Failure handling is separately exercised by the C helper's Linux contract suite.
        report = {
            "schema": "nikon-windows-native-core-golden/2",
            "compiler": compiler,
            "flags": ["-std=c11", "-O2", "-fno-fast-math", "-ffp-contract=off", "-Wall", "-Wextra", "-Werror"],
            "fixtures": {name: _sha(FIXTURES / name) for name in GOLDENS},
            "version8_pixel_samples": version8_samples, "version9_pixel_samples": len(rows) - version8_samples,
            "float32_input_goldens_checked": f32_checked,
            "groups": sorted(GROUPS, key=GROUPS.get),
            "source_sha256": _sha(SOURCE),
            "runner_sha256": _sha(RUNNER),
            "pixel_samples": len(rows), "exact_selectors": selector_count,
            "alpha_nan_payload_preserved": True,
            "max_abs_native_double_error_vs_independent_golden": max_abs,
            "max_abs_float32_wrapper_delta_vs_native_quantized_input": max_pixel_delta,
            "scope_limit": "native Windows UCRT binary math only; does not exercise the full host or OpenCL backend",
        }
        report_path = args.evidence_dir / "windows-core-math.json"
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"PASS: {len(rows)} Windows/UCRT samples in eight colour groups ({version8_samples} version-8, "
              f"{len(rows) - version8_samples} version-9, {f32_checked} against the float32-input goldens), "
              f"{selector_count} exact selectors; max abs {max_abs:.9g}")
        print(f"Receipt: {report_path}")


if __name__ == "__main__":
    main()
