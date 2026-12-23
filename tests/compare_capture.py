#!/usr/bin/env python3
"""Compare captured colorin float4 buffers with the independent Python reference.

capture_host.c writes the input and output of a colorin call and a sidecar
with its size and white balance. This tool reads the NEF itself
(reference/nef.py), calculates the output from the captured input
(reference/scene.py) and compares every pixel, in bounded batches. It never
uses the module's C code."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import numpy as np

from buffers import remove_spent
from reference.nef import read_nef, sha256
from reference.scene import CaptureReference


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-f32", required=True, type=Path,
                        help="captured input float4 buffer")
    parser.add_argument("--output-f32", required=True, type=Path,
                        help="captured output float4 buffer")
    parser.add_argument("--metadata-json", required=True, type=Path,
                        help="matching capture sidecar with dimensions and selected WB")
    parser.add_argument("--nef", required=True, type=Path,
                        help="the NEF the capture was made from")
    parser.add_argument("--chunk-pixels", type=int, default=65536)
    parser.add_argument("--report", type=Path,
                        help="optional JSON report destination")
    parser.add_argument("--keep-buffers", action="store_true",
                        help="keep both buffers; by default a pass written to --report removes them, "
                             "since this comparison is their last reader")
    args = parser.parse_args()
    try:
        if args.chunk_pixels < 1:
            raise ValueError("chunk-pixels must be positive")
        metadata = json.loads(args.metadata_json.read_text(encoding="utf-8"))
        width, height = int(metadata["width"]), int(metadata["height"])
        if width <= 0 or height <= 0:
            raise ValueError("capture dimensions must be positive")
        pixels = width * height
        expected_bytes = pixels * 4 * 4
        for path in (args.input_f32, args.output_f32):
            if path.stat().st_size != expected_bytes:
                raise ValueError(f"{path} size does not match {width}x{height} float4")

        context, nef_hash = read_nef(args.nef), sha256(args.nef)
        wb_enabled = bool(metadata.get("wb_enabled", True))
        gains = metadata.get("wb", [1.0, 1.0, 1.0]) if wb_enabled else [1.0, 1.0, 1.0]
        # The sidecar prints darktable's float32 coefficients with %.9g, which
        # round-trips only through float32: 721/512 prints as 1.40820312.
        gains = [float(np.float32(value)) for value in gains]
        if metadata.get("nikon_scene") != 1:
            raise ValueError("the capture was not made with Nikon on")
        reference = CaptureReference(context["body_q14"], gains, as_shot=context, group=context["group"],
                                     wb_enabled=wb_enabled)

        maximum_absolute = 0.0
        maximum_ratio = 0.0
        bad_rgb = 0
        bad_alpha = 0
        pixels_seen = 0
        first_mismatch = None
        with args.input_f32.open("rb") as src, args.output_f32.open("rb") as dst:
            while pixels_seen < pixels:
                count = min(args.chunk_pixels, pixels - pixels_seen)
                inp = np.fromfile(src, dtype="<f4", count=count * 4).reshape(count, 4)
                actual = np.fromfile(dst, dtype="<f4", count=count * 4).reshape(count, 4)
                expected_rgb = reference.apply(inp[:, :3].astype(np.float64)).astype(np.float32)
                delta = np.abs(actual[:, :3].astype(np.float64) - expected_rgb.astype(np.float64))
                allowed = 2e-6 + 2e-6 * np.abs(expected_rgb.astype(np.float64))
                ratio = np.divide(delta, allowed, out=np.zeros_like(delta), where=allowed != 0)
                failed = (~np.isfinite(actual[:, :3])) | (~np.isfinite(expected_rgb)) | (delta > allowed)
                bad_rgb += int(np.count_nonzero(failed))
                if delta.size:
                    maximum_absolute = max(maximum_absolute, float(np.max(delta)))
                    maximum_ratio = max(maximum_ratio, float(np.max(ratio)))
                alpha_diff = actual[:, 3].view(np.uint32) != inp[:, 3].view(np.uint32)
                bad_alpha += int(np.count_nonzero(alpha_diff))
                if first_mismatch is None and (np.any(failed) or np.any(alpha_diff)):
                    local = np.argwhere(failed)
                    if local.size:
                        row, channel = map(int, local[0])
                        first_mismatch = {
                            "pixel": pixels_seen + row,
                            "channel": channel,
                            "actual": float(actual[row, channel]),
                            "expected": float(expected_rgb[row, channel]),
                            "absolute_error": float(delta[row, channel]),
                            "allowed_error": float(allowed[row, channel]),
                        }
                    else:
                        row = int(np.flatnonzero(alpha_diff)[0])
                        first_mismatch = {"pixel": pixels_seen + row,
                                          "channel": "alpha_bits",
                                          "input_bits": int(inp[row, 3].view(np.uint32)),
                                          "output_bits": int(actual[row, 3].view(np.uint32))}
                pixels_seen += count

        report = {
            "schema": "nikon-darktable-capture-comparison/2",
            "status": "pass" if bad_rgb == 0 and bad_alpha == 0 else "mismatch",
            "capture": {"metadata": str(args.metadata_json.resolve()),
                        "width": width, "height": height,
                        "wb_enabled": wb_enabled, "wb_rgb": gains,
                        "q9_rb_truncated": reference.applied_q9, "selector_q9_rb": reference.q9,
                        "as_shot_context": reference.as_shot_context, "blend": reference.blend,
                        "selector_auxiliary": reference.auxiliary, "selector_gate": reference.gate,
                        "nef_white_balance_text": context["white_balance_text"],
                        "batch_pixels": args.chunk_pixels},
            "source": {"nef": str(args.nef.resolve()), "nef_sha256": nef_hash,
                       "model": context["model"], "colour_group": context["group"],
                       "colour_version": context["colour_version"], "body_q14": context["body_q14"]},
            "reference": "reference/scene.py and reference/nef.py, which share no code with the module",
            "buffers": {"input": {"path": str(args.input_f32.resolve()), "sha256": sha256(args.input_f32)},
                        "output": {"path": str(args.output_f32.resolve()), "sha256": sha256(args.output_f32)}},
            "comparison": {"pixels": pixels_seen, "rgb_values_outside_2e-6_plus_relative_tolerance": bad_rgb,
                           "alpha_bit_mismatches": bad_alpha,
                           "maximum_absolute_error": maximum_absolute,
                           "maximum_error_over_tolerance": maximum_ratio,
                           "first_mismatch": first_mismatch},
            "limitations": [
                "The white balance is the one the sidecar records; this does not check how darktable produced it.",
                "This checks that the module does what the reference says, not that the result equals Nikon's rendering.",
            ],
        }
        serialized = json.dumps(report, indent=2, sort_keys=True) + "\n"
        if args.report:
            args.report.write_text(serialized, encoding="utf-8")
        print(serialized, end="")
        if report["status"] != "pass":
            return 1
        if args.report and not args.keep_buffers:
            remove_spent([args.input_f32, args.output_f32])
        return 0
    except (OSError, KeyError, TypeError, ValueError, OverflowError, RuntimeError) as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
