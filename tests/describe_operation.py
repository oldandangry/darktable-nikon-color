#!/usr/bin/env python3
"""Calculate and draw what the colour operation does to real colours.

The figures and plots in docs/COLOR_PIPELINE.md and the chart table in
docs/VALIDATION.md come from here. The operation is the Python reference; the
colours are the ColorChecker patches of fixtures/chart_patches.json, taken with
a Z 7II. darktable itself is not run: its standard result is calculated from
its Z 7II matrix with a CAT16 light adaptation, as color calibration does it.

    python3 tests/describe_operation.py                  print the figures
    python3 tests/describe_operation.py --draw <folder>  draw the plots too (needs matplotlib)

Differences are CIEDE2000 with all factors one, in CIELAB for D50, adapted from
the output's D65 with Bradford. The chart's white patch is the white. Averages
are over the 18 coloured patches.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from reference.scene import CaptureReference, SceneReference, _rows, _signed_power

FIXTURES = Path(__file__).resolve().parent / "fixtures"
D50 = np.array([0.9642, 1.0, 0.8249])
D65 = np.array([0.95047, 1.0, 1.08883])
BRADFORD = np.array([[0.8951, 0.2664, -0.1614], [-0.7502, 1.7135, 0.0367], [0.0389, -0.0685, 1.0296]])
CAT16 = np.array([[0.401288, 0.650173, -0.051461], [-0.250268, 1.204414, 0.045854], [-0.002079, 0.048952, 0.953127]])
REC2020 = ((0.708, 0.292), (0.170, 0.797), (0.131, 0.046))
# XYZ (D65) to camera for the Z 7II, from darktable's camera list.
DARKTABLE_Z7II = np.array([[13705, -6004, -1400], [-5464, 13568, 2062], [-940, 1706, 7618]]) / 10000


def adaptation(source, destination, basis=BRADFORD):
    return np.linalg.solve(basis, np.diag((basis @ destination) / (basis @ source)) @ basis)


def rgb_to_xyz(primaries, white):
    columns = np.array([[x / y, 1, (1 - x - y) / y] for x, y in primaries]).T
    return columns * np.linalg.solve(columns, white)


REC2020_TO_D50 = adaptation(D65, D50) @ rgb_to_xyz(REC2020, D65)


def lab(xyz):
    t = np.asarray(xyz) / D50
    f = np.where(t > 216 / 24389, np.cbrt(t), (24389 / 27 * t + 16) / 116)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], axis=-1)


def chroma(v):
    return np.hypot(v[..., 1], v[..., 2])


def de2000(p, q):
    (l1, a1, b1), (l2, a2, b2) = np.moveaxis(p, -1, 0), np.moveaxis(q, -1, 0)
    mean = (np.hypot(a1, b1) + np.hypot(a2, b2)) / 2
    g = 0.5 * (1 - np.sqrt(mean**7 / (mean**7 + 25.0**7)))
    a1, a2 = (1 + g) * a1, (1 + g) * a2
    c1, c2 = np.hypot(a1, b1), np.hypot(a2, b2)
    h1, h2 = np.degrees(np.arctan2(b1, a1)) % 360, np.degrees(np.arctan2(b2, a2)) % 360
    grey = c1 * c2 == 0
    dh = np.where(grey, 0, (h2 - h1 + 180) % 360 - 180)
    dh_metric = 2 * np.sqrt(c1 * c2) * np.sin(np.radians(dh / 2))
    lm, cm, total = (l1 + l2) / 2, (c1 + c2) / 2, h1 + h2
    hm = np.where(grey, total, np.where(np.abs(h1 - h2) <= 180, total / 2,
                                        np.where(total < 360, (total + 360) / 2, (total - 360) / 2)))

    def cosine(factor, offset):
        return np.cos(np.radians(factor * hm + offset))

    t = 1 - 0.17 * cosine(1, -30) + 0.24 * cosine(2, 0) + 0.32 * cosine(3, 6) - 0.20 * cosine(4, -63)
    sl = 1 + 0.015 * (lm - 50) ** 2 / np.sqrt(20 + (lm - 50) ** 2)
    sc, sh = 1 + 0.045 * cm, 1 + 0.015 * cm * t
    rt = -np.sin(np.radians(60 * np.exp(-(((hm - 275) / 25) ** 2)))) * 2 * np.sqrt(cm**7 / (cm**7 + 25.0**7))
    return np.sqrt(((l2 - l1) / sl) ** 2 + ((c2 - c1) / sc) ** 2 + (dh_metric / sh) ** 2
                   + rt * (c2 - c1) / sc * dh_metric / sh)


class Stages:
    """The operation of one image, whole and with parts of it left out, as CIELAB."""

    def __init__(self, image: CaptureReference):
        self.image, ref = image, image.reference
        self.main = (ref.terminal / ref.terminal[0, 0]) @ ref.L     # T L
        self.neutral = self.main.sum(axis=1)

    def _lab(self, scene):
        return lab(scene @ (REC2020_TO_D50 @ self.image.reference.output).T)

    def prepared(self, rgb):
        return rgb @ self.image.body.T @ self.image.reference.policy.T

    def camera(self, rgb):
        """Camera RGB after the body matrix, read as if it were linear sRGB."""
        return self._lab(self.prepared(rgb))

    def main_matrix(self, rgb, encoded=True):
        """L and T without the hue step, on power-encoded values or in linear light."""
        gamma = self.image.reference.gamma if encoded else 1.0
        x = _signed_power(self.prepared(rgb), 1 / gamma)
        return self._lab(_signed_power(x @ self.main.T, gamma))

    def whole(self, rgb):
        return lab(self.image.apply(rgb) @ REC2020_TO_D50.T)

    def without_body(self, rgb):
        ref = self.image.reference
        return self._lab(ref.scene(rgb @ ref.policy.T, self.image.blend))


def darktable_standard(raw, white):
    """XYZ, D50, with the white at Y = 1: camera matrix, then CAT16 from the chart's white."""
    to_d50 = adaptation(D65, D50) @ np.linalg.inv(DARKTABLE_Z7II)
    seen = to_d50 @ white
    return raw @ (adaptation(seen / seen[1], D50, CAT16) @ to_d50).T / seen[1]


