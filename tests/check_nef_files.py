#!/usr/bin/env python3
"""Check the C reader and selector on real NEF files, without darktable.

Builds nikon_nef.c and nikon_scene.c with the module's strict flags, once with
NIKON_NEF_ADMIT_Z8=0 and once without the macro, as the module is built. Then,
for each NEF of any supported camera:

- the C reader's colour group, body matrix, gate word, WhiteBalance code and
  as-shot gains equal the independent Python reader's (reference/nef.py). The
  reader needs no pixels, so it also takes the high-efficiency files that
  darktable may not decode;
- the build with the Z 8 switched off refuses a Z 8 file and reads any other
  camera's the same;
- at the as-shot white balance, at manual gains, with white balance disabled
  and at gains without a key, the C selector takes the same inputs and gives
  the same blend level as the reference (reference/scene.py), or refuses the
  same gains;
- for a file recorded in fixtures/nikon_states.json, the values read and the
  blend level are the ones recorded from Nikon's own software.

It reads the NEFs and writes nothing.
"""
from __future__ import annotations

import argparse
import ctypes as ct
import json
from pathlib import Path
import subprocess
import tempfile

from reference.nef import read_nef, sha256
from reference.scene import CaptureReference
from test_core import GROUPS, INCLUDE, OK, SOURCE, VERSION9, SceneState, Selection
import version9_files

SOURCES = [INCLUDE / "nikon_nef.c", SOURCE]
REFUSED = 2
# Applied gains other than as shot: manual, unity (disabled white balance) and
# gains without a Q9 key.
OTHER_GAINS = {"manual": (927 / 512, 1.0, 642 / 512), "disabled": None, "keyless": (0.0, 1.0, 1.0)}


class Metadata(ct.Structure):
    _fields_ = [("group", ct.c_int), ("body_q14", ct.c_int16 * 9), ("as_shot_rgb", ct.c_double * 3),
                ("as_shot_auxiliary", ct.c_int), ("as_shot_gate", ct.c_int)]


def build(temp: Path, refuse_z8: bool = False) -> ct.CDLL:
    library = temp / f"libnikon_files_{'refusing' if refuse_z8 else 'default'}.so"
    subprocess.run(["cc", "-std=c11", "-O2", "-fno-fast-math", "-ffp-contract=off", "-Wall", "-Wextra", "-Werror",
                    *(["-DNIKON_NEF_ADMIT_Z8=0"] if refuse_z8 else []), "-shared", "-fPIC", f"-I{INCLUDE}",
                    *map(str, SOURCES), "-lm", "-o", str(library)], check=True)
    core = ct.CDLL(str(library))
    core.nikon_nef_parse.argtypes = [ct.c_void_p, ct.c_size_t, ct.POINTER(Metadata)]
    core.nikon_scene_select.argtypes = [ct.c_int, ct.POINTER(ct.c_double), ct.c_int, ct.POINTER(ct.c_double),
                                        ct.c_int, ct.c_int, ct.POINTER(Selection)]
    core.nikon_scene_prepare.argtypes = [ct.c_int, ct.POINTER(ct.c_int16), ct.POINTER(ct.c_int), ct.c_int, ct.c_int,
                                         ct.POINTER(SceneState)]
    core.nikon_scene_version9_kernel.argtypes = [ct.c_int, ct.c_int, ct.POINTER(ct.c_int), ct.POINTER(ct.c_int16)]
    return core


def parse(core: ct.CDLL, raw: bytes):
    buffer = (ct.c_ubyte * len(raw)).from_buffer_copy(raw)
    metadata = Metadata()
    return core.nikon_nef_parse(buffer, len(raw), ct.byref(metadata)), metadata


def select(core: ct.CDLL, m: Metadata, applied) -> tuple | None:
    """The C selector's inputs and the prepared blend level for these applied
    gains, with a version-9 group's kernel weight; None where it refuses them."""
    selection, state = Selection(), SceneState()
    as_shot = (ct.c_double * 3)(*m.as_shot_rgb)
    gains = None if applied is None else (ct.c_double * 3)(*applied)
    if core.nikon_scene_select(m.group, gains, applied is not None, as_shot, m.as_shot_auxiliary, m.as_shot_gate,
                               ct.byref(selection)) != OK:
        return None
    if core.nikon_scene_prepare(m.group, m.body_q14, selection.key, selection.auxiliary, selection.gate,
                                ct.byref(state)) != OK:
        raise AssertionError(f"the preparation for {applied} was refused")
    weight, kernel = ct.c_int(), (ct.c_int16 * 192)()
    if m.group >= GROUPS[VERSION9[0]] \
            and core.nikon_scene_version9_kernel(m.group, state.blend, ct.byref(weight), kernel) != OK:
        raise AssertionError(f"the kernel at level {state.blend} was refused")
    return list(selection.key), selection.auxiliary, selection.gate, state.blend, weight.value


