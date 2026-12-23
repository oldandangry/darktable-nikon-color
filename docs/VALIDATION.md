# Validation

This page says what was tested, what the results were, and what they do not show. The checks in darktable were run on release 1 of the module, which darktable shows as `5.8.0+nikon.1`. The pictures compared with NX Studio were exported with a build before it, whose Nikon step gives the same values bit for bit.

- [Three kinds of evidence](#three-kinds-of-evidence)
- [The calculation](#the-calculation)
- [Against NX Studio](#against-nx-studio)
- [Against measured colours](#against-measured-colours)
- [Inside darktable](#inside-darktable)
- [What has not been tested](#what-has-not-been-tested)
- [Repeat it yourself](#repeat-it-yourself)

## Three kinds of evidence

| Question | Answer | Can you check it? |
| --- | --- | --- |
| Does the module calculate what [the specification](COLOR_SPECIFICATION.md) says? | Yes, for every pixel of 105 full-size exports from ten camera models | **Yes**, with the code and tests here and your own NEFs |
| Is that NX Studio's colour? | The blend level matched NX Studio's in all 50 cases tried. With one camera's data, the colours matched our reconstruction of its calculation to a few hundredths of a ΔE00. On photos from ten cameras, the module follows the differences NX Studio shows between them | **Partly.** The results are given here, but not how we read values inside NX Studio. You can compare finished pictures yourself |
| Is it accurate, compared with the real colours? | Not established. In three of four tests darktable's own matrix was closer | **One of the two tests,** with the chart values and the script here |

The second row needs a comment. The colour data and rules were found by reverse engineering NX Studio and, for the Z 7II, by reading its disassembled firmware ([more about that](COLOR_PIPELINE.md#where-this-comes-from)). We publish the results and not the disassembly. So you can check that the module does what it says, but for the values read inside NX Studio you have to take our word.

**The comparison is with NX Studio, not with a camera.** Whether a camera makes its own JPEGs in the same way is not established.

## The calculation

The colour operation exists twice, in C for darktable and in Python for the tests. The two were written separately and share only the data file. That catches mistakes in the code. It would not catch a misunderstanding, since both come from this project and follow the same description.

**Compact tests.** They compare the two on 50 recorded camera states, on the edges of every table, and on several thousand colours for each group of cameras, negative and very bright ones included. The agreement is within 2 · 10⁻¹² in 64-bit arithmetic.

**Full-size exports.** darktable for Windows exported each file below at several white balances. The input and output of the Nikon step were saved, and every pixel was compared with the Python version:

| Camera | Files | Exports | Blend levels covered |
| --- | ---: | ---: | --- |
| Z 7II | 7 | 21 | 0, 1, 2, 5, 6 |
| Z 6II | 1 | 3 | 0, 2 |
| D780 | 1 | 3 | 0, 2 |
| Z 5 | 1 | 3 | 0, 1, 2 |
| Z 50 | 1 | 3 | 0, 1 |
| Z 8 | 6 | 24 | 0, 1, 4, 5, 6 |
| Z 9 | 3 | 12 | 0, 1, 4, 6 |
| Z f | 5 | 20 | 0, 1, 4, 6 |
| Z5 II | 2 | 8 | 1, 4, 6 |
| Z6III | 2 | 8 | 0, 1, 2 |
| **Total** | **29** | **105** | 3.8 billion pixels |

The allowed difference was `2e-6 + 2e-6 · |value|` in each channel, which is less than one step of a 16-bit file. **No pixel was outside it.** The largest difference was 3 % of the allowance. The same comparison on Linux, with 98 exports, gave the same result.

## Against NX Studio

The comparisons in this section were made with NX Studio 1.11.0.

**The blend level.** For 50 cases, NX Studio's own choice was recorded: 33 files as shot, 7 with another white balance requested, and 10 copies of files whose metadata was changed to reach rare cases. They cover twelve camera models. The module chooses the same level in all of them. The cases are in [`nikon_states.json`](../tests/fixtures/README.md), and the tests hold both versions of the calculation to them.

**The colours.** The finished pictures cannot be compared directly, because NX Studio always adds a Picture Control and the module never does. We therefore rebuilt NX Studio's colour calculation from its parts, with everything that belongs to a Picture Control set to no effect, and compared the module with that:

| Colours compared | Typical difference (median) | Largest |
| --- | ---: | ---: |
| Test colours of all hues, at two brightnesses and two white balances | 0.006 ΔE00 | 0.025 ΔE00 |
| 2,320 pixel values that NX Studio passed to its colour stage, from one Z 7II picture | 0.011 ΔE00 | 0.035 ΔE00 |

The colours were compared at equal lightness. A difference of 1 ΔE00 is roughly the smallest that can be seen side by side under good conditions.

What this does not cover:

- The reconstruction is ours. Its parts were checked against NX Studio while it ran, but it calculates without NX Studio's integer rounding, its local tone adjustment and its clipping.
- NX Studio can calculate colour in two variants, one built on sRGB and one on Adobe RGB. On pixel values from one real photo they differ by about 1 ΔE00 in the median, and for very saturated colours by up to 11. The module follows the Adobe RGB one, the default of NX Studio's rendering engine. Which one the application uses for a given file is not established.
- It was done with the Z 7II's data. For the other cameras the same operation runs with their own data; they are compared through finished pictures, next.
- It holds in the middle four stops of the brightness range, on a Z 7II at ISO 100 about 1.8 to 5.8 stops below the point where green clips. Near black and near white, NX Studio's colours change with brightness and the module's do not ([why](COLOR_PIPELINE.md#what-it-keeps-from-nikon-and-what-it-leaves-out)).
- Whether NX Studio shows a grey from a Z 50, Z50 II or Z 5 with the same [slight shift](COLOR_SPECIFICATION.md#greys) as the module was not checked.

**Finished pictures, ten cameras.** NX Studio's rendering engine developed 17 public test photos with its *Neutral* Picture Control, in the Adobe RGB variant. It was run by a program of ours, not by hand in the application. darktable exported the same files with this module and with its standard colour, which is its matrix and *color calibration*. *Exposure* and tone mapping were off. Each photo shows a ColorChecker. Its 18 colour patches were compared at equal luminance, with the white balance as shot. The averages, in ΔE00:

| Photos | Cameras | This module from *Neutral* | Standard darktable from *Neutral* |
| --- | --- | ---: | ---: |
| Studio scene, daylight | D780, Z 5, Z 50, Z 7II, Z 8, Z 9, Z f, Z5 II, Z6III | 2.3 to 2.4 | 2.0 to 3.4 |
| Studio scene, low light | Z 7II, Z 8, Z 9, Z f, Z5 II, Z6III | 2.2 to 2.5 | 2.9 to 3.8 |
| Still life | Z 6II, Z 7II | 2.3 | 2.3 to 2.4 |

The module is not meant to equal *Neutral*, which adds a look of its own. What matters here is that the distance is nearly the same on every camera, so that it belongs to the Picture Control and not to a camera. Two more figures show it:

- **Predicting a camera.** The look of *Neutral* was learned from eight of the daylight photos, as one colour step per patch, and added to the module's colours of the ninth. The result was on average 0.4 ΔE00 from NX Studio's picture, and 1.5 at most. With standard darktable colour it was 0.9 and 2.7.
- **Differences between cameras.** Two cameras differed on average by 1.0 ΔE00 in NX Studio's daylight pictures, by 0.8 with the module and by 1.4 with standard darktable. The two still-life photos show the same objects: there the Z 6II and Z 7II differed by 0.3 in NX Studio, by 0.2 with the module and by 1.8 with standard darktable.

So where two cameras still differ slightly with this module at equal brightness, they do so in Nikon's software too. The test cannot show an error in one camera's data that is much smaller than half a ΔE00. It does not cover the Z 6, Z 7, Z 30, Z fc, Z50 II and Z5IIC ([why](#what-has-not-been-tested)); the first four share their data with a camera that was compared, and so does the Z5IIC.

## Against measured colours

Is Nikon's colour closer to the real one? Two tests give a first answer. Both compare average differences in ΔE00, and smaller is closer. In both, the module and darktable's standard colour (its matrix with a CAT16 light adaptation) were calculated outside darktable, by the rules it uses.

| Test | Coloured patches | This module | darktable's matrix | Fitted matrix |
| --- | ---: | ---: | ---: | ---: |
| DPReview's chart, daylight | 18 | 3.45 | 3.73 | 1.84 |
| DPReview's chart, low light | 18 | 7.51 | 6.38 | 6.26 |
| Published study, three lights | 442 | 3.93 | 3.24 | 2.45 |
| The same study, simulated sensor | 295 | 2.99 | 2.79 | 0.96 |

- **DPReview's chart** is a ColorChecker in two studio photos, taken with a Z 7II. The reference is the maker's published values. [`tests/describe_operation.py`](../tests/describe_operation.py) repeats these two rows.
- **The study** is [Molada-Tebar and others, *Sensors* 2024](https://www.mdpi.com/1424-8220/24/6/1743). They photographed four charts with a Z 7II and measured the patches and the lights. The last row replaces their camera values with values simulated from estimated sensitivities. These two rows can't be repeated from here.
- **The fitted matrix** shows what one matrix can reach. For each patch or chart it was fitted to the others.

What this says:

- **It does not make colours more accurate.** In three of the four rows darktable's matrix is closer. The module is closer only in DPReview's daylight.
- **Saturation is the clear difference.** On DPReview's chart the module gives 1.25 to 1.28 times the chroma of darktable's matrix. In daylight the matrix reaches about 80 % of the chart's chroma, and the module about 105 %. In the study it is about 90 % and 115 %.
- **Hues.** On DPReview's chart, the blue patches differ by 5 to 8 degrees between the two.

For comparison, NX Studio's own *Neutral* Picture Control comes closer to DPReview's chart than either. In daylight and at equal luminance its average is 2.0 ΔE00, against 2.5 for the module, 3.3 for darktable's matrix and 1.6 for the fitted one.

On the nine daylight photos of the comparison above, each measured against the published values of its own chart at equal luminance, the averages were 1.7 to 2.1 for *Neutral*, 2.2 to 2.7 for the module and 2.0 to 3.4 for standard darktable. The module varies less from camera to camera, but it is not closer to the chart on all of them.

Take all of these as estimates. DPReview's rows show one chart, and its age, the light's spectrum and stray light were not measured. In low light even a fitted matrix is far off, so that row says more about the light than about the methods. The study used another camera body and lens, and we took its camera values as published, although some do not fit its own spectra.

## Inside darktable

These checks ran on darktable 5.8.0, with the module built from this source. On Windows, the official darktable package was used with only the two changed files replaced.

| Check | Result | Windows | Linux |
| --- | --- | :-: | :-: |
| With Nikon off, the module gives the same pixels as unmodified darktable, bit for bit | pass | | ✓ |
| With Nikon off, exports equal those of a build that refuses the camera | pass | ✓ | ✓ |
| Edits saved by unmodified darktable, versions 1 to 8, load with Nikon off | pass | | ✓ |
| Unmodified darktable 5.8.0 opens an edit made here as if the Nikon step were not in it | pass | ✓ | |
| Splitting the picture into tiles does not change it | pass | ✓ | ✓ |
| A picture that cannot be calculated stops the export, and no file is written | pass | ✓ | ✓ |
| Turning Nikon on and off, undo, redo, white-balance changes, saving and reopening, and recovery after an error, in the real darkroom | pass | ✓ | ✓ |
| With the original file offline, darktable's local copy gives the same pixels in an export, and Nikon can be turned on and edited in the darkroom | pass | ✓ | ✓ |
| Every case of an existing color calibration | pass | | ✓ |
| Edits that arrive while a picture is failing are not lost | pass | | ✓ |
| Its own settings folder: a standard darktable's files stay unchanged, and both run side by side | pass | ✓ | ✓ |
| All 175 program files that use darktable's core find what they need in the changed one | pass | ✓ | |
| 210 exported TIFF and OpenEXR files open in other software | pass | ✓ | |
| With a graphics card (an NVIDIA RTX 4080), a full-size export from a Z 7II differs by less than 0.000003 from one made without it, on a scale from 0 to 1 | pass | | ✓ |
| The release's zip: unpacked by Explorer into a folder with spaces and foreign letters, started with its launcher, and started again after the folder was renamed | pass | ✓ | |

**The build itself.** Building the Windows files twice, in different folders, gives the same two files byte for byte. You can therefore check a release by building it ([how](BUILDING.md#check-a-release)).

## What has not been tested

- **Cameras:** the Z 6, Z 7, Z 30 and Z fc, for lack of a file. The Z50 II and Z5IIC only outside darktable, because darktable 5.8.0 does not open the files we have. High-efficiency files from the Z 8 and Z 9.
- **On Windows:** the rows above without a tick. The others were run only on the computer the release was built on. On one other Windows computer it was tried by hand, without problems: started from the downloaded zip, a picture exported with the Nikon option on, and the edit still there after a restart.
- **Graphics cards** beyond that one export. The other checks ran with OpenCL switched off on Linux. AMD and Intel cards, and what happens when the card reports an error, are untested.
- **On Linux:** systems other than Ubuntu 24.04 and Arch Linux. On Arch, one Z 7II file was tested.
- **On macOS:** photos and the darkroom. GitHub built this version on an Apple Silicon Mac with macOS 15. There it starts and exports a small test picture, and the [compact checks](../tests/README.md#compact-checks) pass. Intel Macs were not tried.
- **Windows on ARM.**
- **Speed** in this version.
- **The camera's own JPEGs.** All comparisons are with NX Studio.
- **Noisy photos.** How noise shifts colours ([why it does](COLOR_PIPELINE.md#properties-and-what-follows-from-them)) was calculated, not measured on photos.
- **Looks.** Nobody has judged a set of pictures side by side in a controlled way.
- **Accuracy** with a chart and a light that were measured for the purpose.

## Repeat it yourself

[The test guide](../tests/README.md) has every command, in three steps: from a minute with a compiler, through a check on your own NEF, to full-size exports.

**The chart figures and the plots** come from `python3 tests/describe_operation.py`, which needs only NumPy (`--draw` also needs Matplotlib).

**Your own comparison with NX Studio** needs no tools of ours. Photograph a colour chart in even light. In NX Studio, set the Picture Control to *Neutral*, leave white balance as shot and save a 16-bit TIFF. In darktable, export the same NEF with the Nikon option on, white balance as shot, and *exposure* and the tone mapper off. Compare the chart's patches at equal luminance, each picture in its own colour profile. Expect about 2 to 2.5 ΔE00, because *Neutral* adds a look of its own. The better test is two cameras on the same scene: the differences between them should be nearly the same in both programs. We haven't done this by hand ourselves; our own comparison drove NX Studio's engine directly.

The sample NEFs are not included, because most are not ours to publish. The version-9 ones are named by their SHA-256 in `nikon_states.json`.