def best_matrix(rgb, target):
    """The white-preserving 3x3 whose results come closest to the target, least squares in CIEDE2000."""
    def errors(p):
        first, second = p[:3], p[3:]
        matrix = np.stack([first, second, D50 - first - second], axis=1)
        return np.nan_to_num(de2000(lab(rgb @ matrix.T), target), nan=100.0)

    b = lab_inverse(target) - rgb[:, 2:3] * D50
    a = rgb[:, :2] - rgb[:, 2:3]
    p, damping = np.linalg.lstsq(a, b, rcond=None)[0].ravel(), 1e-3
    now = errors(p)
    for _ in range(200):
        jacobian = np.stack([(errors(p + step) - now) / 1e-6 for step in 1e-6 * np.eye(6)], axis=1)
        normal = jacobian.T @ jacobian
        trial = p - np.linalg.solve(normal + damping * np.diag(np.diag(normal)), jacobian.T @ now)
        new = errors(trial)
        if new @ new < now @ now:
            p, now, damping = trial, new, damping / 3
        else:
            damping *= 4
    return now


def lab_inverse(v):
    fy = (v[:, 0] + 16) / 116
    f = np.stack([fy + v[:, 1] / 500, fy, fy - v[:, 2] / 200], axis=1)
    return np.where(f > 6 / 29, f**3, (116 * f - 16) * 27 / 24389) * D50


def left_out_fit(rgb, target, coloured):
    """For each patch, a white-preserving 3x3 fitted in XYZ to the other patches, the white excepted."""
    result = np.array(target)
    rows = [i for i in range(len(rgb)) if i != 18]
    for patch in rows:
        train = [i for i in rows if i != patch]
        a = rgb[train, :2] - rgb[train, 2:3]
        beta = np.linalg.lstsq(a, target[train] - rgb[train, 2:3] * D50, rcond=None)[0]
        result[patch] = (rgb[patch, :2] - rgb[patch, 2]) @ beta + rgb[patch, 2] * D50
    return result[coloured]