def expected_selection(context: dict, applied) -> tuple | None:
    try:
        r = CaptureReference(context["body_q14"], (1.0, 1.0, 1.0) if applied is None else applied, as_shot=context,
                             group=context["group"], wb_enabled=applied is not None)
    except ValueError:
        return None
    weight = r.reference.version9_kernel(r.blend)[0] if r.reference.version9 else 0
    return r.q9, r.auxiliary, r.gate, r.blend, weight


def check(nef: Path, refusing: ct.CDLL, default: ct.CDLL, files: dict) -> dict:
    context, digest, raw = read_nef(nef), sha256(nef), nef.read_bytes()
    status, m = parse(default, raw)
    got = {"group": m.group, "body_q14": list(m.body_q14), "gate": m.as_shot_gate,
           "auxiliary": m.as_shot_auxiliary, "rgb": list(m.as_shot_rgb)}
    want = {"group": GROUPS[context["group"]], **{k: context[k] for k in ("body_q14", "gate", "auxiliary", "rgb")}}
    if status != OK or got != want:
        raise AssertionError(f"{nef.name}: reader status {status}, {got}, expected {want}")
    refused_status, other = parse(refusing, raw)
    z8 = context["model"] == "NIKON Z 8"
    if z8 and refused_status != REFUSED:
        raise AssertionError(f"{nef.name}: the reader with the Z 8 switched off returned {refused_status}")
    if not z8 and (refused_status != OK or bytes(other) != bytes(m)):
        raise AssertionError(f"{nef.name}: the reader with the Z 8 switched off read it differently")

    selections = {}
    for label, applied in {"as shot": context["rgb"], **OTHER_GAINS}.items():
        selections[label] = select(default, m, applied)
        wanted = expected_selection(context, applied)
        if selections[label] != wanted:
            raise AssertionError(f"{nef.name}: {label} white balance selected {selections[label]}, "
                                 f"the reference {wanted}")
    as_shot = selections["as shot"]
    record = files.get(digest)
    if record is not None:
        levels = [value for pair in record["wb_levels"] for value in pair]
        read = (context["model"], context["group"], context["body_q14"], as_shot[0], context["auxiliary"],
                context["gate"], context["colour_version"], context["white_balance_text"].rstrip(), context["wb_levels"][:4])
        kept = (record["model"], record["group"], record["body_q14"], record["q9_rb"], record["auxiliary"],
                record["gate"], record["colour_version"], record["white_balance_text"], levels)
        if read != kept:
            raise AssertionError(f"{nef.name}: read {read}, recorded {kept}")
        if as_shot[3:] != (record["blend"], record["weight_q11"]):
            raise AssertionError(f"{nef.name}: level and weight {as_shot[3:]}, Nikon's "
                                 f"{record['blend']}, {record['weight_q11']}")
        if any(selections[label][3] != record["manual_blend"] for label in OTHER_GAINS):
            raise AssertionError(f"{nef.name}: manual levels {selections}, recorded {record['manual_blend']}")
    return {"nef_sha256": digest, "model": context["model"], "group": context["group"],
            "colour_version": context["colour_version"], "white_balance_text": context["white_balance_text"],
            "selections": selections, "recorded": None if record is None else record["file"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--nef", action="append", required=True, type=Path,
                        help="a NEF of a supported camera")
    args = parser.parse_args()
    files = version9_files.load()
    with tempfile.TemporaryDirectory(prefix="nikon-nef-files-") as temporary:
        temp = Path(temporary)
        refusing, default = build(temp, refuse_z8=True), build(temp)
        results = [check(nef, refusing, default, files) for nef in args.nef]
    print(json.dumps(results, indent=1))
    recorded = sum(result["recorded"] is not None for result in results)
    print(f"PASS: the C reader and selector equal the Python reference on {len(results)} NEF files at the as-shot, "
          f"a manual, a disabled and a keyless white balance; {recorded} files are recorded and give the blend level "
          "Nikon's software chose")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
