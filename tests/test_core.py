#!/usr/bin/env python3
"""Check the C colour helper, src/nikon_scene.c, against the fixtures.

The scene, selector and kernel goldens come from the independent Python
reference (reference/scene.py, recomputed by test_reference.py); the blend
levels in nikon_states.json are the ones Nikon's own software chose. Selectors
and integer kernels must match exactly, scene values within 2e-12 in binary64
and within a binary32 bound through the float RGBA path. The rest checks the
helper's own rules: the selector's inputs, refusals that leave their output
unchanged, alpha, in-place use and scaling."""

from __future__ import annotations

import ctypes as ct
import json
import math
from pathlib import Path
import struct
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures"
DATA = ROOT / "src/data/nikon_scene.json"
SOURCE = ROOT / "src/nikon_scene.c"
INCLUDE = ROOT / "src"
MANUAL_AUXILIARY = 3
# enum nikon_scene_group
GROUPS = {"Z7": 0, "Z6": 1, "Z50": 2, "Z5": 3, "Z8": 4, "Z6III": 5, "Zf": 6, "Z50II": 7}
Z7, Z8 = GROUPS["Z7"], GROUPS["Z8"]
VERSION8, VERSION9 = tuple(GROUPS)[:4], tuple(GROUPS)[4:]
# enum nikon_scene_status
OK, INVALID, DENOMINATOR, UNSUPPORTED = 0, 1, 3, 4


class SceneState(ct.Structure):
    _fields_ = [
        ("q9", ct.c_int * 2),
        ("blend", ct.c_int),
        ("auxiliary", ct.c_int),
        ("gate", ct.c_int),
        ("input", ct.c_double * 9),
        ("opponent", ct.c_double * 9),
        ("output", ct.c_double * 9),
        ("sectors", ct.c_double * (32 * 3 * 2)),
    ]


class Selection(ct.Structure):
    _fields_ = [("key", ct.c_int * 2), ("auxiliary", ct.c_int), ("gate", ct.c_int)]


def _array(ctype, values):
    return (ctype * len(values))(*values)


def _assert_close(actual: float, expected: float, *, float32: bool = False,
                  relative: float = 2e-12) -> None:
    tolerance = (2e-6 + 2e-6 * abs(expected)) if float32 else (relative * max(1.0, abs(expected)))
    if not math.isfinite(actual) or abs(actual - expected) > tolerance:
        raise AssertionError(f"{actual!r} != {expected!r} within {tolerance:g}")


def _compile(temp: Path):
    library = temp / "libnikon_scene.so"
    subprocess.run(
        [
            "cc", "-std=c11", "-O2", "-fno-fast-math", "-ffp-contract=off",
            "-Wall", "-Wextra", "-Werror", "-shared", "-fPIC",
            f"-I{INCLUDE}", str(SOURCE), "-lm", "-o", str(library),
        ],
        check=True,
    )
    core = ct.CDLL(str(library))
    core.nikon_scene_q9.argtypes = [ct.POINTER(ct.c_double), ct.POINTER(ct.c_int)]
    core.nikon_scene_q9.restype = ct.c_int
    core.nikon_scene_prepare.argtypes = [
        ct.c_int, ct.POINTER(ct.c_int16), ct.POINTER(ct.c_int), ct.c_int, ct.c_int, ct.POINTER(SceneState)
    ]
    core.nikon_scene_prepare.restype = ct.c_int
    core.nikon_scene_apply.argtypes = [
        ct.POINTER(SceneState), ct.POINTER(ct.c_double), ct.POINTER(ct.c_double)
    ]
    core.nikon_scene_apply.restype = ct.c_int
    core.nikon_scene_pixel.argtypes = [
        ct.POINTER(SceneState), ct.POINTER(ct.c_float), ct.POINTER(ct.c_float)
    ]
    core.nikon_scene_pixel.restype = ct.c_int
    core.nikon_scene_select.argtypes = [ct.c_int, ct.POINTER(ct.c_double), ct.c_int, ct.POINTER(ct.c_double),
                                       ct.c_int, ct.c_int, ct.POINTER(Selection)]
    core.nikon_scene_select.restype = ct.c_int
    core.nikon_scene_version9_kernel.argtypes = [ct.c_int, ct.c_int, ct.POINTER(ct.c_int), ct.POINTER(ct.c_int16)]
    core.nikon_scene_version9_kernel.restype = ct.c_int
    return core


