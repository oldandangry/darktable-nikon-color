# The colour specification

This page defines the Nikon option's calculation exactly: what it reads from the NEF, every rule and every rounding. It is complete enough to write the operation again from. What the steps mean, and where they come from, is on [the colour pipeline page](COLOR_PIPELINE.md). Read that one first.

The coefficients are in [`src/data/nikon_scene.json`](../src/data/nikon_scene.json). There are two implementations to compare with: the C code darktable runs, [`src/nikon_scene.c`](../src/nikon_scene.c), and a separate one in Python, [`tests/reference/scene.py`](../tests/reference/scene.py).

- [What it reads from the NEF](#what-it-reads-from-the-nef)
- [The blend level](#the-blend-level)
- [The colour operation](#the-colour-operation)
- [Greys](#greys)
- [Precision and execution](#precision-and-execution)
- [A worked example](#a-worked-example)

## What it reads from the NEF

All of it comes from the file's Nikon MakerNote, read once for each image by [`src/nikon_nef.c`](../src/nikon_nef.c).

| Value | Tag | Use |
| --- | --- | --- |
| Body matrix, nine signed 16-bit numbers in units of 1/16384 | in `0x0097` | the camera body's own colour correction |
| Gate word, one signed 16-bit number | in `0x0097` | helps to choose the blend level for automatic white balance |
| As-shot gains for red and blue | `0x000C` | recognize as-shot white balance |
| White-balance text, such as `AUTO1` or `SUNNY` | `0x0005` | which kind of white balance the camera used |
| Serial number and shutter count | `0x001D`, `0x00A7` | keys that decrypt `0x0097`, used for nothing else and neither kept nor shown |

The body matrix is close to identity and its rows sum to one, so it leaves greys grey. It differs between bodies of the same model.

The colour record `0x0097` has two layouts. The code calls them *version 8* and *version 9*, after the two generations of cameras:

| | Version 8 | Version 9 |
| --- | --- | --- |
| Cameras | Z 5, Z 6, Z 6II, Z 7, Z 7II, Z 30, Z 50, Z fc, D780 | Z5 II, Z5IIC, Z6III, Z 8, Z 9, Z50 II, Z f |
| Record version text | `0800`, `0801`, `0802` or `0228` | `0803` |
| Record length | 3,316 bytes | 166 bytes |
| Body matrix at | `+0x2C` | `+0x90` |
| Gate word at | `+0x3E` | `+0x3A` |

The white-balance text becomes a number, the *code*. Only three groups of codes matter afterwards:

| Code | Text | Meaning |
| --- | --- | --- |
| 0, 17 to 20 | `AUTO`, `AUTO0` to `AUTO2`, `UNDERWATER` | the gate word can raise the blend level |
| 21 | `NATURAL AUTO` | the blend level is 0 |
| all others | presets, kelvin values, measured presets | the blend level comes from the map alone |

Models that use the same colour data form a *colour group*:

| Group | Models |
| --- | --- |
| Z7 | Z 7, Z 7II |
| Z6 | Z 6, Z 6II, D780 |
| Z50 | Z 50, Z fc, Z 30 |
| Z5 | Z 5 |
| Z8 | Z 8, Z 9 |
| Z6III | Z6III |
| Zf | Z f, Z5 II, Z5IIC |
| Z50II | Z50 II |

## The blend level

The blend level is a whole number from 0 to 10. [The colour pipeline](COLOR_PIPELINE.md#the-blend-level) says what it means.

**1. The key.** The red and blue gains, divided by the green one, become two integers:

```text
key = ( trunc(512 · red/green), trunc(512 · blue/green) )
```

Both must lie from 1 to 32767. On version-8 cameras the gains are the ones darktable applies. On version-9 cameras they are always the as-shot gains in the NEF.

**2. The context.** If the applied gains give the same key as the NEF's as-shot gains, white balance counts as *as shot*, and the NEF's code and gate word are used. Otherwise the code is 3 and the gate word 0, which stand for a manual setting. On version-9 cameras a disabled white balance is always manual.

**3. The projection.** The key and the body matrix select a cell in a map of 32 × 44 levels that all groups share. `M` stands here for the body matrix as whole numbers, the way the NEF stores it. `S` is the group's calibration matrix, `r` its two reference values, and `[·]` a rounded division that keeps 16 bits:

```text
C = [ S · M / 16384 ]
v = ( [ r_red · 512 / key_red ], 2048, [ r_blue · 512 / key_blue ] )
(a, b, c) = [ C · v / 16384 ]
x = [ 6848 · b / a ],   y = [ 6848 · c / a ]
column = clamp( trunc((x − y + 6144) / 256), 0, 43 )
row    = clamp( trunc((1024 − x − y) / 128), 0, 31 )
level  = map[row][column]                               (0 to 6)
```

This is integer arithmetic, and its rounding is part of the definition: `[·]` rounds halves away from zero, and `trunc` drops the fraction. `rd()`, `i16()` and `select_blend()` in the C code give it exactly, overflow included. If `a` is 0, no level can be chosen, and the picture fails.

**4. The gate.** For the codes 0 and 17 to 20 the level is raised to the gate table's value if that is higher. The table's rows are pairs of a threshold and a level. The row that counts is the last one whose threshold is below `trunc(gate word / 4)`, or the first row if there is none. The highest level is 6, except in the Z5 group, where it is 10. For code 21 the level is 0 and steps 3 and 4 are skipped.

**At extreme gains** the 16-bit arithmetic wraps around. That happens when red is below about 0.11 of green, or blue below 0.09. The level then has no meaning, although the calculation still runs. No normal light comes near these values.

## The colour operation

For a white-balanced camera pixel `v`:

```text
x = P · M · v                          body matrix, then sRGB to Adobe RGB
s = max( |x1|, |x2|, |x3| )            if s = 0, the result is 0
z = L · (x/s)^(256/563)                neutral coordinate z0, opponent coordinates z1 and z2
w = K(hue of z) · z                    the hue-dependent adjustment
y = s · (T · w)^(563/256)              back to RGB, and to linear light
rgb = R · y                            linear Rec.2020, D65
```

A power of a negative number keeps the sign: `t^p` means `sign(t) · |t|^p`.

| Symbol | What it is | In the data file |
| --- | --- | --- |
| `M` | the body matrix divided by 16384 | from the NEF |
| `P` | linear sRGB to Adobe RGB, `[[732, 292, 0], [0, 1024, 0], [0, 42, 982]] / 1024` | `cms_p1_q10` |
| `L` | the group's opponent matrix | `l_matrix` |
| `K` | 32 matrices, one for each hue sector, mixed for the blend level | `b_six_coefficients`, `u_six_coefficients` |
| `T` | opponent coordinates back to RGB, divided by its first element | `terminal_matrix` |
| `R` | Adobe RGB to linear Rec.2020 | `output_matrix_r_adobe` |

After the division, `T` is approximately `[[1, 0, 1.4021], [1, −0.3455, −0.7146], [1, 1.7712, 0]]`. For the Z7 group, `L` is `[[198, 309, 5], [−65, −497, 562], [477, −478, 1]] / 512`. `T` does not undo `L`: [their product is the main colour matrix](COLOR_PIPELINE.md#the-main-matrix).

The division by `s` keeps the numbers near one, whatever the exposure. In exact arithmetic it changes nothing, because every other step passes a common factor through.

### Hue sectors

The hue of `z` is a position on a scale with 32 steps. The signs of `z1` and `z2` choose one of four quadrants `q`, and within it the position is `p`:

```text
q = 0 if z1 ≤ 0 and z2 ≤ 0             q = 1 if z1 > 0 and z2 ≤ 0
q = 2 if z1 < 0 and z2 > 0             q = 3 if z1 ≥ 0 and z2 > 0
p = 8 · |z2| / (|z1| + |z2|)           from 0 to 8
n = min( trunc(p), 7 ),   t = p − n
```

Entry `8q + n` of `hue_pairs` names the two sectors on either side. `K` is their mixture, `(1 − t) · K_first + t · K_second`. The adjustment is therefore continuous around the hue circle.

The data file gives six numbers `k1 … k6` for each sector, and its matrix is `[[1, k5, k6], [0, k1, k2], [0, k3, k4]]`. The first column is always `(1, 0, 0)`, so a pixel without opponent coordinates passes unchanged.

### Mixing for the blend level

Each group has two banks of these numbers for its 32 sectors, `B` and `U`. The rules below apply to each of the six numbers. Level 0 uses `B` alone. Higher levels mix in more of `U`.

**Version 8**, levels 0 to 10:

```text
m = trunc(256 · (10 − level) / 10) / 256
K = m · B/256 + (1 − m) · U/2048
```

**Version 9**, levels 0 to 6, in whole numbers:

```text
w = trunc(2048 · (10 − level) / 10)
K = clamp( trunc( (B · w + round(U/8) · (2048 − w)) / 2048 ), −512, 511 ) / 256
```

Here `round` rounds halves away from zero.

## Greys

In four of the eight groups greys stay exactly grey and equally bright. In the others the rows of NX Studio's `L` do not sum exactly to 1, 0 and 0, and the module keeps them as they are:

| Group | Factors on red, green and blue of a grey | In CIELAB, for a white |
| --- | --- | --- |
| Z7, Z6, Z8, Zf | 1, 1, 1 | none |
| Z6III | 1.0043, 1.0043, 1.0043 | L* +0.17 |
| Z50, Z50II | 0.9960, 0.9942, 1.0026 | L* −0.19, a* +0.29, b* −0.48 |
| Z5 | 1.0002, 0.9985, 1.0070 | L* −0.02, a* +0.29, b* −0.48 |

These are the values at blend level 0. At higher levels the shift is a little smaller. It is the same at every exposure and too small to see in most pictures.

## Precision and execution

- **Nothing is clipped.** Negative values and values above one pass through. There is no tone curve, gamut mapping or normalization. A value that is not finite is an error, not a pixel to be repaired.
- **The fourth channel** is copied bit for bit.
- The calculation runs in 64-bit floating point. Only the result is rounded to darktable's 32-bit pixels. The C files are compiled without fast-math and without fused multiply-add, so the same input gives the same result on different computers up to the accuracy of the system's power function.
- It runs on the processor, on all threads. There is no OpenCL version, so darktable fetches the picture from the graphics card for this module and hands the next one back.
- The state for an image is prepared again only when the key, code or gate word changes, for example when you move the white-balance slider.
- C and Python agree within `2e-6 + 2e-6 · |value|` in every channel of every test image. The largest difference seen is 3 % of that.

## A worked example

The as-shot state is one of the recorded ones in [`nikon_states.json`](../tests/fixtures/README.md), from a Z 7II with automatic white balance: key (960, 600), code 17, gate word 161. The map gives level 0 and the gate raises it to 5. The last column shows what level 0 gives with the same matrix, to show what the level does.

| Camera RGB after white balance | As shot, level 5 | At level 0 |
| --- | --- | --- |
| 0.18, 0.18, 0.18 | 0.18000, 0.18000, 0.18000 | 0.18000, 0.18000, 0.18000 |
| 0.40, 0.12, 0.06 | 0.46707, 0.14493, 0.05464 | 0.45586, 0.15084, 0.05222 |
| 0.05, 0.10, 0.35 | 0.07473, 0.06196, 0.60739 | 0.08006, 0.05681, 0.65486 |
| 0.10, 0.25, 0.08 | 0.09669, 0.32845, 0.02845 | 0.10071, 0.33191, 0.02786 |

The operation is not linear in colour: the second and third colours add up to 0.45, 0.22, 0.41. At level 5 that mixture gives 0.54529, 0.18312, 0.61055, while the sum of the two results is 0.54179, 0.20688, 0.66203.

To repeat this:

```bash
cd tests
python3 - <<'PY'
from reference.scene import CaptureReference
gains = (960 / 512, 1.0, 600 / 512)
body = [16106, 16, 262, -13, 16469, -72, -35, 291, 16128]
image = CaptureReference(body, gains, {"rgb": gains, "auxiliary": 17, "gate": 161}, group="Z7")
print(image.blend, image.apply([[0.18, 0.18, 0.18], [0.40, 0.12, 0.06], [0.45, 0.22, 0.41]]))
PY
```
