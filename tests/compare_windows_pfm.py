#!/usr/bin/env python3
"""Compare the colorin PFM dumps of a Windows darktable with the independent Python reference.

darktable's debug PFM stores three RGB channels, so this check compares every
captured RGB value. Alpha is checked by the portable float4 core tests. For a
sample file recorded in fixtures/nikon_states.json the reference must also
select the blend level Nikon's own software chose.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import numpy as np

from buffers import remove_spent
from reference.nef import read_nef, sha256
from reference.scene import CaptureReference
import version9_files


# The recorded version-9 files, with their levels as shot and under any other
# white balance.
RECORDED = version9_files.load()


def pfm_array(path: Path):
    with path.open("rb") as stream:
        magic = stream.readline().decode("ascii", "strict").strip()
        if magic != "PF":
            raise ValueError(f"expected three-channel PFM (`PF`), got {magic!r}: {path}")
        line = stream.readline()
        while line.startswith(b"#"):
            line = stream.readline()
        dims = line.decode("ascii", "strict").strip().split()
        if len(dims) != 2:
            raise ValueError(f"invalid PFM dimensions: {path}")
        width, height = map(int, dims)
        scale = float(stream.readline().decode("ascii", "strict").strip())
        offset = stream.tell()
    if width <= 0 or height <= 0 or not np.isfinite(scale) or scale == 0:
        raise ValueError(f"invalid PFM size or scale: {path}")
    expected = width * height * 3 * 4
    if path.stat().st_size - offset != expected:
        raise ValueError(f"PFM payload length does not match its header: {path}")
    dtype = np.dtype("<f4" if scale < 0 else ">f4")
    array = np.memmap(path, dtype=dtype, mode="r", offset=offset,
                      shape=(height, width, 3), order="C")
    return array, {"path": str(path.resolve()), "sha256": sha256(path),
                   "width": width, "height": height, "channels": 3,
                   "endianness": "little" if scale < 0 else "big",
                   "scale": abs(scale), "bottom_up_rows": True}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-pfm", required=True, type=Path)
    parser.add_argument("--output-pfm", required=True, type=Path)
    parser.add_argument("--nef", required=True, type=Path)
    request = parser.add_mutually_exclusive_group(required=True)
    request.add_argument("--wb-q9", nargs=2, type=int, metavar=("RED", "BLUE"),
                         help="red and blue Q9 integers requested in the capture history")
    request.add_argument("--wb-disabled", action="store_true",
                         help="the history's white balance was disabled; colorin takes unity gains")
    parser.add_argument("--chunk-pixels", type=int, default=65536)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--keep-buffers", action="store_true",
                        help="keep the output PFM; by default a pass written to --report removes it, "
                             "since no other step reads it (check_windows_exports.py reads the input PFM)")
    args = parser.parse_args()
    try:
        if args.chunk_pixels < 1:
            raise ValueError("chunk-pixels must be positive")
        context, nef_hash = read_nef(args.nef), sha256(args.nef)
        input_rgb, input_info = pfm_array(args.input_pfm)
        output_rgb, output_info = pfm_array(args.output_pfm)
        if input_rgb.shape != output_rgb.shape:
            raise ValueError("input/output PFM dimensions differ")
        gains = [1.0, 1.0, 1.0] if args.wb_disabled else [args.wb_q9[0] / 512.0, 1.0, args.wb_q9[1] / 512.0]
        reference = CaptureReference(context["body_q14"], gains, as_shot=context, group=context["group"],
                                     wb_enabled=not args.wb_disabled)
        recorded = version9_files.expected(RECORDED, nef_hash, manual=not reference.as_shot_context)
        if recorded is not None:
            if reference.blend != recorded["blend"]:
                raise ValueError(f"the reference's level {reference.blend} is not {recorded['blend']} "
                                 f"({recorded['source']})")
            recorded = {**recorded, "selector_q9_rb": reference.q9, "selector_auxiliary": reference.auxiliary,
                        "reference_blend_equal": True}
        expected_tolerance = 2e-6
        maximum_absolute = 0.0
        maximum_ratio = 0.0
        bad_rgb = 0
        first_mismatch = None
        height, width, _ = input_rgb.shape
        total = height * width
        for start in range(0, total, args.chunk_pixels):
            stop = min(start + args.chunk_pixels, total)
            rows_in = np.asarray(input_rgb.reshape(total, 3)[start:stop], dtype=np.float64)
            rows_out = np.asarray(output_rgb.reshape(total, 3)[start:stop], dtype=np.float64)
            if abs(input_info["scale"] - 1.0) != 0:
                rows_in *= input_info["scale"]
            if abs(output_info["scale"] - 1.0) != 0:
                rows_out *= output_info["scale"]
            expected = reference.apply(rows_in).astype(np.float32).astype(np.float64)
            delta = np.abs(rows_out - expected)
            allowed = expected_tolerance + expected_tolerance * np.abs(expected)
            failed = (~np.isfinite(rows_out)) | (~np.isfinite(expected)) | (delta > allowed)
            bad_rgb += int(np.count_nonzero(failed))
            if delta.size:
                maximum_absolute = max(maximum_absolute, float(np.max(delta)))
                ratio = np.divide(delta, allowed, out=np.zeros_like(delta), where=allowed != 0)
                maximum_ratio = max(maximum_ratio, float(np.max(ratio)))
            if first_mismatch is None and np.any(failed):
                row, channel = map(int, np.argwhere(failed)[0])
                first_mismatch = {"pixel": start + row, "channel": channel,
                                  "actual": float(rows_out[row, channel]),
                                  "expected": float(expected[row, channel]),
                                  "absolute_error": float(delta[row, channel]),
                                  "allowed_error": float(allowed[row, channel])}

        report = {
            "schema": "nikon-darktable-windows-pfm-comparison/2",
            "status": "pass" if bad_rgb == 0 else "mismatch",
            "capture": {"width": width, "height": height,
                        "wb_enabled": not args.wb_disabled,
                        "wb_q9_rb_requested": None if args.wb_disabled else list(args.wb_q9),
                        "wb_q9_rb_truncated": reference.applied_q9, "wb_rgb": gains,
                        "selector_q9_rb": reference.q9, "as_shot_context": reference.as_shot_context,
                        "blend": reference.blend, "selector_auxiliary": reference.auxiliary,
                        "selector_gate": reference.gate,
                        "batch_pixels": args.chunk_pixels},
            "source": {"nef_name": args.nef.name, "nef_sha256": nef_hash,
                       "model": context["model"], "colour_group": context["group"],
                       "colour_version": context["colour_version"]},
            "recorded_state": recorded,
            "reference": "reference/scene.py and reference/nef.py, which share no code with the module",
            "buffers": {"input": input_info, "output": output_info},
            "comparison": {"rgb_values_outside_2e-6_plus_relative_tolerance": bad_rgb,
                           "maximum_absolute_error": maximum_absolute,
                           "maximum_error_over_tolerance": maximum_ratio,
                           "first_mismatch": first_mismatch},
            "alpha": "not present in darktable debug PFM; alpha bit-preservation is covered by float4 portable tests",
            "limitations": ["PFM stores RGB only; this report makes no Windows alpha-bit claim.",
                            "The Q9 gains come from the arguments and the edited history, not from the running "
                            "module; pixel agreement alone does not prove that key.",
                            "This checks that the module does what the reference says, not that the result equals "
                            "Nikon's rendering."],
        }
        serialized = json.dumps(report, indent=2, sort_keys=True) + "\n"
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(serialized, encoding="utf-8")
        print(serialized, end="")
        if report["status"] != "pass":
            return 1
        if args.report and not args.keep_buffers:
            del output_rgb  # release its memory map before removing the file
            remove_spent([args.output_pfm])
        return 0
    except (OSError, KeyError, TypeError, ValueError, OverflowError, RuntimeError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
