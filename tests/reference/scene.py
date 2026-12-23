"""The module's colour operation in Python, written independently of the C code.

It reads the same data file as the C helpers, ``src/data/nikon_scene.json``, and
shares no code with them. The compact checks compare its results with the C
helpers' (``test_reference.py``, ``test_core.py``); the full-image checks
compare it with the pixels darktable wrote (``compare_capture.py``,
``compare_windows_pfm.py``).

One image is prepared from its white-balance gains and the camera's body
matrix. A selector chooses a blend level, 0 to 10, which mixes the two
coefficient banks B and U of the camera's colour group into 32 hue kernels.
Each pixel then goes through:

1. the body matrix, then P1, linear sRGB to Adobe RGB;
2. division by its largest absolute channel, the signed power 256/563, and L,
   which gives one neutral and two opponent coordinates;
3. the kernel of its hue, interpolated between two of the 32;
4. the terminal matrix, the signed power 563/256, and the scale from step 2;
5. the output matrix to linear Rec.2020.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np


DATA = Path(__file__).resolve().parents[2] / "src/data/nikon_scene.json"
# The WhiteBalance code that stands for a manually set white balance.
MANUAL_AUXILIARY = 3
# The encoded scale of the terminal matrix. It divides out: neutral_encoded is
# 39 times the matrix's first element.
ENCODED_SCALE = 39.0


class ZeroDenominator(ValueError):
    """The selector's projection has no first component, so it selects nothing."""


def load_data(path: Path = DATA) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != "nikon-scene-input/4":
        raise ValueError(f"{path}: unexpected schema {data.get('schema')!r}")
    return data


def q9_key(gains) -> list[int] | None:
    """Red and blue over green times 512, truncated; None when the gains give no key."""
    wb = np.asarray(gains, dtype=np.float64)
    if wb.shape != (3,) or not np.all(np.isfinite(wb)) or np.any(wb <= 0):
        return None
    with np.errstate(over="ignore"):
        scaled = wb[[0, 2]] * 512.0 / wb[1]
    if np.any(~np.isfinite(scaled)) or np.any(scaled < 1) or np.any(scaled >= 32768):
        return None
    return [int(scaled[0]), int(scaled[1])]


# The selector is defined in 16- and 32-bit integers that wrap.

def _i16(v: int) -> int:
    return (int(v) + 0x8000) % 0x10000 - 0x8000


def _i32(v: int) -> int:
    return (int(v) + 0x80000000) % 0x100000000 - 0x80000000


def _toward_zero(n: int, d: int) -> int:
    quotient = abs(n) // abs(d)
    return -quotient if (n < 0) != (d < 0) else quotient


def _rounded(n: int, d: int) -> int:
    """The selector's division: half away from zero while 2n fits 32 bits, else truncated."""
    n, d = _i32(n), _i32(d)
    if -0x40000000 <= n < 0x40000000:
        q = _i32(_toward_zero(2 * n, d) + (-1 if n < 0 else 1))
        return _i32(q + 1 if q < 0 else q) >> 1
    return _toward_zero(n, d)


def _round_away(n: int, d: int) -> int:
    q, r = divmod(abs(n), d)
    return (-1 if n < 0 else 1) * (q + (2 * r >= d))


def _kernels(rows, one: float) -> np.ndarray:
    """32 kernels from rows of k11, k12, k21, k22, k01, k02; the first column is (one, 0, 0)."""
    rows = np.asarray(rows, dtype=np.int64)
    kernels = np.zeros((32, 3, 3), dtype=np.int64)
    kernels[:, 0, 0] = one
    kernels[:, 0, 1:] = rows[:, 4:6]
    kernels[:, 1, 1:] = rows[:, 0:2]
    kernels[:, 2, 1:] = rows[:, 2:4]
    return kernels


def _signed_power(x: np.ndarray, power: float) -> np.ndarray:
    return np.sign(x) * np.abs(x) ** power


def _rows(x: np.ndarray, m: np.ndarray) -> np.ndarray:
    """m applied to each row of x, summed in the order the C code uses."""
    return (x[..., 0, None] * m[:, 0] + x[..., 1, None] * m[:, 1]) + x[..., 2, None] * m[:, 2]


