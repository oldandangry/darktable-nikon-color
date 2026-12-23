# Engineering rules

For people who change this code. [The contract](CONTRACT.md) says what the module does, and these rules say how to change it without breaking that. [Building](docs/BUILDING.md) and [Tests](tests/README.md) have the commands.

## Where things live

| Folder | Contents |
| --- | --- |
| `src/` | The module: five C files and headers, the coefficients in `data/nikon_scene.json`, the patch for darktable, and the manifest that pins them all |
| `tools/` | Preparing the source, building, the Windows development files, installing a pair, making the Windows package |
| `package/` | What the Windows package holds besides darktable's files and the pair |
| `tests/` | The independent reference, the fixtures and every check |
| `hosts/` | What a release was tested on, by hash, with the results |
| `docs/` | The user guide and the technical pages |

**One source.** `src/` is the only place where the module is edited. The darktable checkout that `prepare.py` fills is a build input. A fix made there has to come back into `src/`, or it is lost.

`src/nikon_scene_data.h` is generated. Change the JSON file and run `tools/generate_data.py`.

After a change in `src/`, update the hashes in `SOURCE_MANIFEST.json`. `prepare.py` refuses files that do not match it.

Keep builds, test runs and your own darktable apart. Tests get copies of NEFs and a catalog of their own.

## What must not change by accident

Each of these needs a deliberate decision, a change to the contract and new evidence:

- the colour operation, its coefficients, and the integer rounding of the blend level;
- the parameter layout and the version number 1009. Saved edits depend on them, so a new layout needs a new version and a conversion;
- the result with Nikon off, which equals unmodified darktable bit for bit;
- the refusal to pass on a picture that could not be calculated;
- the separate profile;
- the tolerance of the tests.

Keep such a change apart from renaming and cleaning up, so that a reviewer can see it.

## Style

- **Follow darktable:** two spaces, braces on their own lines, `snake_case`, and American spelling in code and on screen. These documents use British spelling.
- **Names** say what a thing is where it is used: `row_bytes`, `as_shot_rgb`. Single letters such as `M`, `L` and `K` are fine next to the formulas they come from. Functions shared between files start with `nikon_scene_` or `nikon_nef_`.
- A name must not promise more than the code does. Call something *valid* or *prepared* only if it is.
- **Comments** explain why, or a fact that the code cannot show.
- **Keep it plain.** Write no layer, option or cache without a present use. Split a file when its parts have different jobs, not because it is long.
- Fix a compiler warning at its cause.

## Design

- **One place for each decision.** User settings live in the module's parameters. The state for an image is prepared once and then only read. The pixel loop makes no choices.
- **`nikon_scene.c` and `nikon_nef.c` know nothing of darktable.** That is why they can be tested in seconds. Keep it so.
- **Check input where it enters:** file data in the reader, gains and matrices at preparation, buffers at the start of `process`. Later code can rely on it. Check again only where something new can go wrong, as each pixel's result can.
- **Return a status, not a text.** The code that talks to darktable turns it into a message.
- **Never publish a mixture.** One bad pixel, or one failed tile, fails the whole picture.
- **In the pixel loop:** no files, no logging, no allocation.
- **Memory** has one owner and one place where it is freed, also when preparation fails half-way.
- **Speed:** measure first. Single precision, look-up tables, fused arithmetic or a faster power function change the numbers, so each needs its own error bound and tests. The same goes for an OpenCL version, which would also need tests on real devices.

## Tests

Run the smallest check that covers your change while you work, and the larger ones before you call it finished.

| You changed | Run |
| --- | --- |
| Documents | links, and the facts against the code |
| `nikon_scene.c` or the coefficients | the compact checks, then full-size exports |
| `nikon_nef.c` | the metadata test with sanitizers, then the file check on real NEFs |
| `colorin.c` | the host checks and the darkroom checks |
| `pixelpipe_hb.c`, `develop.c` | the darkroom checks, all parts |
| The profile | `check_profile.py`, and on Windows `check_windows_package.py` |
| Anything in a Windows release | every Windows check, on a copy of the official package |

- **Expected results must not come from the code under test.** They come from the Python reference or from recorded values. Don't write new golden files, or widen a tolerance, to make a test pass.
- A result holds for the system, build and cameras it ran on. Say which, and say what was not run.
- **A test must be able to fail.** When you add one, break the code once and see it fail.

## Moving to another darktable version

Each darktable version needs its own port. The module and the core library share internal structures, and those depend on the version and on the build options.

1. Update the commit and the submodules in `SOURCE_MANIFEST.json`, and carry the patch over by hand. Read what changed upstream in the nine files, and set the version text in `tools/get_git_version_string.sh`.
2. Look for changes in white balance, color calibration, history loading and the pipe's stop states. Those are the parts this module relies on.
3. For Windows, find the exact development files the official package was built with, and update `tools/windows-sdk.lock.json`. The core must have the same options switched on as the official one, or other modules will crash.
4. Run every check again. Results from an earlier version do not carry over.

## Sending a change

- Say what is different for the user or for the output, which checks you ran and on what, and what you did not run.
- Keep a pull request to one subject.
- Don't attach NEFs that you do not own or do not want to publish. They contain the camera's serial number.
- **A new camera** needs at least one original NEF from it, its colour data in `nikon_scene.json`, and recorded blend levels. Open an issue first. [The colour pipeline](docs/COLOR_PIPELINE.md#where-this-comes-from) says where the data come from and what we don't share.