def fixture(name: str, schema: str) -> dict:
    document = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    if document.get("schema") != schema:
        raise AssertionError(f"{name}: unexpected schema {document.get('schema')!r}")
    return document


# The version-8 goldens' cases (fixtures/README.md): for each body, the first
# key of each of the seven levels of the map with the manual code, then code
# 17 with gate words that select through the group's gate table, which for the
# Z5 group reaches level 10.
GATE_CODE = 17
VERSION8_GATE_CASES = {"Z7": [(-611, 6)], "Z6": [(-611, 6)], "Z50": [(-611, 6)],
                       "Z5": [(360, 7), (160, 8), (0, 9), (-611, 10)]}


def version8_cases(inputs: dict, golden: dict):
    """Every case of scene_golden_version8.json, after checking it has exactly the stated cases.

    Yields (group, the body's record in scene_inputs.json, case, input count).
    A case holds the base probes, or every input for the manual level-6 case
    and the level-10 case."""
    if tuple(golden["groups"]) != VERSION8:
        raise AssertionError(f"the version-8 goldens cover {list(golden['groups'])}")
    bodies = {body["name"]: body for body in inputs["bodies"]}
    base = len(inputs["base_probes"])
    for name, record in golden["groups"].items():
        if [body["name"] for body in record["bodies"]] != list(bodies):
            raise AssertionError(f"{name}: the goldens' bodies are not scene_inputs.json's")
        expected = [(MANUAL_AUXILIARY, 0, level) for level in range(7)] + \
            [(GATE_CODE, gate, level) for gate, level in VERSION8_GATE_CASES[name]]
        for body_record in record["bodies"]:
            source = bodies[body_record["name"]]
            cases = [(case["auxiliary"], case["gate"], case["blend"]) for case in body_record["cases"]]
            if cases != expected:
                raise AssertionError(f"{name} {body_record['name']}: cases {cases}, expected {expected}")
            for case in body_record["cases"]:
                full = (case["auxiliary"] == MANUAL_AUXILIARY and case["blend"] == 6) or case["blend"] == 10
                count = len(source["camera_inputs"]) if full else base
                if case["inputs"] != ("all" if full else "base") or len(case["rec2020"]) != count:
                    raise AssertionError(f"{name} {body_record['name']} level {case['blend']}: expected {count} vectors")
                yield name, source, case, count


def neutral_groups() -> set[str]:
    """The groups whose L maps a neutral to (1, 0, 0) exactly, so it stays
    neutral. The others' published integers sum to 511 or 513 of 512, or leave
    1 in the second row; there the goldens hold the reference's own result."""
    groups = {group["name"] for group in json.loads(DATA.read_text(encoding="utf-8"))["groups"]
              if [sum(row) for row in group["l_matrix"]] == [1.0, 0.0, 0.0]}
    if groups != {"Z7", "Z6", "Z8", "Zf"}:
        raise AssertionError(f"groups whose L keeps neutrals exactly changed: {sorted(groups)}")
    return groups


def _apply(core, state, values):
    source = _array(ct.c_double, values)
    result = _array(ct.c_double, [13.0, 17.0, 19.0])
    status = core.nikon_scene_apply(ct.byref(state), source, result)
    if status != 0:
        raise AssertionError(f"scene apply returned {status}")
    return list(result)


