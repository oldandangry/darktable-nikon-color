#!/usr/bin/env python3
"""Recompute the scene fixtures from the independent Python reference.

The goldens that ``test_core.py`` and ``check_windows_core.py`` hold the C
helpers to come from ``reference/scene.py``, which shares no code with them.
This check rebuilds every one of them, selectors and kernels exactly and scene
values within 2e-12, and also checks:

- the selector against ``selector_boundaries.json`` and against every state
  in ``nikon_states.json``, which records the blend level Nikon's own software
  chose;
- that P1 is linear sRGB to Adobe RGB, from the published primaries, and that
  the output matrix is Adobe RGB to Rec.2020;
- that the GUI checks' comparison rejects stale pixels.

It needs Python and NumPy only. ``--write`` writes the goldens instead.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

import numpy as np

from reference.scene import MANUAL_AUXILIARY, CaptureReference, SceneReference, ZeroDenominator, load_data


FIXTURES = Path(__file__).resolve().parent / "fixtures"
INPUTS = FIXTURES / "scene_inputs.json"
STATES = FIXTURES / "nikon_states.json"
BOUNDARIES = FIXTURES / "selector_boundaries.json"
VERSION8_GOLDEN = FIXTURES / "scene_golden_version8.json"
VERSION9_GOLDEN = FIXTURES / "scene_golden_version9.json"
VERSION8_GROUPS = ("Z7", "Z6", "Z50", "Z5")
# The recorded files whose body and two as-shot states the version-9 goldens use.
VERSION9_SAMPLES = {"Z8": "Z 8, camera 1", "Z6III": "Z6III, camera 1", "Zf": "Zf, camera 1", "Z50II": "Z50II, camera 1"}
# Key search: red Q9 fixed, blue Q9 rising, the first key of each level.
SEARCH_RED, SEARCH_BLUE = 200, range(200, 1400)
# Gate words at each body's level-0 key with code 17: -611 reads level 6 from
# every version-8 table but the Z5 group's, which gives 10; the Z5 group's
# rows for 360, 160 and 0 hold 7, 8 and 9.
GATE_CODE = 17
GATES = {"Z7": (-611,), "Z6": (-611,), "Z50": (-611,), "Z5": (360, 160, 0, -611)}
# Version-9 gate probes: around each gate-table threshold where the level
# changes, and the first and last thresholds, the gate words whose
# trunc(gate / 4) lies on either side; then the int16 extremes.
GATE_OFFSETS = (-4, -3, -1, 0, 1, 3, 4)
GATE_EXTREMES = (-32768, -32767, 32767)
# Every WhiteBalance code, probed at a gate whose row holds level 6.
CODES = tuple(range(24)) + (39, 55, 71, 87, 103)
CODE_GATE = -1300


def product(inputs: np.ndarray, matrix: np.ndarray) -> np.ndarray:
    """matrix @ v per row as (m0 v0 + m1 v1) + m2 v2, binary64, no fused multiply-add.

    One input cancels exactly in this order; a library product can leave
    residues near 1e-18 there, which the 256/563 power lifts to 1e-8."""
    return np.stack([(matrix[i, 0] * inputs[:, 0] + matrix[i, 1] * inputs[:, 1]) + matrix[i, 2] * inputs[:, 2]
                     for i in range(3)], axis=1)


def input_matrix(reference: SceneReference, body_q14) -> np.ndarray:
    """P1 times the body matrix, formed once, as the C code forms it."""
    p1 = reference.policy
    body = np.asarray(body_q14, dtype=np.float64).reshape(3, 3) / 16384.0
    return np.array([[(p1[i, 0] * body[0, j] + p1[i, 1] * body[1, j]) + p1[i, 2] * body[2, j] for j in range(3)]
                     for i in range(3)])


def rec2020(reference: SceneReference, inputs: np.ndarray, matrix: np.ndarray, level: int) -> list:
    return (reference.scene(product(inputs, matrix), level) @ reference.output.T).tolist()


def search_keys(reference: SceneReference, body) -> list[list[int]]:
    """The first key of each blend level 0 to 6 with the manual code."""
    found = {}
    for blue in SEARCH_BLUE:
        try:
            found.setdefault(reference.select(body, [SEARCH_RED, blue]), [SEARCH_RED, blue])
        except ZeroDenominator:
            continue
        if len(found) == 7:
            return [found[level] for level in range(7)]
    raise AssertionError(f"the key search reached levels {sorted(found)} only")


def version8_golden(inputs: dict, references: dict) -> dict:
    """Per group and body: the first key of each level, then the gate cases at
    the level-0 key. The base probes in every case, every input in the manual
    level-6 case and the level-10 case."""
    base = len(inputs["base_probes"])
    groups = {}
    for name in VERSION8_GROUPS:
        reference, bodies = references[name], []
        for record in inputs["bodies"]:
            body, pixels = record["body_q14"], np.asarray(record["camera_inputs"], dtype=np.float64)
            matrix = input_matrix(reference, body)
            keys = search_keys(reference, body)
            cases = []
            for key, code, gate in [(key, MANUAL_AUXILIARY, 0) for key in keys] \
                    + [(keys[0], GATE_CODE, gate) for gate in GATES[name]]:
                level = reference.select(body, key, code, gate)
                full = (code == MANUAL_AUXILIARY and level == 6) or level == 10
                cases.append({"q9_rb": key, "auxiliary": code, "gate": gate, "blend": level,
                              "inputs": "all" if full else "base",
                              "rec2020": rec2020(reference, pixels if full else pixels[:base], matrix, level)})
            bodies.append({"name": record["name"], "cases": cases})
        groups[name] = {"bodies": bodies}
    return groups


def seam_directions(reference: SceneReference) -> np.ndarray:
    """Inputs on every hue seam and axis tie of a group's L.

    Each has the neutral coordinate 0.6 and |cb| + |cr| = 0.25 with
    8 |cr| / (|cb| + |cr|) at 0, 1, ..., 8 in each quadrant of (cb, cr)."""
    rows = []
    for sb, sr in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
        for k in range(9):
            z = np.array([0.6, sb * 0.25 * (8 - k) / 8, sr * 0.25 * k / 8])
            encoded = np.linalg.solve(reference.L, z) / 39.0
            rgb = np.sign(encoded) * np.abs(encoded) ** reference.gamma
            rows.append(tuple(rgb / np.max(np.abs(rgb))))
    return np.array(list(dict.fromkeys(rows)), dtype=np.float64)


def zero_denominator_body(reference: SceneReference, key) -> list[int]:
    """A nonsingular synthetic body whose projection has no first component at key."""
    rng = np.random.default_rng(20261205)
    ratios = [round(code * 2048 / (4 * q)) for code, q in zip(reference.reference_q11, key)]
    vector = np.array([ratios[0], 2048, ratios[1]], dtype=np.float64)
    calibration = np.asarray(reference.calibration, dtype=np.float64)
    for _ in range(64):
        bodies = rng.integers(-16384, 16384, size=(200000, 3, 3))
        first = np.einsum("j,njk,k->n", calibration[0], bodies, vector) / 16384 / 16384
        for index in np.flatnonzero(np.abs(first) < 0.75):
            body = bodies[index].ravel().tolist()
            if round(np.linalg.det(bodies[index].astype(np.float64))) == 0:
                continue
            try:
                reference.select(body, key)
            except ZeroDenominator:
                return body
    raise AssertionError("no zero-denominator body found")


def version9_group(inputs: dict, reference: SceneReference, samples: list[dict], zero_body=None) -> dict:
    """One version-9 group's boundaries, zero-denominator cases, kernels, seam
    directions and scene bodies: the two synthetic bodies, and the sample body
    at its two recorded states."""
    if len(samples) != 2 or samples[0]["body_q14"] != samples[1]["body_q14"]:
        raise AssertionError(f"{reference.group}: the samples are not two states of one camera")
    body = samples[0]["body_q14"]
    day, low = (sample["q9_rb"] for sample in samples)
    table = reference.gate_table
    thresholds = [table[0][0], table[-1][0]] + [table[i][0] for i in range(1, 81) if table[i][1] != table[i - 1][1]]
    gates = sorted({min(32767, max(-32768, 4 * t + d)) for t in thresholds for d in GATE_OFFSETS} | set(GATE_EXTREMES))
    boundaries = [{"label": f"{name} key, code {code}, gate {gate}: trunc(gate/4) = {int(gate / 4)}",
                   "body_q14": body, "q9_rb": key, "auxiliary": code, "gate": gate,
                   "blend": reference.select(body, key, code, gate)}
                  for name, key, code in (("day", day, 17), ("low", low, 20)) for gate in gates]
    boundaries += [{"label": f"day key, code {code}, gate {CODE_GATE}", "body_q14": body, "q9_rb": day,
                    "auxiliary": code, "gate": CODE_GATE, "blend": reference.select(body, day, code, CODE_GATE)}
                   for code in CODES]

    zero_body = zero_denominator_body(reference, day) if zero_body is None else zero_body
    zero = []
    for code in (MANUAL_AUXILIARY, 17, 21):
        try:
            level = reference.select(zero_body, day, code, 0)
        except ZeroDenominator:
            level = None
        if (level is None) == (code == 21):
            raise AssertionError("code 21 alone selects before the projection")
        zero.append({"body_q14": zero_body, "q9_rb": day, "auxiliary": code, "gate": 0,
                     "zero_denominator": level is None, "blend": level})

    kernels = {}
    for level in range(7):
        weight, rows = reference.version9_kernel(level)
        kernels[str(level)] = {"weight_q11": weight, "K_six": rows}

    seams, base = seam_directions(reference), len(inputs["base_probes"])
    synthetic = [(b["name"], b["body_q14"], np.asarray(b["camera_inputs"], dtype=np.float64)) for b in inputs["bodies"]]
    bodies = []
    for name, words, pixels in [*synthetic, ("sample_body", body, synthetic[0][2])]:
        matrix = input_matrix(reference, words)
        seam_inputs = np.linalg.solve(matrix, seams.T).T
        if name == "sample_body":
            selections = [(s["q9_rb"], s["auxiliary"], s["gate"]) for s in samples]
        else:
            keys = search_keys(reference, words)
            selections = [(key, MANUAL_AUXILIARY, 0) for key in keys] + [(keys[0], GATE_CODE, -611)]
        cases = []
        for key, code, gate in selections:
            level = reference.select(words, key, code, gate)
            full = code == MANUAL_AUXILIARY and level == 6
            values = np.concatenate([pixels if full else pixels[:base], seam_inputs])
            case = {"q9_rb": key, "auxiliary": code, "gate": gate, "blend": level,
                    "weight_q11": kernels[str(level)]["weight_q11"], "inputs": "all" if full else "base",
                    "rec2020": rec2020(reference, values, matrix, level)}
            if full or name == "sample_body":
                # The float RGBA path receives the same inputs rounded to binary32.
                rounded = values.astype(np.float32).astype(np.float64)
                case["rec2020_float32_input"] = rec2020(reference, rounded, matrix, level)
            cases.append(case)
        bodies.append({"name": name, "body_q14": words, "seam_inputs": seam_inputs.tolist(), "cases": cases})
    return {"boundaries": boundaries, "zero_denominator": zero, "kernels": kernels,
            "seam_directions": seams.tolist(), "bodies": bodies}


def version9_golden(inputs: dict, references: dict, states: list[dict], stored: dict | None) -> dict:
    groups = {}
    for name, label in VERSION9_SAMPLES.items():
        samples = [s for s in states if s["origin"] == "as shot" and s["file"].startswith(label + ",")]
        zero_body = None if stored is None else stored["groups"][name]["zero_denominator"][0]["body_q14"]
        groups[name] = version9_group(inputs, references[name], samples, zero_body)
    return groups


def compact_json(document: dict) -> str:
    """Indented JSON with each list of numbers on one line."""
    text = json.dumps(document, indent=1)
    return re.sub(r"\[\s+([-\d.e+,\s]+?)\s+\]",
                  lambda m: "[" + ", ".join(m[1].split()).replace(",,", ",") + "]", text) + "\n"


def compare(actual, expected, label: str) -> int:
    """Everything exactly, except floating-point numbers: within 2e-12 of max(1, |expected|).

    Returns how many floating-point numbers were compared."""
    if isinstance(expected, dict):
        if not isinstance(actual, dict) or list(actual) != list(expected):
            raise AssertionError(f"{label}: fields differ")
        return sum(compare(actual[key], expected[key], f"{label}/{key}") for key in expected)
    if isinstance(expected, list):
        if not isinstance(actual, list) or len(actual) != len(expected):
            raise AssertionError(f"{label}: lengths differ")
        return sum(compare(a, e, f"{label}/{i}") for i, (a, e) in enumerate(zip(actual, expected)))
    if isinstance(expected, float):
        if not abs(actual - expected) <= 2e-12 * max(1.0, abs(expected)):
            raise AssertionError(f"{label}: {actual!r}, fixture {expected!r}")
        return 1
    if type(actual) is not type(expected) or actual != expected:
        raise AssertionError(f"{label}: {actual!r}, fixture {expected!r}")
    return 0


def check_states(references: dict, states: list[dict]) -> int:
    """The reference selects the blend level Nikon's software chose for every recorded state."""
    for state in states:
        reference = references[state["group"]]
        level = reference.select(state["body_q14"], state["q9_rb"], state["auxiliary"], state["gate"])
        manual = reference.select(state["body_q14"], state["q9_rb"])
        if (level, manual) != (state["blend"], state["manual_blend"]):
            raise AssertionError(f"{state['file']}: levels {level}, {manual}, recorded "
                                 f"{state['blend']}, {state['manual_blend']}")
        if "weight_q11" in state and reference.version9_kernel(level)[0] != state["weight_q11"]:
            raise AssertionError(f"{state['file']}: the kernel weight differs")
    return len(states)


