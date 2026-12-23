#!/usr/bin/env python3
"""Generate the C data header, src/nikon_scene_data.h, from src/data/nikon_scene.json."""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "src" / "data" / "nikon_scene.json"
OUTPUT = ROOT / "src" / "nikon_scene_data.h"
# The colour groups, in the order of enum nikon_scene_group in nikon_scene.h,
# and the rule by which each blends its hue coefficients.
GROUPS = ("Z7", "Z6", "Z50", "Z5", "Z8", "Z6III", "Zf", "Z50II")
KERNEL_RULES = ("version8",) * 4 + ("version9",) * 4


def _shape(value: object, dims: tuple[int, ...], name: str) -> None:
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a nested list")
    if not dims:
        raise ValueError(f"{name} has invalid dimensions")
    if len(value) != dims[0]:
        raise ValueError(f"{name} expected shape {dims}")
    if len(dims) == 1:
        if any(isinstance(item, (list, dict)) for item in value):
            raise ValueError(f"{name} expected shape {dims}")
    else:
        for item in value:
            _shape(item, dims[1:], name)


def _ints(value: object, dims: tuple[int, ...], name: str,
          low: int, high: int) -> None:
    _shape(value, dims, name)
    def visit(node: object) -> None:
        if isinstance(node, list):
            for child in node:
                visit(child)
        elif type(node) is not int or not low <= node <= high:
            raise ValueError(f"{name} contains a value outside [{low}, {high}]")
    visit(value)


def _numbers(value: object, dims: tuple[int, ...], name: str) -> None:
    _shape(value, dims, name)
    def visit(node: object) -> None:
        if isinstance(node, list):
            for child in node:
                visit(child)
        elif type(node) not in (int, float) or not math.isfinite(node):
            raise ValueError(f"{name} contains a non-finite or nonnumeric value")
    visit(value)


def _array(name: str, ctype: str, value: list, dims: tuple[int, ...],
           formatter) -> str:
    _shape(value, dims, name)
    suffix = "".join(f"[{n}]" for n in dims)

    def emit(node: object, depth: int) -> str:
        if not isinstance(node, list):
            return formatter(node)
        if depth == len(dims) - 1:
            return "{" + ", ".join(formatter(item) for item in node) + "}"
        return "{\n" + ",\n".join(
            "  " * (depth + 1) + emit(item, depth + 1) for item in node
        ) + "\n" + "  " * depth + "}"

    return f"static const {ctype} {name}{suffix} = {emit(value, 0)};\n"


