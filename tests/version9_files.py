"""The recorded version-9 files and the GUI checks' comparisons with the reference.

``fixtures/nikon_states.json`` holds, for the sample files the checks were run
on, the blend level Nikon's own software chose. A host check looks a file up
by its SHA-256; a file that is not listed is still compared with the reference.
"""
from __future__ import annotations

import json
from pathlib import Path

from reference.nef import VERSION9_MODELS, read_nef, sha256
from reference.scene import CaptureReference

STATES = Path(__file__).resolve().parent / "fixtures/nikon_states.json"
GROUPS = sorted(set(VERSION9_MODELS.values()))


def load(path: Path = STATES) -> dict:
    """The recorded version-9 files' as-shot states by NEF SHA-256."""
    document = json.loads(path.read_text(encoding="utf-8"))
    if document.get("schema") != "nikon-states/1":
        raise ValueError(f"{path}: unexpected schema")
    return {state["nef_sha256"]: state for state in document["states"] if "nef_sha256" in state}


def expected(files: dict, digest: str, manual: bool) -> dict | None:
    """The blend level a recorded file must select, with its source; None for
    a file that is not recorded."""
    state = files.get(digest)
    if state is None:
        return None
    if not manual:
        return {"blend": state["blend"], "source": "Nikon, as shot"}
    return {"blend": state["manual_blend"], "source": f"{state['manual_from']}, at the manual code"}


# The constant probe and live stages use the same three WB contexts.
PROBE_PIXEL = (0.3, 0.2, 0.1)
PROBE_CONTEXTS = {"as_shot": "as_shot", "red_x1.1": "changed", "wb_disabled": "disabled",
                  "as_shot_restored": "as_shot"}
LIVE_CONTEXTS = {"as_shot": "as_shot", "changed": "changed", "restored": "as_shot",
                 "disabled": "disabled", "enabled": "as_shot"}
LIVE_SAMPLES = 16


def check_live(details: dict, references: dict, gains: dict) -> dict:
    """Compare live output with the reference on the input of that same call."""
    import numpy as np

    steps = details["steps"]
    ports = details["ports"]
    if [step["label"] for step in steps] != list(LIVE_CONTEXTS) or ports != ["full", "preview"]:
        raise ValueError("unexpected GUI white-balance stages or pipes")
    last_call = {port: 0 for port in ports}
    results = {}
    for step in steps:
        label = step["label"]
        context = LIVE_CONTEXTS[label]
        reference = references[context]
        if (not step["passed"] or step["status"] != [details["status_codes"]["VALID"]] * len(ports)
                or len(step["live"]) != len(ports)):
            raise ValueError(f"{label}: missing successful live calls")
        results[label] = {}
        for port, live in zip(ports, step["live"]):
            if live["call"] <= last_call[port]:
                raise ValueError(f"{label}/{port}: reused an earlier call")
            last_call[port] = live["call"]
            if (live["wb_enabled"] != (context != "disabled")
                    or not np.array_equal(np.asarray(live["wb_rgb"], dtype=np.float32), gains[context])):
                raise ValueError(f"{label}/{port}: unexpected live WB descriptor {live['wb_rgb']}")
            samples = live["samples"]
            src, actual = (np.asarray([sample[key] for sample in samples], dtype=np.float32)
                           for key in ("input", "output"))
            if src.shape != (LIVE_SAMPLES, 4) or actual.shape != src.shape or not live["alpha_equal"]:
                raise ValueError(f"{label}/{port}: missing samples or changed alpha")
            expected_rgb = reference.apply(src[:, :3].astype(np.float64)).astype(np.float32).astype(np.float64)
            actual_rgb = actual[:, :3].astype(np.float64)
            error = np.abs(actual_rgb - expected_rgb)
            allowed = 2e-6 + 2e-6 * np.abs(expected_rgb)
            if not (np.all(np.isfinite(actual_rgb)) and np.all(error <= allowed)):
                raise ValueError(f"{label}/{port}: live RGB differs from the reference at level {reference.blend}")
            results[label][port] = {"samples": len(samples), "blend": reference.blend,
                                    "maximum_absolute_error": float(error.max())}
    return results


def check_gui(details: dict, nef: Path) -> tuple[dict, dict]:
    """Check the no-commit probe and both pipes' live values for every stage."""
    import numpy as np

    context, digest = read_nef(nef), sha256(nef)
    group = context["group"]
    if group not in GROUPS:
        raise ValueError(f"{nef.name}: not a version-9 file")
    files = load()
    rgb = np.asarray(context["rgb"], dtype=np.float32)
    changed = rgb.copy()
    changed[0] *= np.float32(1.1)
    gains = {"as_shot": rgb, "changed": changed, "disabled": np.ones(3, dtype=np.float32)}
    references, contexts = {}, {}
    for label, applied in gains.items():
        reference = CaptureReference(context["body_q14"], applied, as_shot=context, group=group,
                                     wb_enabled=label != "disabled")
        manual = label != "as_shot"
        if reference.as_shot_context == manual:
            raise ValueError(f"{label}: the reference did not select the intended context")
        recorded = expected(files, digest, manual)
        if recorded is not None and reference.blend != recorded["blend"]:
            raise ValueError(f"the reference's level {reference.blend} is not {recorded['blend']} ({recorded['source']})")
        references[label] = reference
        contexts[label] = {"selector_q9_rb": reference.q9, "auxiliary": reference.auxiliary, "gate": reference.gate,
                           "blend": reference.blend, "recorded": recorded}

    probe = details["probe"]
    if (probe["result"] != 1 or probe["commits_before"] != probe["commits_after"]
            or details["zero_filled_inputs"] != [0, 0] or min(details["downstream_inputs"]) < 1):
        raise ValueError("the no-commit probe or downstream watch failed")
    pixel = np.asarray(PROBE_PIXEL, dtype=np.float32).astype(np.float64)
    if not np.array_equal(np.asarray(probe["input_rgba"][:3], dtype=np.float32), pixel):
        raise ValueError("the probe's input pixel is not the one this check evaluates")
    cases = {case["label"]: case for case in probe["cases"]}
    if set(cases) != set(PROBE_CONTEXTS):
        raise ValueError(f"unexpected probe cases {sorted(cases)}")
    results = {}
    for label, context_name in PROBE_CONTEXTS.items():
        wanted = references[context_name].apply(pixel[None, :])[0].astype(np.float32).astype(np.float64)
        actual = np.asarray(cases[label]["output"][:3], dtype=np.float32).astype(np.float64)
        error = np.abs(actual - wanted)
        allowed = 2e-6 + 2e-6 * np.abs(wanted)
        if not (np.all(np.isfinite(actual)) and np.all(error <= allowed)):
            raise ValueError(f"probe {label}: {list(actual)} differs from the reference's {list(wanted)}")
        results[label] = {"context": context_name, "output": list(actual), "reference": list(wanted),
                          "maximum_absolute_error": float(error.max())}
    return ({"nef_sha256": digest, "pixel": list(pixel), "contexts": contexts, "cases": results,
             "tolerance": "2e-6 + 2e-6 |reference| per channel, reference in float32"},
            check_live(details, references, gains))