def check_boundaries(references: dict) -> int:
    document = json.loads(BOUNDARIES.read_text(encoding="utf-8"))
    if document.get("schema") != "nikon-selector-boundaries/1":
        raise AssertionError("unexpected selector boundaries schema")
    for case in document["boundaries"]:
        level = references[case["group"]].select(case["body_q14"], case["q9_rb"], case["auxiliary"], case["gate"])
        if level != case["blend"]:
            raise AssertionError(f"{case['label']}: level {level}, expected {case['blend']}")
    return len(document["boundaries"])


def check_colour_spaces(data: dict) -> None:
    """P1 and the output matrix against the published primaries of the three spaces, all D65."""
    def to_xyz(primaries) -> np.ndarray:
        x, y = np.asarray(primaries, dtype=np.float64).T
        columns = np.stack([x / y, np.ones(3), (1 - x - y) / y])
        white = np.array([0.3127 / 0.3290, 1.0, (1 - 0.3127 - 0.3290) / 0.3290])
        return columns * np.linalg.solve(columns, white)

    srgb = to_xyz([(0.64, 0.33), (0.30, 0.60), (0.15, 0.06)])
    adobe = to_xyz([(0.64, 0.33), (0.21, 0.71), (0.15, 0.06)])
    rec = to_xyz([(0.708, 0.292), (0.170, 0.797), (0.131, 0.046)])
    if np.rint(np.linalg.solve(adobe, srgb) * 1024).astype(int).tolist() != data["scene"]["cms_p1_q10"]:
        raise AssertionError("P1 is not linear sRGB to Adobe RGB in Q10")
    if np.max(np.abs(np.linalg.solve(rec, adobe) - data["scene"]["output_matrix_r_adobe"])) > 5e-5:
        raise AssertionError("the output matrix is not Adobe RGB to Rec.2020 within 5e-5")