class SceneReference:
    """One colour group's selector, hue kernels and scene operation."""

    def __init__(self, group: str, data: dict | None = None):
        data = load_data() if data is None else data
        record = {g["name"]: g for g in data["groups"]}.get(group)
        if record is None:
            raise ValueError(f"unknown colour group {group!r}")
        scene = data["scene"]
        self.group = group
        self.version9 = record["kernel_rule"] == "version9"
        self.calibration = record["calibration_matrix"]
        self.reference_q11 = record["reference_q11_rb"]
        self.gate_table = record["gate_table"]
        self.blend_map = data["selector"]["blend_map"]
        self.b_six, self.u_six = record["b_six_coefficients"], record["u_six_coefficients"]
        self.L = np.asarray(record["l_matrix"], dtype=np.float64)
        self.pairs = np.asarray(scene["hue_pairs"], dtype=np.int64)
        self.terminal = np.asarray(scene["terminal_matrix"], dtype=np.float64)
        self.neutral = scene["neutral_encoded"]
        self.gamma = scene["output_power"][0] / scene["output_power"][1]
        self.policy = np.asarray(scene["cms_p1_q10"], dtype=np.float64) / 1024.0
        self.output = np.asarray(scene["output_matrix_r_adobe"], dtype=np.float64)

    def gate_level(self, gate: int) -> int:
        """The gate table's blend level: the last row whose threshold is below trunc(gate / 4), or the first row."""
        value = _toward_zero(gate, 4)
        level = self.gate_table[0][1]
        for threshold, row_level in self.gate_table:
            if threshold < value:
                level = row_level
        return level

    def select(self, body_q14, key, auxiliary: int = MANUAL_AUXILIARY, gate: int = 0) -> int:
        """The blend level for a body matrix, Q9 key, WhiteBalance code and gate word."""
        if auxiliary == 21:
            return 0
        body = [int(v) for v in np.asarray(body_q14).ravel()]
        matrix = [[_i16(_rounded(_i32(sum(self.calibration[i][k] * body[3 * k + j] for k in range(3))), 16384))
                   for j in range(3)] for i in range(3)]
        red, blue = (_i16(_rounded(_i32(_i16(code) << 11), 4 * int(q)))
                     for code, q in zip(self.reference_q11, key))
        x, y, z = (_i16(_rounded(_i32(row[0] * red + row[1] * 2048 + row[2] * blue), 16384)) for row in matrix)
        if x == 0:
            raise ZeroDenominator(f"key {list(key)} has a zero projection denominator")
        u, v = _i16(_rounded(y * 6848, x)), _i16(_rounded(z * 6848, x))
        column = max(0, min(43, _toward_zero(_i16(u - v) + 6144, 256)))
        row = max(0, min(31, _toward_zero(_i16(-(u + v)) + 1024, 128)))
        level = self.blend_map[row][column]
        if auxiliary == 0 or 17 <= auxiliary <= 20:
            level = max(level, self.gate_level(gate))
        return level

    def version9_kernel(self, level: int) -> tuple[int, list[list[int]]]:
        """The Q11 weight and the 32 rows of Q8 integers of a version-9 group's kernels."""
        if not self.version9 or not 0 <= level <= 6:
            raise ValueError(f"the {self.group} group has no version-9 kernel at level {level}")
        weight = (10 - level) * 2048 // 10
        return weight, [[max(-512, min(511, _toward_zero(b * weight + _round_away(u, 8) * (2048 - weight), 2048)))
                         for b, u in zip(b_row, u_row)] for b_row, u_row in zip(self.b_six, self.u_six)]

    def kernels(self, level: int) -> np.ndarray:
        """The 32 hue kernels, 3x3, at one blend level."""
        if self.version9:
            return _kernels(self.version9_kernel(level)[1], 256).astype(np.float64) / 256
        if not 0 <= level <= 10:
            raise ValueError(f"no blend level {level}")
        weight = (10 - level) * 256 // 10
        return ((weight / 256) * (_kernels(self.b_six, 256) / 256)
                + ((256 - weight) / 256) * (_kernels(self.u_six, 2048) / 2048))

    def _turn(self, z: np.ndarray, kernels: np.ndarray) -> np.ndarray:
        """Each pixel's opponent coordinates through the kernel of its hue."""
        cb, cr = z[..., 1], z[..., 2]
        scale = np.maximum(np.abs(cb), np.abs(cr))
        b = np.divide(np.abs(cb), scale, out=np.zeros_like(scale), where=scale != 0)
        r = np.divide(np.abs(cr), scale, out=np.zeros_like(scale), where=scale != 0)
        position = np.clip(np.divide(8 * r, b + r, out=np.zeros_like(scale), where=(b + r) != 0), 0, 8)
        segment = np.minimum(np.floor(position).astype(np.int64), 7)
        quadrant = np.where(cr > 0, 2 + (cb >= 0), np.where(cb > 0, 1, 0))
        low, high = np.moveaxis(self.pairs[quadrant * 8 + segment], -1, 0)
        t = (position - segment)[..., None, None]
        return np.einsum("...ij,...j->...i", (1 - t) * kernels[low] + t * kernels[high], z)

    def scene(self, rgb: np.ndarray, level: int) -> np.ndarray:
        """Steps 2 to 4: linear RGB after the body matrix and P1 to the operation's linear output."""
        x = np.asarray(rgb, dtype=np.float64)
        if x.ndim != 2 or x.shape[1] != 3 or not np.all(np.isfinite(x)):
            raise ValueError("the reference needs finite Nx3 RGB")
        radius = np.max(np.abs(x), axis=-1, keepdims=True)
        unit = np.divide(x, radius, out=np.zeros_like(x), where=radius != 0)
        z = _rows(_signed_power(unit, 1 / self.gamma) * ENCODED_SCALE, self.L)
        with np.errstate(over="ignore", invalid="ignore"):
            out = radius * _signed_power(_rows(self._turn(z, self.kernels(level)), self.terminal) / self.neutral,
                                         self.gamma)
        if not np.all(np.isfinite(out)):
            raise OverflowError("the scene result overflows")
        return out