def _test_q9(core) -> None:
    gains = _array(ct.c_double, [927 / 512, 1.0, 642 / 512])
    key = _array(ct.c_int, [-1, -1])
    if core.nikon_scene_q9(gains, key) != 0 or list(key) != [927, 642]:
        raise AssertionError("source Q9 truncation changed")

    high_gain = math.nextafter(32768.0, 0.0) / 512.0
    for values, expected in (
        ([1 / 512, 1.0, 1 / 512], [1, 1]),
        ([high_gain, 1.0, 1 / 512], [32767, 1]),
        ([1 / 512, 1.0, high_gain], [1, 32767]),
    ):
        key[:] = [-7, -9]
        if core.nikon_scene_q9(_array(ct.c_double, values), key) != 0:
            raise AssertionError("valid Q9 boundary rejected")
        if list(key) != expected:
            raise AssertionError((list(key), expected))

    invalid = (
        [32768 / 512, 1.0, 1.0],
        [1 / 1024, 1.0, 1.0],
        [1.0, 0.0, 1.0],
        [1.0, -1.0, 1.0],
        [float("nan"), 1.0, 1.0],
        [1.0, float("inf"), 1.0],
    )
    for values in invalid:
        key[:] = [-7, -9]
        if core.nikon_scene_q9(_array(ct.c_double, values), key) == 0:
            raise AssertionError(f"invalid WB gains accepted: {values}")
        if list(key) != [-7, -9]:
            raise AssertionError("failed Q9 conversion partially committed")


def _test_transactions(core, body_q14, state) -> None:
    body = _array(ct.c_int16, body_q14)
    invalid_key = _array(ct.c_int, [0, 32768])
    untouched = SceneState()
    ct.memset(ct.byref(untouched), 0xA5, ct.sizeof(untouched))
    before = bytes(untouched)
    if core.nikon_scene_prepare(Z7, body, invalid_key, MANUAL_AUXILIARY, 0, ct.byref(untouched)) == 0:
        raise AssertionError("invalid selector accepted")
    if bytes(untouched) != before:
        raise AssertionError("failed prepare changed its output")
    for group in (-1, len(GROUPS), 99):
        if core.nikon_scene_prepare(group, body, _array(ct.c_int, list(state.q9)), MANUAL_AUXILIARY, 0,
                                    ct.byref(untouched)) == 0:
            raise AssertionError(f"unknown colour group {group} accepted")
    if bytes(untouched) != before:
        raise AssertionError("failed prepare changed its output")

    singular = _array(ct.c_int16, [16384] * 9)
    good_key = _array(ct.c_int, list(state.q9))
    if core.nikon_scene_prepare(Z7, singular, good_key, MANUAL_AUXILIARY, 0, ct.byref(untouched)) == 0:
        raise AssertionError("singular body accepted")
    if bytes(untouched) != before:
        raise AssertionError("singular-body rejection changed its output")

    bad_input = _array(ct.c_double, [float("nan"), 0.0, 0.0])
    output = _array(ct.c_double, [11.0, 22.0, 33.0])
    if core.nikon_scene_apply(ct.byref(state), bad_input, output) == 0:
        raise AssertionError("non-finite input accepted")
    if list(output) != [11.0, 22.0, 33.0]:
        raise AssertionError("failed apply partially committed")