class Chart:
    def __init__(self, light: str):
        chart = json.loads((FIXTURES / "chart_patches.json").read_text(encoding="utf-8"))
        self.names = [p["patch"] for p in chart["patches"]]
        raw = np.array([p[light] for p in chart["patches"]])
        self.raw, self.white = raw, raw[18]                   # patch 19 is the white
        self.rgb = raw / self.white
        gains = self.white[1] / self.white
        self.image = CaptureReference(chart["body_matrix_q14"], gains, group="Z7")
        x, y, luminance = np.array([p["published_xyY"] for p in chart["patches"]]).T
        xyz = np.stack([x / y, np.ones_like(x), (1 - x - y) / y], axis=1) * luminance[:, None]
        self.scale = luminance[18]
        self.published = xyz @ adaptation(xyz[18] / self.scale, D50).T
        self.coloured = np.arange(18)


def spread(v):
    return f"{v.mean():.2f} (max {v.max():.2f})"


def report():
    print("What each part of the operation does to the 18 coloured patches (CIEDE2000)")
    for light in ("daylight", "low_light"):
        chart = Chart(light)
        stages, rgb = Stages(chart.image), chart.rgb[chart.coloured] * chart.scale
        camera, main, whole = stages.camera(rgb), stages.main_matrix(rgb), stages.whole(rgb)
        print(f"  {light}, blend level {chart.image.blend}:")
        print(f"    mean chroma C*ab: camera RGB read as sRGB {chroma(camera).mean():.1f}, "
              f"after L and T {chroma(main).mean():.1f}, whole {chroma(whole).mean():.1f}")
        print(f"    L and T {spread(de2000(camera, main))}; hue step {spread(de2000(main, whole))}; "
              f"body matrix {spread(de2000(stages.without_body(rgb), whole))}")
        print(f"    same matrix in linear light instead: {spread(de2000(stages.main_matrix(rgb, encoded=False), whole))}; "
              f"best single 3x3 for these colours: {spread(best_matrix(rgb, whole))}")

    print("Against the chart's published values (CIEDE2000, mean of 18)")
    for light in ("daylight", "low_light"):
        chart = Chart(light)
        k = chart.coloured
        target = lab(chart.published)[k]
        module = lab(chart.image.apply(chart.rgb) @ REC2020_TO_D50.T * chart.scale)[k]
        standard = lab(darktable_standard(chart.raw, chart.white) * chart.scale)[k]
        fitted = lab(left_out_fit(chart.rgb * chart.scale, chart.published, k))
        print(f"  {light}: module {de2000(target, module).mean():.2f}, darktable's matrix "
              f"{de2000(target, standard).mean():.2f}, fitted matrix {de2000(target, fitted).mean():.2f}; "
              f"chroma, module over matrix, median {np.median(chroma(module) / chroma(standard)):.2f}")

    print("A noisy dark grey, averaged after the operation and lifted to mid-grey")
    image, random = Chart("daylight").image, np.random.default_rng(4)
    grey = lab(np.full(3, 0.18) @ REC2020_TO_D50.T)
    for ratio in (20, 10, 5, 3):
        mean = image.apply(1 + random.normal(0, 1 / ratio, (400000, 3))).mean(axis=0)
        print(f"  signal/noise {ratio:2d}: R {mean[0]:.3f}, G {mean[1]:.3f}, B {mean[2]:.3f}, "
              f"{de2000(lab(0.18 * mean @ REC2020_TO_D50.T), grey):.1f} dE00")
    print("Only the blue channel responds, (0, 0, 1):", image.apply(np.array([[0.0, 0.0, 1.0]]))[0].round(2))


INK, MUTED, GRID, BLUE, ORANGE, AQUA = "#191919", "#666666", "#e4e4e4", "#257de0", "#f47230", "#00b894"
RAMP = ("#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e")
SHOWN = {"red": "red", "yellow": "yellow", "green": "green", "cyan": "cyan", "blue": "blue", "magenta": "magenta",
         "orange": "orange", "purple": "purple"}


