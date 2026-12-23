#!/usr/bin/env python3
"""Decode and validate TIFF/OpenEXR outputs from native Windows CLI runs."""

from __future__ import annotations

import argparse
import importlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import sys

import numpy as np
import OpenEXR
from PIL import Image
from PIL import _imaging
import rawpy
from buffers import remove_spent
from geometry import expected_size as host_size
from reference.nef import sha256


# Each run's expected geometry comes from its own NEF through LibRaw, a decoder
# independent of darktable: the visible size, less the pinned rawspeed's crop
# (the Z 9's 12 columns), transposed when LibRaw's flip is a quarter turn (5 or
# 6), as geometry.py derives it. The colorin input PFM and both exports must
# have exactly that size, since darktable orients the image before colorin.


def _copied_nef(evidence_dir: Path) -> tuple[Path, dict[str, object]]:
    """The run's Unicode-path copy of its NEF, and the source it records."""
    source = json.loads((evidence_dir / "RESULTS.json").read_text(encoding="utf-8"))["source"]
    return evidence_dir / "input" / "Kåbo 2" / Path(source["nef"]).name, source


def _expected_size(evidence_dir: Path) -> tuple[tuple[int, int], dict[str, object]]:
    """Width and height the run's NEF must export at, and how LibRaw read them."""
    nef, source = _copied_nef(evidence_dir)
    if sha256(nef) != source["sha256"]:
        raise ValueError(f"{nef}: the run's copied NEF differs from its recorded source")
    expected, geometry = host_size(nef, source["model"], source["nef_compression"])
    return tuple(expected), {"nef_sha256": source["sha256"], **geometry}


def _colorin_size(case: Path) -> tuple[int, int]:
    """Width and height of the case's colorin input PFM."""
    inputs = sorted((case / "dump").rglob("*_colorin_cpu_in.pfm"))
    if len(inputs) != 1:
        raise FileNotFoundError(f"{case}: expected one colorin input PFM, found {len(inputs)}")
    with inputs[0].open("rb") as stream:
        if stream.readline().strip() != b"PF":
            raise ValueError(f"not a colour PFM: {inputs[0]}")
        width, height = map(int, stream.readline().split())
    return width, height


def _spent(evidence_dir: Path, cases: list[Path]) -> list[Path]:
    """A decoded run's image files that no step reads after this one.

    Only this decode reads the exports. compare_windows_pfm.py also reads the
    colorin PFMs, and may be given the copied NEF; it removes the output PFM
    when it passes. So the input PFM is spent once its output PFM is gone, and
    the copy once no case has one left: a decode run before that comparison
    leaves it its inputs."""
    spent, outputs_left = [], False
    for case in cases:
        spent += [case / "nikon-output.tif", case / "nikon-output.exr"]
    # a --tiles run's extra case has no export left, only its PFMs
    for case in [*cases, *evidence_dir.glob("tiles_*")]:
        if any((case / "dump").rglob("*_colorin_cpu_out.pfm")):
            outputs_left = True
        else:
            spent += sorted((case / "dump").rglob("*_colorin_cpu_in.pfm"))
    if not outputs_left:
        spent.append(_copied_nef(evidence_dir)[0])
    return spent


def _validate_tiff(path: Path, size: tuple[int, int]) -> dict[str, object]:
    with Image.open(path) as image:
        if image.format != "TIFF":
            raise ValueError(f"unexpected decoded TIFF format: {path} {image.format}")
        image.load()
        pixels = np.asarray(image)
        if image.size != size or pixels.shape[:2] != (size[1], size[0]):
            raise ValueError(f"unexpected TIFF dimensions: {path} {image.size} {pixels.shape}")
        if image.mode != "RGB" or pixels.shape != (size[1], size[0], 3):
            raise ValueError(f"unexpected TIFF channel layout: {path} mode={image.mode} shape={pixels.shape}")
        finite = bool(np.isfinite(pixels).all()) if np.issubdtype(pixels.dtype, np.floating) else True
        if not finite:
            raise ValueError(f"TIFF contains non-finite values: {path}")
        return {
            "format": "TIFF", "width": image.width, "height": image.height,
            "mode": image.mode, "shape": list(pixels.shape), "dtype": str(pixels.dtype),
            "finite": finite, "sample_min": int(pixels.min()), "sample_max": int(pixels.max()),
        }