def _test_pixel(core, state, rgb, expected) -> None:
    alpha_bits = 0x7FC12345
    alpha = struct.unpack("=f", struct.pack("=I", alpha_bits))[0]
    rgba = _array(ct.c_float, [*rgb, alpha])
    output = _array(ct.c_float, [9.0, 8.0, 7.0, 6.0])
    if core.nikon_scene_pixel(ct.byref(state), rgba, output) != 0:
        raise AssertionError("valid float RGBA input rejected")
    for actual, wanted in zip(output[:3], expected):
        _assert_close(float(actual), wanted, float32=True)
    if struct.unpack("=I", struct.pack("=f", output[3]))[0] != alpha_bits:
        raise AssertionError("RGBA alpha bits changed")

    invalid_rgba = _array(ct.c_float, [float("inf"), 1.0, 2.0, alpha])
    failed = _array(ct.c_float, [9.0, 8.0, 7.0, 6.0])
    if core.nikon_scene_pixel(ct.byref(state), invalid_rgba, failed) == 0:
        raise AssertionError("non-finite pixel accepted")
    if list(failed[:3]) != [0.0, 0.0, 0.0]:
        raise AssertionError("failed pixel did not receive a safe RGB placeholder")
    if struct.unpack("=I", struct.pack("=f", failed[3]))[0] != alpha_bits:
        raise AssertionError("failed pixel did not preserve alpha bits")

    inplace = _array(ct.c_float, [*rgb, alpha])
    if core.nikon_scene_pixel(ct.byref(state), inplace, inplace) != 0:
        raise AssertionError("in-place pixel operation failed")
    for actual, wanted in zip(inplace[:3], expected):
        _assert_close(float(actual), wanted, float32=True)
    if struct.unpack("=I", struct.pack("=f", inplace[3]))[0] != alpha_bits:
        raise AssertionError("in-place pixel operation changed alpha")


def _test_homogeneity(core, state) -> None:
    source = [0.9, -0.3, 0.12]
    base = _apply(core, state, source)
    for scale in (0.1, 0.5, 3.0, 10.0):
        actual = _apply(core, state, [scale * value for value in source])
        for result, expected in zip(actual, base):
            residual = abs(result - scale * expected)
            if residual > 1e-12 * max(abs(result), abs(scale * expected), 1e-300):
                raise AssertionError(f"positive-scale homogeneity failed at {scale}: {residual}")


def _prepare(core, group: int, body, q9, auxiliary, gate) -> tuple[int, SceneState]:
    """nikon_scene_prepare, checking that a refusal leaves the state unchanged."""
    state = SceneState()
    ct.memset(ct.byref(state), 0xA5, ct.sizeof(state))
    before = bytes(state)
    status = core.nikon_scene_prepare(group, _array(ct.c_int16, body), _array(ct.c_int, q9), auxiliary, gate,
                                      ct.byref(state))
    if status != OK and bytes(state) != before:
        raise AssertionError(f"a refused preparation of group {group} changed its output")
    if status == OK and (list(state.q9), state.auxiliary, state.gate) != (list(q9), auxiliary, gate):
        raise AssertionError("the prepared state does not record its selector inputs")
    return status, state


def _prepared(core, group: int, case: dict, label: str, body=None) -> SceneState:
    """The state of a fixture case, which must select the case's blend level."""
    status, state = _prepare(core, group, case["body_q14"] if body is None else body, case["q9_rb"],
                             case["auxiliary"], case["gate"])
    if status != OK or state.blend != case["blend"]:
        raise AssertionError(f"{label}: status {status}, level {state.blend}, expected {case['blend']}")
    return state


def _test_states(core, states: list[dict]) -> int:
    """The blend levels Nikon's software chose, and the level at the manual code."""
    count = 0
    for case in states:
        group, label = GROUPS[case["group"]], f"{case['file']} code {case['auxiliary']}"
        state = _prepared(core, group, case, label)
        if "weight_q11" in case:
            weight, kernel = ct.c_int(-1), (ct.c_int16 * 192)()
            if core.nikon_scene_version9_kernel(group, state.blend, ct.byref(weight), kernel) != OK \
                    or weight.value != case["weight_q11"]:
                raise AssertionError(f"{label}: the kernel weight differs from Nikon's")
        _prepared(core, group, {**case, "auxiliary": MANUAL_AUXILIARY, "blend": case["manual_blend"]},
                  f"{label}, manual")
        count += 2
    return count


def _test_boundaries(core) -> int:
    cases = fixture("selector_boundaries.json", "nikon-selector-boundaries/1")["boundaries"]
    for case in cases:
        _prepared(core, GROUPS[case["group"]], case, case["label"])
    return len(cases)