def draw(folder: Path):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.colors import BoundaryNorm, ListedColormap
    plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9, "text.color": INK, "axes.labelcolor": MUTED,
                         "xtick.color": MUTED, "ytick.color": MUTED, "axes.edgecolor": GRID, "axes.titlesize": 10,
                         "axes.titleweight": "bold", "axes.titlelocation": "left", "axes.spines.top": False,
                         "axes.spines.right": False, "svg.hashsalt": "nikon", "axes.axisbelow": True})

    def save(figure, name):
        figure.savefig(folder / f"{name}.svg", metadata={"Date": None, "Creator": None}, facecolor="white")
        plt.close(figure)

    def plain(axes):
        axes.grid(color=GRID, linewidth=0.6)
        axes.tick_params(length=0)

    chart = Chart("daylight")
    stages, k = Stages(chart.image), chart.coloured
    rgb = chart.rgb[k] * chart.scale
    whole = stages.whole(rgb)
    standard = lab(darktable_standard(chart.raw, chart.white) * chart.scale)[k]

    figure, panels = plt.subplots(1, 2, figsize=(9.2, 5.1), sharex=True, sharey=True, layout="constrained")
    for axes, start, title, label in ((panels[0], stages.camera(rgb), "What the operation does", "camera RGB read as sRGB"),
                                      (panels[1], standard, "Against darktable's matrix", "darktable's matrix")):
        plain(axes)
        axes.axhline(0, color=MUTED, linewidth=0.6)
        axes.axvline(0, color=MUTED, linewidth=0.6)
        for s, e in zip(start, whole):
            axes.plot([s[1], e[1]], [s[2], e[2]], color=MUTED, linewidth=1.2, zorder=2)
        axes.scatter(start[:, 1], start[:, 2], s=34, facecolor="white", edgecolor=MUTED, linewidth=1.3, zorder=3, label=label)
        axes.scatter(whole[:, 1], whole[:, 2], s=44, color=BLUE, edgecolor="white", linewidth=1.2, zorder=4, label="with the module")
        for name, point in zip(chart.names, whole):
            if name in SHOWN:
                away = point[1:] / np.hypot(*point[1:])
                axes.annotate(SHOWN[name], point[1:], xytext=away * 9, textcoords="offset points", fontsize=8.5,
                              ha="left" if away[0] > 0.35 else "right" if away[0] < -0.35 else "center",
                              va="bottom" if away[1] > 0.35 else "top" if away[1] < -0.35 else "center")
        axes.set(title=title, xlabel="a*  (green to red)", xlim=(-75, 80), ylim=(-75, 95), aspect="equal")
        axes.legend(frameon=False, loc="lower left", fontsize=8.5, handletextpad=0.3, borderaxespad=0.1)
    panels[0].set_ylabel("b*  (blue to yellow)")
    save(figure, "chart-colours")

    figure, axes = plt.subplots(figsize=(6.6, 3.7), layout="constrained")
    plain(axes)
    amount = np.linspace(0, 1, 101)[:, None]
    for name, colour in (("blue", BLUE), ("red", ORANGE), ("green", AQUA)):
        patch = chart.rgb[chart.names.index(name)] * chart.scale
        mixture = (1 - amount) * patch.mean() + amount * patch
        difference = de2000(stages.main_matrix(mixture, encoded=False), stages.whole(mixture))
        axes.plot(100 * amount[:, 0], difference, color=colour, linewidth=2)
        axes.annotate(f"{name} patch", (100, difference[-1]), xytext=(6, 0), textcoords="offset points", va="center")
    axes.set(xlim=(0, 118), ylim=(0, None), xlabel="from grey (0) to the chart's patch (100)", ylabel="difference, ΔE00",
             title="How far the operation is from the same matrix in linear light")
    axes.set_xticks(range(0, 101, 20))
    save(figure, "away-from-grey")

    figure, panels = plt.subplots(2, 1, figsize=(7.6, 5.2), sharex=True, layout="constrained")
    reference = chart.image.reference
    angle = np.radians(np.linspace(0, 360, 1441))
    circle = np.stack([np.zeros_like(angle), np.cos(angle), np.sin(angle)], axis=1)
    encoded = _rows(_signed_power(stages.prepared(rgb), 1 / reference.gamma), reference.L)
    for axes in panels:
        plain(axes)
        axes.axhline(0, color=MUTED, linewidth=0.8)
    for level, colour in ((0, RAMP[2]), (3, RAMP[4]), (6, RAMP[6])):
        turned = reference._turn(circle, reference.kernels(level))
        gain = 100 * (np.hypot(turned[:, 1], turned[:, 2]) - 1)
        turn = np.degrees(np.arctan2(turned[:, 2], turned[:, 1]) - angle)
        for axes, values in ((panels[0], gain), (panels[1], (turn + 180) % 360 - 180)):
            axes.plot(np.degrees(angle), values, color=colour, linewidth=2, label=f"level {level}")
    panels[0].legend(frameon=False, ncols=3, loc="upper right", bbox_to_anchor=(1, 1.16), fontsize=8.5)
    panels[0].set(title="The hue step, Z7 group", ylabel="change of size, %")
    panels[1].set(ylabel="turn, degrees", xlabel="angle in the opponent plane (z1, z2)", xlim=(0, 360))
    panels[1].set_xticks(range(0, 361, 45))
    low, high = panels[1].get_ylim()
    panels[1].set_ylim(low - 0.16 * (high - low), high)
    for name in ("red", "yellow", "green", "cyan", "blue", "magenta"):
        z = encoded[chart.names.index(name)]
        at = np.degrees(np.arctan2(z[2], z[1])) % 360
        for axes in panels:
            axes.axvline(at, color=GRID, linewidth=1.4, zorder=0)
        panels[1].annotate(name, (at, panels[1].get_ylim()[0]), xytext=(0, 3), textcoords="offset points", ha="center", fontsize=8.5)
    save(figure, "hue-step")

    states = json.loads((FIXTURES / "nikon_states.json").read_text(encoding="utf-8"))["states"]
    shot = [s for s in states if s["group"] == "Z7" and s["origin"] == "as shot"]
    red, blue = np.linspace(0.9, 2.9, 401), np.linspace(0.9, 2.9, 401)
    body = shot[0]["body_q14"]
    level = [[reference.select(body, (int(512 * r), int(512 * b))) for r in red] for b in blue]
    figure, axes = plt.subplots(figsize=(5.9, 4.9), layout="constrained")
    axes.tick_params(length=0)
    image = axes.imshow(level, cmap=ListedColormap(RAMP), norm=BoundaryNorm(np.arange(-0.5, 7), 7), origin="lower",
                        extent=(0.9, 2.9, 0.9, 2.9), interpolation="nearest")
    bar = figure.colorbar(image, ax=axes, ticks=range(7), label="blend level", shrink=0.85)
    bar.ax.tick_params(length=0)
    bar.outline.set_visible(False)
    keys = np.array([s["q9_rb"] for s in shot]) / 512
    axes.scatter(keys[:, 0], keys[:, 1], s=46, color=ORANGE, edgecolor="white", linewidth=1.4, zorder=3, label="recorded Z 7II photos, as shot")
    axes.text(0.94, 2.84, "warm light", color="white", va="top")
    axes.text(2.86, 0.94, "cool light", color="white", ha="right")
    axes.legend(frameon=True, facecolor="white", edgecolor="none", framealpha=0.9, loc="upper right", fontsize=8.5)
    axes.set(xlabel="red gain", ylabel="blue gain", title="Blend level for a manual white balance", aspect="equal")
    save(figure, "blend-level")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--draw", type=Path, metavar="FOLDER", help="write the four plots to this folder as SVG")
    args = parser.parse_args()
    check = de2000(np.array([50, 2.6772, -79.7751]), np.array([50, 0, -82.7485]))    # Sharma's first pair
    if abs(check - 2.0425) > 1e-4:
        raise SystemExit("FAIL: the CIEDE2000 formula is wrong")
    report()
    if args.draw:
        args.draw.mkdir(parents=True, exist_ok=True)
        draw(args.draw)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