def check_live_comparison(body: list[int]) -> None:
    """The GUI checks' comparison accepts right pixels and rejects stale ones.

    With an as-shot key of 512/512, disabled white balance has the same gains
    as as shot but must select another level."""
    from version9_files import LIVE_CONTEXTS, LIVE_SAMPLES, check_live

    unity = np.ones(3, dtype=np.float32)
    gains = {"as_shot": unity, "changed": np.array([1.1, 1, 1], dtype=np.float32), "disabled": unity}
    recorded = {"rgb": unity, "auxiliary": 20, "gate": -657}
    references = {label: CaptureReference(body, wb, recorded, group="Z8", wb_enabled=label != "disabled")
                  for label, wb in gains.items()}
    if [references[label].blend for label in gains] != [6, 0, 0]:
        raise AssertionError("the live comparison's fixture must distinguish code 20 from code 3")

    pixel = np.array([0.3, 0.2, 0.1, 0.625], dtype=np.float32)
    steps = []
    for call, (label, context) in enumerate(LIVE_CONTEXTS.items(), 1):
        output = pixel.copy()
        output[:3] = references[context].apply(pixel[None, :3].astype(np.float64))[0]
        live = {"call": call, "wb_enabled": context != "disabled", "wb_rgb": gains[context].tolist(),
                "alpha_equal": True, "samples": [{"input": pixel.tolist(), "output": output.tolist()}
                                                 for _ in range(LIVE_SAMPLES)]}
        steps.append({"label": label, "passed": True, "status": [2, 2], "live": [live, live.copy()]})
    details = {"steps": steps, "ports": ["full", "preview"], "status_codes": {"VALID": 2}}
    check_live(details, references, gains)
    # The new call counters and the right descriptor, with the earlier call's pixels.
    disabled = next(step for step in steps if step["label"] == "disabled")
    disabled["live"][1]["samples"] = steps[0]["live"][1]["samples"]
    try:
        check_live(details, references, gains)
    except ValueError as exc:
        if "disabled/preview: live RGB differs" not in str(exc):
            raise
    else:
        raise AssertionError("the live comparison accepted stale as-shot pixels with white balance disabled")