def _test_version8(core, inputs: dict, golden: dict, neutral: set[str]) -> tuple[int, int, dict]:
    """The version-8 groups. Returns the scene values and selector states
    checked and the Z7 group's manual states by body and level."""
    values = selectors = 0
    z7 = {}
    for name, source, case, count in version8_cases(inputs, golden):
        group, label = GROUPS[name], f"{name} {source['name']} {case['q9_rb']} code {case['auxiliary']}"
        state = _prepared(core, group, case, label, source["body_q14"])
        selectors += 1
        for vector, expected in zip(source["camera_inputs"][:count], case["rec2020"], strict=True):
            for got, wanted in zip(_apply(core, state, vector), expected):
                _assert_close(got, wanted)
            values += 3
        if source["name"] == "synthetic_identity" and name in neutral:
            for value in _apply(core, state, [1.0, 1.0, 1.0]):
                _assert_close(value, 1.0)
        if case["inputs"] == "all":
            _test_homogeneity(core, state)
        if case["auxiliary"] != MANUAL_AUXILIARY:
            continue
        if name == "Z7":
            z7[source["name"], case["blend"]] = state
        # Each case is the first key of its level at or above blue Q9 200, so
        # the key below it selects another level.
        if case["q9_rb"][1] > 200:
            status, below = _prepare(core, group, source["body_q14"], [case["q9_rb"][0], case["q9_rb"][1] - 1],
                                     MANUAL_AUXILIARY, 0)
            if status != OK or below.blend == case["blend"]:
                raise AssertionError(f"{label}: not the first key of level {case['blend']}")
            selectors += 1
    return values, selectors, z7


def _test_version9_kernel(core, kernels: dict, group: int) -> int:
    """A version-9 group's integer kernels and Q11 weights, exactly, and their refusals."""
    checks = 0
    for level, record in kernels.items():
        weight, kernel = ct.c_int(-1), (ct.c_int16 * 192)()
        status = core.nikon_scene_version9_kernel(group, int(level), ct.byref(weight), kernel)
        if status != OK or weight.value != record["weight_q11"] \
                or list(kernel) != [v for row in record["K_six"] for v in row]:
            raise AssertionError(f"the kernel of group {group} at level {level} differs from the reference")
        checks += 1
    weight, kernel = ct.c_int(-7), (ct.c_int16 * 192)(*([-9] * 192))
    for refused, level, expected in ([(group, e, UNSUPPORTED) for e in (-1, 7, 10, 32767)]
                                     + [(GROUPS[g], 0, UNSUPPORTED) for g in VERSION8]
                                     + [(g, 0, INVALID) for g in (-1, len(GROUPS), 99)]):
        if core.nikon_scene_version9_kernel(refused, level, ct.byref(weight), kernel) != expected:
            raise AssertionError(f"the kernel of group {refused} at level {level} did not return {expected}")
        if weight.value != -7 or list(kernel) != [-9] * 192:
            raise AssertionError("a refused kernel changed its outputs")
        checks += 1
    if core.nikon_scene_version9_kernel(group, 0, None, kernel) != INVALID \
            or core.nikon_scene_version9_kernel(group, 0, ct.byref(weight), None) != INVALID:
        raise AssertionError("the kernel accepted a null output")
    return checks + 2


def _f32(values) -> list[float]:
    """Gains as darktable's white balance stores them, in binary32."""
    return [struct.unpack("=f", struct.pack("=f", v))[0] for v in values]


# Applied gains other than as shot: manual, unity (disabled white balance),
# and gains that give no Q9 key.
OTHER_GAINS = ([927 / 512, 1.0, 642 / 512], [1.0, 1.0, 1.0], [0.0, 1.0, 512 / 512], [1.0, 0.0, 1.0],
               [-1.0, 1.0, 1.0], [64.0, 1.0, 1.0])
KEYLESS = OTHER_GAINS[2:]


