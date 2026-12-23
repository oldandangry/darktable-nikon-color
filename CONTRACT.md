# The contract

This page states exactly what the Nikon option does to darktable 5.8.0: what it changes, what it accepts, what it guarantees and how it fails. It is for people who review, build on or change the code. The colour calculation is defined in [the colour specification](docs/COLOR_SPECIFICATION.md) and explained on [the colour pipeline page](docs/COLOR_PIPELINE.md), and [the user guide](docs/USER_GUIDE.md) says how to use it.

When the code and this page disagree, one of them is wrong. A change to anything stated here changes this page too.

- [What the output is](#what-the-output-is)
- [Changes to darktable](#changes-to-darktable)
- [Cameras](#cameras)
- [Parameters and saved edits](#parameters-and-saved-edits)
- [Turning it on](#turning-it-on)
- [White balance](#white-balance)
- [Reading the NEF](#reading-the-nef)
- [Processing](#processing)
- [Failure](#failure)
- [Its own profile](#its-own-profile)
- [The pair and its installers](#the-pair-and-its-installers)

## What the output is

Signed, scene-linear Rec.2020 with a D65 white point, calculated from the camera body's own matrix and Nikon's hue coefficients.

| Property | Holds? |
| --- | --- |
| Scales exactly with exposure | yes |
| Linear in colour (additive) | no |
| Keeps greys grey | yes in four colour groups, to a few thousandths in the others ([details](docs/COLOR_SPECIFICATION.md#greys)) |
| Equals a picture from NX Studio or the camera | no; Picture Controls are left out |
| Colorimetrically accurate | not established |

## Changes to darktable

The base is darktable 5.8.0, commit `f3d053079ad7634bb614d9fa5f51ea6f181600a2`. [`src/SOURCE_MANIFEST.json`](src/SOURCE_MANIFEST.json) pins it, its submodules and the files below by hash.

A patch, [`src/darktable-5.8.0.patch`](src/darktable-5.8.0.patch), changes nine files:

| Files | Change |
| --- | --- |
| `iop/colorin.c`, `iop/CMakeLists.txt` | the option in *input color profile* |
| `develop/pixelpipe_hb.c`, `develop/pixelpipe_hb.h`, `develop/develop.c` | a module can stop the pipe with an error ([Failure](#failure)) |
| `common/file_location.c`, `common/darktable.c`, `common/dbus.c` | this build's [own profile](#its-own-profile) |
| `tools/get_git_version_string.sh` | the version text, `5.8.0+nikon.1`: the number after `nikon.` is the module's release |

All are in darktable's `src/` except the last. Five files are added to `src/iop/`:

| Files | Contents |
| --- | --- |
| `nikon_scene.c`, `nikon_scene.h` | the blend level and the colour operation |
| `nikon_nef.c`, `nikon_nef.h` | the metadata reader |
| `nikon_scene_data.h` | the coefficients, generated from `src/data/nikon_scene.json` |

**With the option off, `colorin` gives the same output as in the unmodified darktable, bit for bit.**

## Cameras

The EXIF maker must be `NIKON CORPORATION` and the model one of these:

| Colour group | EXIF models |
| --- | --- |
| Z7 | `NIKON Z 7`, `NIKON Z 7_2` |
| Z6 | `NIKON Z 6`, `NIKON Z 6_2`, `NIKON D780` |
| Z50 | `NIKON Z 50`, `NIKON Z fc`, `NIKON Z 30` |
| Z5 | `NIKON Z 5` |
| Z8 | `NIKON Z 8`, `NIKON Z 9` |
| Z6III | `NIKON Z6_3` |
| Zf | `NIKON Z f`, `NIKON Z5_2`, `NIKON Z5_2C` |
| Z50II | `NIKON Z50_2` |

The first four groups use version 8 of Nikon's colour data and the other four version 9. Any other model is unsupported. [Validation](docs/VALIDATION.md) says which models were tested with files.

## Parameters and saved edits

- The parameters are those of darktable's version 8, followed by one boolean, `nikon_scene`: 1,052 bytes. The version number is **1009**, far from darktable's own numbers so that the two cannot be confused.
- **Older edits.** Versions 1 to 8 are converted by darktable's own code and then to 1009, with every value kept and Nikon off.
- **Unknown versions,** 9 to 1008, are refused and not guessed at. darktable then drops that step from the history with a message. A version above 1009 loads at the module's defaults, with Nikon off and a warning, as darktable does for any module.
- **Everything this build saves** is version 1009, also with Nikon off: histories, styles, presets and sidecar files. An unmodified darktable 5.8.0 cannot read that step. It loads `colorin` at its defaults and keeps the other modules' steps.
- **Edits written by other means.** `nikon_scene` can be set in a hand-written history or through `darktable-mcp`. That skips the preparation described next. Processing still refuses wrong profiles, but white balance and color calibration are then up to the author.

## Turning it on

The checkbox first checks, without changing anything, that

- the *white balance* and *color calibration* modules have the fields it needs;
- no enabled *color calibration* detects its illuminant from the picture, and each one has an illuminant and an adaptation that darktable 5.8.0 defines;
- the NEF can be read, and its as-shot gains give a valid key;
- darktable's own as-shot multipliers give the same key.

If a check fails, it logs a message and changes nothing. Otherwise it does the following as one undo step:

1. **White balance** is enabled and set to *as shot*, with `late_correction` off.
2. **Each enabled color calibration** is treated by what it does:
   - If it only adapts to the light, it is disabled, with its parameters unchanged. That is the case when its blending is off and every grading, normalization and gamut field equals its default byte for byte.
   - Any other instance, masked ones included, keeps everything but its illuminant, which becomes *same as pipeline (D50)*. Its adaptation space is kept. An instance whose illuminant was *as shot in camera* or *from the white balance module* stores CAT16, because that is what darktable used for it.
3. **Input color profile** is set to the standard matrix, linear Rec.2020 as working profile, no gamut clipping and no blue mapping, with Nikon on.

Disabled color calibrations are neither checked nor changed. While Nikon is on, the profile controls are greyed out. Turning it off changes only its own flag.

Loading a history, a style or an export job never repeats this. A style that carries only the flag does not set the other modules.

*Same as pipeline* is not quite nothing: darktable adapts from a D50 white calculated from its chromaticity to rounded D50 constants. That scales the channels of a graded instance by up to 0.06 %. An instance set to *none (bypass)*, or to the XYZ space, is not affected.

## White balance

- darktable's *white balance* module is the only source of white balance. The Nikon option reads the gains it applied and never applies any itself. Disabled white balance counts as gains of one.
- **As shot** means that the applied gains give the same [key](docs/COLOR_SPECIFICATION.md#the-blend-level) as the NEF's. In darktable 5.8 an *as shot* setting takes each image's own multipliers, so it can be copied between images.
- **Version-8 cameras.** The key comes from the applied gains. They must be finite and positive, and give a key from 1 to 32767 in both channels.
- **Version-9 cameras.** The key always comes from the NEF's as-shot gains, as in NX Studio. Changed, disabled or keyless white balance only switches the code to 3 and the gate word to 0. Applied gains that are not finite are an error.
- When key, code or gate word change, the state is prepared again before the next pixel is calculated, even if darktable did not commit the module's parameters again.
- darktable's late white-balance correction is skipped.

## Reading the NEF

The reader accepts only what it knows:

- a classic little-endian TIFF with a Nikon MakerNote of version 0211;
- a supported model;
- for version-8 cameras, a colour record (`0x0097`) of 3,316 bytes and version `0800`, `0801`, `0802` or `0228`. On the Z 7 and Z 6 a record whose first byte is zero is read as `0800`;
- for version-9 cameras, a colour record of 166 bytes and version `0803`;
- as-shot gains (`0x000C`) with positive values, rounded to 32-bit floating point as darktable stores them;
- the white-balance text (`0x0005`). On version-8 cameras a missing or unknown text gives code 3. On version-9 cameras it is unsupported.

Every offset and length is checked against the file. The camera's serial number and shutter count decrypt the record in memory and are neither kept nor written anywhere.

The file is read once for each image and pipe, when Nikon is first used on it, and never while pixels are calculated. If darktable has a *local copy* of the photo, that copy is read, as it is for the raw pixels; the original may then be offline. Without a copy the original file is needed.

## Processing

- **Input:** 32-bit float RGBA camera data after white balance and demosaic. **Output:** 32-bit float RGBA in linear Rec.2020. The fourth channel is copied bit for bit.
- **Arithmetic:** 64-bit, compiled with `-fno-fast-math -ffp-contract=off`.
- **Agreement:** each channel is within `2e-6 + 2e-6 · |reference|` of the [independent reference](tests/reference/scene.py).
- **Range:** no clipping, normalization, tone curve or gamut mapping.
- **Where:** on the processor, with OpenMP. The module reports that it has no OpenCL path while Nikon is on.
- **Tiles:** the operation looks at one pixel at a time, so tiles give the same result. darktable normally runs it untiled.
- **Memory:** the prepared state belongs to the pipe's piece and is not shared between pipes.

## Failure

The module never passes on camera RGB as if it were finished colour. It fails when

- the metadata is missing, damaged or unsupported;
- the profiles are not the ones that turning it on sets, a Lab input profile included;
- white balance gives no valid state;
- a buffer has an unexpected layout, or its size overflows;
- a pixel, or anything calculated from it, is not finite.

**What happens then.** The output is filled with zeros and the pipe stops with an error, a state the patch adds to darktable's own stop states. The core throws away the output and all later cached results. Nothing is shown or exported, and an export returns an error without writing a file. The darkroom keeps the last good picture and marks the module *Nikon scene processing failed*. There is no second attempt after such an error.

**How it recovers.** An error belongs to the request that caused it:

- An edit, a new image, a changed input or a forced reload starts a new run, also when it arrives while the failing run is still busy.
- Redrawing or zooming does not. Those would fail in the same way.
- An image whose saved edit fails on opening still counts as loaded, so an edit can repair it.
- A failing snapshot in history compare is rendered once for each view and not again and again.

**Limits.** The order of events between threads was tested on x86-64 only. A numerical failure that depends on the zoom needs an edit to clear.

## Its own profile

The changed core keeps this build's state apart, in every program that uses it: `darktable`, `darktable-cli`, `darktable-mcp` and the smaller tools.

- **Folders.** Configuration and cache default to `darktable-nikon` instead of `darktable`. `--configdir`, `--cachedir` and `--library` work as usual.
- **D-Bus name:** `org.darktable.nikon.service`. A picture opened in one darktable does not go to the other.
- **A new profile** starts with sidecar files off and without a password store. Both are ordinary preferences afterwards, and an existing profile is not changed.
- **Still shared:** your images and any sidecar files beside them, the `darktable` folder for user data (downloaded AI models, for example), a system password store if you choose one, the temporary folder, and on Windows the message log in `Documents\Darktable`.

## The pair and its installers

The module and the core library belong together and are only ever replaced as a pair. A changed `colorin` with an unmodified core, or the other way round, is unsupported. So is a pair in any darktable other than the one it was built for.

`tools/install.ps1` and `tools/install.sh` put a pair into a copy of a darktable and take it out again. They

- need a host manifest, which lists the programs and libraries by hash, and a qualification record for exactly that pair;
- check every file against the manifest before and after;
- keep a backup of the original pair outside the program folder;
- refuse unknown or mixed pairs, and change nothing but the pair.

They cannot tell whether the folder is a copy. Use them on a private copy, never on the darktable you work with.