class CaptureReference:
    """The operation for one image: its body matrix, applied gains and as-shot context."""

    def __init__(self, body_q14, gains, as_shot: dict | None = None, *, group: str, wb_enabled: bool = True):
        """as_shot holds the NEF's "rgb" gains, WhiteBalance "auxiliary" code and
        "gate" word. A version-8 group keys on the applied gains, unity when
        white balance is disabled; a version-9 group keys on the as-shot gains
        whatever is applied. The as-shot code and gate count only when the
        applied gains have the as-shot key, and for a version-9 group only
        with white balance enabled; otherwise the manual code does, with gate 0."""
        self.reference = SceneReference(group)
        self.group = group
        version9 = self.reference.version9
        wb = np.asarray(gains if wb_enabled else (1.0, 1.0, 1.0), dtype=np.float64)
        if wb.shape != (3,) or not np.all(np.isfinite(wb)):
            raise ValueError("the white balance must be three finite gains")
        self.applied_q9 = q9_key(wb)
        recorded = None if as_shot is None else q9_key(as_shot["rgb"])
        self.q9 = recorded if version9 else self.applied_q9
        if self.q9 is None:
            raise ValueError("the as-shot gains give no Q9 key" if version9 else "the applied gains give no Q9 key")
        self.as_shot_context = ((wb_enabled or not version9) and self.applied_q9 is not None
                                and self.applied_q9 == recorded)
        self.auxiliary, self.gate = ((int(as_shot["auxiliary"]), int(as_shot["gate"])) if self.as_shot_context
                                     else (MANUAL_AUXILIARY, 0))
        body = np.asarray(body_q14, dtype=np.int16).reshape(3, 3)
        self.body = body.astype(np.float64) / 16384.0
        self.blend = self.reference.select(body, self.q9, self.auxiliary, self.gate)

    def apply(self, camera_rgb: np.ndarray) -> np.ndarray:
        """White-balanced camera RGB, Nx3, to linear Rec.2020."""
        rgb = np.asarray(camera_rgb, dtype=np.float64)
        if rgb.ndim != 2 or rgb.shape[1] != 3 or not np.all(np.isfinite(rgb)):
            raise ValueError("the reference needs finite Nx3 camera RGB")
        result = self.reference.scene((rgb @ self.body.T) @ self.reference.policy.T, self.blend) @ self.reference.output.T
        if not np.all(np.isfinite(result)):
            raise OverflowError("the reference produced non-finite Rec.2020 values")
        return result