def render(data: dict) -> str:
    if data.get("schema") != "nikon-scene-input/4":
        raise ValueError("unsupported Nikon input-data schema")
    selector = data.get("selector", {})
    scene = data.get("scene", {})
    groups = data.get("groups")
    if not isinstance(groups, list) or [group.get("name") for group in groups] != list(GROUPS):
        raise ValueError(f"groups must be {', '.join(GROUPS)}, in that order")
    if [group.get("kernel_rule") for group in groups] != list(KERNEL_RULES):
        raise ValueError(f"kernel rules must be {', '.join(KERNEL_RULES)}, in group order")

    for group in groups:
        name = group["name"]
        _numbers(group.get("l_matrix"), (3, 3), f"{name} l_matrix")
        _ints(group.get("b_six_coefficients"), (32, 6), f"{name} b_six_coefficients", -32768, 32767)
        _ints(group.get("u_six_coefficients"), (32, 6), f"{name} u_six_coefficients", -32768, 32767)
        _ints(group.get("calibration_matrix"), (3, 3), f"{name} calibration_matrix", -32768, 32767)
        _ints(group.get("reference_q11_rb"), (2,), f"{name} reference_q11_rb", 1, 65535)
        _ints(group.get("gate_table"), (81, 2), f"{name} gate_table", -32768, 32767)
        if any(not 0 <= row[1] <= 10 for row in group["gate_table"]):
            raise ValueError(f"{name} gate_table blend levels must lie in [0, 10]")
        if group["kernel_rule"] == "version9" and any(row[1] > 6 for row in group["gate_table"]):
            raise ValueError(f"{name} gate_table blend levels must lie in [0, 6] for the version-9 rule")
    _ints(selector.get("blend_map"), (32, 44), "blend_map", 0, 6)
    _ints(scene.get("hue_pairs"), (32, 2), "hue_pairs", 0, 31)
    _ints(scene.get("blend_weights_q8"), (11,), "blend_weights_q8", 0, 256)
    _numbers(scene.get("terminal_matrix"), (3, 3), "terminal_matrix")
    _numbers(scene.get("output_matrix_r_adobe"), (3, 3), "output_matrix_r_adobe")
    _ints(scene.get("cms_p1_q10"), (3, 3), "cms_p1_q10", 0, 1024)
    if scene["cms_p1_q10"] != [[732, 292, 0], [0, 1024, 0], [0, 42, 982]]:
        raise ValueError("cms_p1_q10 must be linear sRGB to Adobe RGB, rounded to Q10")
    if any(abs(sum(row) - 1.0) > 1e-12 for row in scene["output_matrix_r_adobe"]):
        raise ValueError("output_matrix_r_adobe must keep neutrals neutral")
    _numbers(scene.get("input_power"), (2,), "input_power")
    _numbers(scene.get("output_power"), (2,), "output_power")
    if type(scene.get("neutral_encoded")) not in (int, float):
        raise ValueError("neutral_encoded must be numeric")
    if scene["neutral_encoded"] <= 0:
        raise ValueError("neutral_encoded must be positive")
    if float(scene["neutral_encoded"]) != 39.0 * float(scene["terminal_matrix"][0][0]):
        raise ValueError("neutral_encoded must be 39 times the terminal matrix's first element")
    if selector.get("reference_scale") != 2048:
        raise ValueError("unexpected selector reference scale")
    if scene["blend_weights_q8"] != [(10 - level) * 256 // 10 for level in range(11)]:
        raise ValueError("blend weights must be trunc((10 - level) * 256 / 10) for levels 0 to 10")
    if scene["input_power"] != [256, 563] or scene["output_power"] != [563, 256]:
        raise ValueError("unexpected signed-power exponents")

    def int16(value: object) -> str:
        return str(value)

    def uint8(value: object) -> str:
        return str(value)

    def real(value: object) -> str:
        text = format(float(value), ".17g")
        return text if "." in text or "e" in text.lower() else text + ".0"

    def per_group(key: str) -> list:
        return [group[key] for group in groups]

    n = len(GROUPS)
    parts = [
        "/* Generated by tools/generate_data.py from src/data/nikon_scene.json; do not edit. */\n",
        "#ifndef NIKON_SCENE_DATA_H\n#define NIKON_SCENE_DATA_H\n\n",
        "#include <stdint.h>\n\n",
        f"/* Per colour group, in enum nikon_scene_group order: {', '.join(GROUPS)}. */\n",
        _array("nikon_scene_b_six", "int16_t", per_group("b_six_coefficients"), (n, 32, 6), int16),
        _array("nikon_scene_u_six", "int16_t", per_group("u_six_coefficients"), (n, 32, 6), int16),
        _array("nikon_scene_l", "double", per_group("l_matrix"), (n, 3, 3), real),
        _array("nikon_scene_selector_cal", "int16_t", per_group("calibration_matrix"), (n, 3, 3), int16),
        _array("nikon_scene_selector_gate", "int16_t", per_group("gate_table"), (n, 81, 2), int16),
        _array("nikon_scene_selector_reference_q11", "uint16_t", per_group("reference_q11_rb"), (n, 2), uint8),
        "/* Nonzero for a group whose hue kernels follow the version-9 rule. */\n",
        _array("nikon_scene_version9", "uint8_t", [int(rule == "version9") for rule in KERNEL_RULES], (n,), uint8),
        "\n/* Shared by every group. */\n",
        _array("nikon_scene_terminal", "double", scene["terminal_matrix"], (3, 3), real),
        _array("nikon_scene_output_r_adobe", "double", scene["output_matrix_r_adobe"], (3, 3), real),
        _array("nikon_scene_cms_p1_q10", "int16_t", scene["cms_p1_q10"], (3, 3), int16),
        _array("nikon_scene_hue_pairs", "uint8_t", scene["hue_pairs"], (32, 2), uint8),
        _array("nikon_scene_selector_map", "uint8_t", selector["blend_map"], (32, 44), uint8),
        _array("nikon_scene_blend_weights_q8", "uint16_t", scene["blend_weights_q8"], (11,), uint8),
        f"static const double nikon_scene_neutral_encoded = {real(scene['neutral_encoded'])};\n",
        f"static const double nikon_scene_gamma = {real(scene['output_power'][0])} / {real(scene['output_power'][1])};\n",
        f"static const double nikon_scene_inverse_gamma = {real(scene['input_power'][0])} / {real(scene['input_power'][1])};\n\n",
        "#endif\n",
    ]
    return "".join(parts)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true",
                        help="verify the generated header without writing it")
    args = parser.parse_args()
    data = json.loads(INPUT.read_text(encoding="utf-8"))
    expected = render(data)
    if args.check:
        actual = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
        if actual != expected:
            sys.stderr.write(f"{OUTPUT} is not generated from {INPUT}\n")
            return 1
        print(f"checked {OUTPUT.relative_to(ROOT)}")
        return 0
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(expected, encoding="utf-8", newline="\n")
    print(f"wrote {OUTPUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