def _validate_exr(path: Path, size: tuple[int, int]) -> dict[str, object]:
    image = OpenEXR.File(str(path), separate_channels=True)
    header = image.header()
    low, high = header["dataWindow"]
    width = int(high[0] - low[0] + 1)
    height = int(high[1] - low[1] + 1)
    if (width, height) != size:
        raise ValueError(f"unexpected OpenEXR dimensions: {path} {(width, height)}")
    channels = {}
    for name, channel in image.channels().items():
        pixels = channel.pixels
        if pixels.shape != (size[1], size[0]):
            raise ValueError(f"unexpected OpenEXR channel dimensions: {path} {name} {pixels.shape}")
        if not np.isfinite(pixels).all():
            raise ValueError(f"OpenEXR channel {name} contains non-finite values: {path}")
        channels[name] = {
            "dtype": str(pixels.dtype), "shape": list(pixels.shape),
            "finite_samples": int(pixels.size), "min": float(pixels.min()),
            "max": float(pixels.max()),
        }
    if not {"R", "G", "B"}.issubset(channels):
        raise ValueError(f"OpenEXR is missing RGB channels: {path} {sorted(channels)}")
    return {"format": "OpenEXR", "width": width, "height": height,
            "channels": channels, "finite": True}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", type=Path, action="append", required=True,
                        help="native check_windows.py output directory; repeat for each NEF context")
    parser.add_argument("--report", type=Path, required=True,
                        help="external JSON receipt path")
    parser.add_argument("--writer-openexr-version", default="3.5.5",
                        help="OpenEXR version used by the matched Windows host/build")
    parser.add_argument("--keep-buffers", action="store_true",
                        help="keep the exports, colorin input PFMs and copied NEFs; by default a "
                             "passing decode removes them once compare_windows_pfm.py has passed")
    args = parser.parse_args()

    receipts = []
    expected_count = 0
    runs = []
    for evidence_dir in args.evidence_dir:
        cases = sorted(p.name for p in evidence_dir.resolve().iterdir() if p.is_dir() and p.name.startswith("wb_"))
        mode = json.loads((evidence_dir / "RESULTS.json").read_text(encoding="utf-8")).get("mode")
        if mode == "version9":
            # A version-9 run exports as shot, at manual and keyless gains, and with white balance disabled.
            kinds = sorted(re.sub(r"_\d+_\d+$", "", name) for name in cases)
            if kinds != ["wb", "wb", "wb_as_shot", "wb_disabled"] \
                    or not {"wb_927_642", "wb_0_512"} <= set(cases):
                raise FileNotFoundError(f"{evidence_dir}: a version-9 run needs its as-shot, manual, keyless and "
                                        f"disabled cases, found {cases}")
        elif not {"wb_927_642", "wb_878_890"} <= set(cases):
            raise FileNotFoundError(f"{evidence_dir}: missing a required WB case")
        runs.append((evidence_dir.resolve(), [evidence_dir.resolve() / name for name in cases]))
        expected_count += 2 * len(cases)
        size, geometry = _expected_size(evidence_dir.resolve())
        for case_name in cases:
            case = evidence_dir.resolve() / case_name
            full = _colorin_size(case)
            if full != size:
                raise ValueError(f"unexpected colorin input dimensions: {case} {full}, expected {size}")
            for extension, validator in (("tif", _validate_tiff), ("exr", _validate_exr)):
                path = case / f"nikon-output.{extension}"
                if not path.is_file():
                    raise FileNotFoundError(path)
                decoded = validator(path, size)
                receipts.append({
                    "context": evidence_dir.name, "wb_case": case_name,
                    "path": str(path), "bytes": path.stat().st_size,
                    "sha256": sha256(path), "source_geometry": geometry, "colorin_input_size": list(full),
                    **decoded,
                })
                print(f"PASS {extension.upper()} {evidence_dir.name}/{case_name}")

    if len(receipts) != expected_count:
        raise AssertionError("did not validate both TIFF and OpenEXR outputs for every WB case")
    numpy_multiarray = importlib.import_module("numpy._core._multiarray_umath")
    report = {
        "schema": "nikon-windows-export-decode-validation/1",
        "status": "pass",
        "expected_dimensions": "each run's NEF through LibRaw: visible size, less the pinned rawspeed's crop "
                               "(geometry.py), transposed for a quarter-turn flip; the colorin input PFM, "
                               "TIFF and OpenEXR must all have it",
        "decoder_environment": {
            "command_argv": [sys.executable, *sys.argv],
            "python_executable": sys.executable,
            "python_version": sys.version.split()[0],
            "pythonpath_environment": os.environ.get("PYTHONPATH"),
            "pillow": importlib.metadata.version("Pillow"),
            "pillow_imaging_extension_path": _imaging.__file__,
            "pillow_imaging_extension_sha256": sha256(Path(_imaging.__file__)),
            "numpy": np.__version__,
            "rawpy": rawpy.__version__,
            "libraw": ".".join(map(str, rawpy.libraw_version)),
            "openexr_python": OpenEXR.__version__,
            "openexr_python_path": OpenEXR.__file__,
            "openexr_extension_sha256": sha256(Path(OpenEXR.__file__)),
            "numpy_multiarray_extension_path": numpy_multiarray.__file__,
            "numpy_multiarray_extension_sha256": sha256(Path(numpy_multiarray.__file__)),
            "native_windows_writer_openexr": args.writer_openexr_version,
            "version_difference": f"Independent decoder OpenEXR {OpenEXR.__version__}; configured native writer OpenEXR {args.writer_openexr_version}.",
        },
        "outputs": receipts,
        "scope_limit": "Checks complete image dimensions and decoded sample finiteness; does not claim pixel equivalence of rendered TIFF/EXR output.",
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Receipt: {args.report}")
    if not args.keep_buffers:
        remove_spent([path for run, cases in runs for path in _spent(run, cases)])


if __name__ == "__main__":
    main()