def _select(core, group, applied, as_shot, auxiliary, gate, *, enabled=True):
    """nikon_scene_select's status and output, checking that a refusal leaves the output unchanged."""
    selection = Selection()
    ct.memset(ct.byref(selection), 0x5A, ct.sizeof(selection))
    before = bytes(selection)
    gains = None if applied is None else _array(ct.c_double, list(applied))
    status = core.nikon_scene_select(group, gains, enabled, _array(ct.c_double, list(as_shot)),
                                     auxiliary, gate, ct.byref(selection))
    if status != OK and bytes(selection) != before:
        raise AssertionError("a refused selection changed its output")
    return status, (list(selection.key), selection.auxiliary, selection.gate)


def _test_selection(core, states: list[dict]) -> int:
    """The selector's inputs (CONTRACT.md, White balance): the
    as-shot context only at the as-shot key; a version-8 group keys on the
    applied gains, a version-9 group on the as-shot gains under any white
    balance."""
    checks = requests = 0
    as_shot = {(case["file"], tuple(case["body_q14"])): case for case in states if case["origin"] == "as shot"}
    for case in states:
        if case["group"] in VERSION8:
            checks += _test_version8_selection(core, case)
            continue
        checks += _test_version9_selection(core, case)
        # The gains Nikon's software computed for a requested Kelvin value
        # select its own level at the manual code, from the file's as-shot state.
        for gains in case.get("request_gains", []):
            shot = as_shot[case["file"], tuple(case["body_q14"])]
            recorded = [shot["q9_rb"][0] / 512, 1.0, shot["q9_rb"][1] / 512]
            selection = _select(core, GROUPS[case["group"]], _f32(gains), recorded, shot["auxiliary"], shot["gate"])
            if selection != (OK, (case["q9_rb"], MANUAL_AUXILIARY, 0)) or case["auxiliary"] != MANUAL_AUXILIARY:
                raise AssertionError(f"{case['file']} at {gains}: selection {selection}")
            _prepared(core, GROUPS[case["group"]], {**case, "gate": 0}, f"{case['file']} at {gains}")
            requests += 1
    if requests != 3:
        raise AssertionError(f"{requests} of the three requested white balances were checked")

    # A recorded key of 512/512 can also come from slightly different enabled
    # gains. Disabling white balance must keep the version-8 context and clear
    # the version-9 one.
    unity = [1.0, 1.0, 1.0]
    same_key = [1.001, 1.0, 1.001]
    for group in (Z7, Z8):
        if _select(core, group, same_key, unity, 20, -657) != (OK, ([512, 512], 20, -657)):
            raise AssertionError("an enabled white balance with the same Q9 key lost the recorded context")
        status, disabled = _select(core, group, None, unity, 20, -657, enabled=False)
        expected = ([512, 512], MANUAL_AUXILIARY, 0) if group == Z8 else ([512, 512], 20, -657)
        if status != OK or disabled != expected:
            raise AssertionError(f"group {group}: disabled unity collision selected {disabled}")
        for channel in range(3):
            for value in (float("nan"), float("inf"), -float("inf")):
                gains = unity.copy()
                gains[channel] = value
                if _select(core, group, gains, unity, 20, -657)[0] != INVALID:
                    raise AssertionError(f"group {group}: a non-finite enabled gain was accepted: {gains}")
                if _select(core, group, gains, unity, 20, -657, enabled=False) != (OK, expected):
                    raise AssertionError(f"group {group}: a disabled gain affected the selector: {gains}")
                checks += 2
        checks += 2
    body = next(case["body_q14"] for case in states if case["group"] == "Z8")
    status, recorded_state = _prepare(core, Z8, body, [512, 512], 20, -657)
    manual_status, manual_state = _prepare(core, Z8, body, *disabled)
    if status != OK or manual_status != OK or recorded_state.blend == manual_state.blend:
        raise AssertionError("the unity fixture must distinguish the recorded and manual outputs")

    # A version-9 group needs an as-shot key, whatever the applied gains.
    for recorded in (*KEYLESS, [float("nan"), 1.0, 1.0], [1.0, 1.0, float("inf")]):
        if _select(core, Z8, OTHER_GAINS[0], recorded, 23, 1253)[0] == OK:
            raise AssertionError(f"a version-9 selection without an as-shot key: {recorded}")
        checks += 1
    for group in (-1, len(GROUPS), 99):
        if _select(core, group, OTHER_GAINS[0], OTHER_GAINS[0], 3, 0)[0] != INVALID:
            raise AssertionError(f"selection accepted group {group}")
        checks += 1
    gains = _array(ct.c_double, OTHER_GAINS[0])
    selection = Selection()
    if core.nikon_scene_select(Z8, None, True, gains, 3, 0, ct.byref(selection)) != INVALID \
            or core.nikon_scene_select(Z8, gains, True, None, 3, 0, ct.byref(selection)) != INVALID \
            or core.nikon_scene_select(Z8, gains, True, gains, 3, 0, None) != INVALID:
        raise AssertionError("selection accepted a null pointer")
    return checks + requests + 3