ABOUT = {
    "version8": "Scene goldens of the version-8 colour groups from the Python reference, on the bodies and inputs of "
                "scene_inputs.json (fixtures/README.md).",
    "version9": "Selector, kernel and scene goldens of the version-9 colour groups from the Python reference, on "
                "scene_inputs.json's bodies and one recorded camera body per group (fixtures/README.md).",
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--write", action="store_true",
                        help="write both scene goldens from the reference instead of checking them")
    args = parser.parse_args()
    data = load_data()
    references = {group["name"]: SceneReference(group["name"], data) for group in data["groups"]}
    inputs = json.loads(INPUTS.read_text(encoding="utf-8"))
    recorded = json.loads(STATES.read_text(encoding="utf-8"))
    if inputs.get("schema") != "nikon-scene-inputs/1" or recorded.get("schema") != "nikon-states/1":
        raise AssertionError("unexpected fixture schema")
    states = recorded["states"]

    stored9 = None if args.write else json.loads(VERSION9_GOLDEN.read_text(encoding="utf-8"))
    version8 = {"schema": "nikon-scene-golden-version8/1", "about": ABOUT["version8"],
                "groups": version8_golden(inputs, references)}
    version9 = {"schema": "nikon-scene-golden-version9/1", "about": ABOUT["version9"],
                "groups": version9_golden(inputs, references, states, stored9)}
    if args.write:
        for path, document in ((VERSION8_GOLDEN, version8), (VERSION9_GOLDEN, version9)):
            path.write_text(compact_json(document), encoding="utf-8", newline="\n")
            print(f"wrote {path.name}")
        return 0
    checked = compare(version8, json.loads(VERSION8_GOLDEN.read_text(encoding="utf-8")), "version 8")
    checked += compare(version9, stored9, "version 9")
    selected = check_states(references, states)
    boundaries = check_boundaries(references)
    check_colour_spaces(data)
    check_live_comparison(next(s["body_q14"] for s in states if s["group"] == "Z8" and s["q9_rb"] == [855, 763]))
    print(f"PASS: the reference reproduces the goldens of {len(version8['groups'])} version-8 and "
          f"{len(version9['groups'])} version-9 groups, {checked} values within 2e-12 and every selector and kernel "
          f"exactly; it selects Nikon's blend level in {selected} recorded states and {boundaries} boundary cases; "
          "P1 and the output matrix match the published primaries; the live comparison rejects stale pixels")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, KeyError, ValueError, AssertionError) as exc:
        print(f"FAIL: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc
