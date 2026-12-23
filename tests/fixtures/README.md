# Test fixtures

Small files that the compact tests and `describe_operation.py` read. None holds a picture or a camera's serial number.

| File | Contents | Written by |
| --- | --- | --- |
| `scene_inputs.json` | Two synthetic camera matrices and their synthetic input colours | by hand and from the group's hue boundaries |
| `scene_golden_version8.json` | Expected results for the version-8 colour groups | `test_reference.py --write` |
| `scene_golden_version9.json` | Expected results for the version-9 colour groups | `test_reference.py --write` |
| `selector_boundaries.json` | Selector cases at the edges of its tables | fixed values |
| `nikon_states.json` | Blend levels that Nikon's own software chose | recorded, cannot be rewritten here |
| `chart_patches.json` | Average raw values of a colour chart in two public Z 7II photos, and the chart's published values | measured from DPReview's NEFs |
| `synthetic_z7ii_0802.nef` | A 4 KB constructed NEF header | constructed |

`test_core.py` and `check_windows_core.py` hold the C code to these files. Selectors and kernels must be equal, binary64 scene values must agree within 2e-12 (relative above 1), and the float RGBA path within `2e-6 + 2e-6·|reference|`. `test_reference.py` calculates both golden files again from the Python reference and compares.

## What can be repeated and what is only recorded

The goldens come from `reference/scene.py`, which reads the same data file as the C code but shares no code with it. Anyone can run it.

`nikon_states.json` is different. Its 50 states are results of Nikon's NX Studio 1.11.0, and the file says so. For each state it gives the colour group, the camera matrix, the white-balance key, code and gate word, and the blend level NX Studio used. The tests check that the module and the reference choose the same level. [How they were read](../../docs/COLOR_PIPELINE.md#where-this-comes-from) from NX Studio is not published in detail, so this part has to be taken as reported.

- `origin` says whether the state is the file as shot, the same file with another white balance requested, or a copy of the file with changed metadata.
- `manual_blend` is the level at the same key with the manual code 3. `manual_from` says whether that is NX Studio's own level or the reference's.
- `nef_sha256` identifies the sample files of the version-9 cameras, so that the checks on real files recognize them. The files are not included.

## The goldens

Both synthetic matrices are used by every group. The input colours cover signed and very bright values, black, neutral and both sides of the hue boundaries.

**Version 8** (Z7, Z6, Z50, Z5). For each matrix: the first white-balance key that gives each blend level from 0 to 6 with the manual code, then the level-0 key with code 17 and gate words that select through the gate table. The Z5 group's table reaches level 10. The cases at level 6 with the manual code and at level 10 have every input, the others the base inputs.

**Version 9** (Z8, Z6III, Zf, Z50II). For each group:

- `boundaries`: 147 selector cases on one recorded camera matrix. They are gate words on both sides of every threshold where the gate table changes level, the extremes, and every white-balance code.
- `zero_denominator`: a synthetic matrix whose projection cannot be divided. The module must refuse it, except with code 21, which needs no projection.
- `kernels`: the weight and the 32 integer kernels at levels 0 to 6.
- `bodies`: the two synthetic matrices as for version 8, and the recorded matrix at its two as-shot states, with extra inputs on the 32 hue seams. `rec2020_float32_input` holds the results for the same inputs rounded to binary32, which is what the float path receives.

The matrix product is formed as `P1 · matrix` first and then `(m0·v0 + m1·v1) + m2·v2`, in binary64 without fused multiply-add, as the C code does. One input nearly cancels, and a library product differs there by about 1e-18, which the 256/563 power raises to about 1e-8.

## The synthetic NEF

`synthetic_z7ii_0802.nef` is a little-endian TIFF with a Nikon MakerNote whose matrix, gains, gate word and keys are all invented. `test_metadata.py` tests every truncated prefix of it and many damaged copies. It also builds the version-9 files from it in memory: another model name, a 166-byte `0803` colour record and a white-balance text.