def _test_version8_selection(core, case: dict) -> int:
    group, key = GROUPS[case["group"]], case["q9_rb"]
    recorded = [key[0] / 512, 1.0, key[1] / 512]
    manual = (OK, ([927, 642], MANUAL_AUXILIARY, 0))
    checks = 0
    for applied, expected in ((recorded, (OK, (key, case["auxiliary"], case["gate"]))), (OTHER_GAINS[0], manual),
                              (OTHER_GAINS[1], (OK, ([512, 512], MANUAL_AUXILIARY, 0)))):
        if _select(core, group, applied, recorded, case["auxiliary"], case["gate"]) != expected:
            raise AssertionError(f"{case['file']}: selection at {applied}")
        checks += 1
    for applied in KEYLESS:
        if _select(core, group, applied, recorded, case["auxiliary"], case["gate"])[0] == OK:
            raise AssertionError(f"{case['file']}: a version-8 group took gains without a key: {applied}")
        checks += 1
    # Without an as-shot key, every applied key is manual.
    if _select(core, group, OTHER_GAINS[0], [0.0, 1.0, 1.0], case["auxiliary"], case["gate"]) != manual:
        raise AssertionError(f"{case['file']}: selection without an as-shot key")
    return checks + 1


def _test_version9_selection(core, case: dict) -> int:
    """The recorded context at the as-shot key; under any other gains the
    manual one, keyed on the as-shot gains, and its blend level."""
    group, key = GROUPS[case["group"]], case["q9_rb"]
    recorded = [key[0] / 512, 1.0, key[1] / 512]
    selection = _select(core, group, recorded, recorded, case["auxiliary"], case["gate"])
    if selection != (OK, (key, case["auxiliary"], case["gate"])):
        raise AssertionError(f"{case['file']} code {case['auxiliary']}: as-shot selection {selection}")
    checks = 1
    for applied in [_f32([recorded[0] * 1.1, 1.0, recorded[2]]), *OTHER_GAINS]:
        selection = _select(core, group, applied, recorded, case["auxiliary"], case["gate"])
        if selection != (OK, (key, MANUAL_AUXILIARY, 0)):
            raise AssertionError(f"{case['file']} code {case['auxiliary']}: {applied} selected {selection}")
        manual = {**case, "auxiliary": MANUAL_AUXILIARY, "gate": 0, "blend": case["manual_blend"]}
        _prepared(core, group, manual, f"{case['file']} at {applied}")
        checks += 1
    return checks


def _test_version9(core, inputs: dict, golden: dict, neutral: set[str]) -> tuple[int, int, int]:
    """The version-9 groups. Returns the kernel checks, selector states and scene values."""
    if tuple(golden["groups"]) != VERSION9:
        raise AssertionError(f"the version-9 goldens cover {list(golden['groups'])}")
    checks = selectors = values = 0
    base = len(inputs["base_probes"])
    synthetic = {body["name"]: body["camera_inputs"] for body in inputs["bodies"]}
    for name, record in golden["groups"].items():
        group = GROUPS[name]
        checks += _test_version9_kernel(core, record["kernels"], group)
        for case in record["boundaries"]:
            _prepared(core, group, case, f"{name} {case['label']}")
            selectors += 1
        for case in record["zero_denominator"]:
            status, state = _prepare(core, group, case["body_q14"], case["q9_rb"], case["auxiliary"], case["gate"])
            expected = (DENOMINATOR, None) if case["zero_denominator"] else (OK, case["blend"])
            if (status, None if status else state.blend) != expected:
                raise AssertionError(f"{name} zero-denominator body, code {case['auxiliary']}: status {status}")
            selectors += 1
        for body in record["bodies"]:
            pixels = synthetic.get(body["name"], inputs["bodies"][0]["camera_inputs"])
            for case in body["cases"]:
                state = _prepared(core, group, case, f"{name} {body['name']} {case['q9_rb']}", body["body_q14"])
                selectors += 1
                vectors = (pixels if case["inputs"] == "all" else pixels[:base]) + body["seam_inputs"]
                for vector, expected in zip(vectors, case["rec2020"], strict=True):
                    for got, wanted in zip(_apply(core, state, vector), expected):
                        _assert_close(got, wanted)
                    values += 3
                # The float RGBA path, with alpha bits, in place and on refusal.
                if "rec2020_float32_input" in case:
                    for vector, expected in zip(vectors, case["rec2020_float32_input"], strict=True):
                        _test_pixel(core, state, vector, expected)
                        values += 3
                if body["name"] == "synthetic_identity" and name in neutral:
                    for value in _apply(core, state, [1.0, 1.0, 1.0]):
                        _assert_close(value, 1.0)
                if case["inputs"] == "all":
                    _test_homogeneity(core, state)
    return checks, selectors, values


def main() -> None:
    inputs = fixture("scene_inputs.json", "nikon-scene-inputs/1")
    version8 = fixture("scene_golden_version8.json", "nikon-scene-golden-version8/1")
    version9 = fixture("scene_golden_version9.json", "nikon-scene-golden-version9/1")
    states = fixture("nikon_states.json", "nikon-states/1")["states"]
    neutral = neutral_groups()
    with tempfile.TemporaryDirectory(prefix="nikon-scene-test-") as tmp:
        core = _compile(Path(tmp))
        _test_q9(core)
        recorded = _test_states(core, states)
        boundaries = _test_boundaries(core)
        selections = _test_selection(core, states)
        values8, selectors8, z7 = _test_version8(core, inputs, version8, neutral)
        kernels, selectors9, values9 = _test_version9(core, inputs, version9, neutral)
        last = inputs["bodies"][-1]
        _test_transactions(core, last["body_q14"], z7[last["name"], 6])
        # The signed and HDR probe through the float RGBA path.
        body = next(body for body in inputs["bodies"] if body["name"] == "synthetic_identity")
        probe = next(i for i, row in enumerate(inputs["base_probes"]) if row["name"] == "hdr_cancellation")
        case = next(case for record in version8["groups"]["Z7"]["bodies"] if record["name"] == body["name"]
                    for case in record["cases"] if (case["auxiliary"], case["blend"]) == (MANUAL_AUXILIARY, 6))
        _test_pixel(core, z7[body["name"], 6], body["camera_inputs"][probe], case["rec2020"][probe])
    print(f"PASS: {recorded} selections at Nikon's recorded states, {boundaries + selectors8 + selectors9} other "
          f"selector states and {kernels} kernel checks, all exact; {selections} checks of the selector's inputs; "
          f"{values8} scene values of the version-8 groups and {values9} of the version-9 groups; Q9 boundaries, "
          "refusals, scaling, alpha and in-place checks")


if __name__ == "__main__":
    main()
