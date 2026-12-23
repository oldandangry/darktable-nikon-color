# Tests

Commands run from the folder that holds `src/`, `tools/` and `tests/`. Build trees and hosts default to `.local/` there, or to the folder in `NIKON_COLOR_WORK` ([`tools/layout.py`](../tools/layout.py)). Checks that write a report want a new output folder and never write into the source.

They come in three steps, from a minute with a compiler to full-size images in darktable:

| You have | You can run |
| --- | --- |
| Python 3 with NumPy, and a C compiler | [the compact checks](#compact-checks) |
| and a NEF from a supported camera | [the file check](#your-own-nef) |
| and a darktable build with the module, and Pillow and rawpy | [the Linux](#darktable-on-linux) or [the Windows checks](#darktable-on-windows) |

## The reference

[`reference/`](reference) is a second implementation of the module's colour operation, in Python. It reads the same data file as the C code, [`src/data/nikon_scene.json`](../src/data/nikon_scene.json), and shares no code with it. `reference/nef.py` reads the camera matrix, white-balance code, gate word and gains from a NEF; `reference/scene.py` selects the blend level and calculates the colours. Every numerical check in this folder compares the module with it.

So a passing check says that the module does what the reference does. That the operation is Nikon's is a separate claim. For that, [`fixtures/nikon_states.json`](fixtures/README.md#what-can-be-repeated-and-what-is-only-recorded) records what Nikon's own software selected on real files, and the tests hold both implementations to it.

## Compact checks

```bash
python3 tools/generate_data.py --check
python3 tests/test_reference.py
python3 tests/test_core.py
python3 tests/test_metadata.py --sanitizers
python3 tests/test_tooling.py
```

- **`generate_data.py --check`**: the C header holds exactly what the data file says.
- **`test_reference.py`**: the reference gives the recorded blend levels, the selector boundaries and both golden files. `--write` writes the goldens again.
- **`test_core.py`** compiles the C helper with the module's flags and checks it against the goldens: every recorded state, the selector boundaries, the kernels, refusals, signed and very bright colours, both sides of every hue boundary, neutrals, scaling, and the float RGBA path with its fourth channel copied unchanged. It also checks which white balance the selector uses: a version-8 group follows the applied gains; a version-9 group keeps the as-shot key and uses the recorded code only while the applied gains give that key.
- **`test_metadata.py`** runs the NEF reader on a synthetic file: every truncated prefix, damaged and duplicate fields, 23 white-balance texts, and every supported and several refused camera models and versions. The Python reader must accept and refuse the same files. With `--sanitizers` it runs under the address and undefined-behaviour sanitizers.
- **`test_tooling.py`** runs the preparation, install and packaging tools on small synthetic folders. It also needs PowerShell for the Windows installer's case, and skips that case without it.

The fixtures and their limits are described in [fixtures/README.md](fixtures/README.md).

## The figures in the documents

```bash
python3 tests/describe_operation.py
python3 tests/describe_operation.py --draw <folder>
```

Calculates with the reference what each part of the operation does to a colour chart, and how far the module and darktable's matrix are from the chart's published values. The colour pipeline and validation pages quote these figures. `--draw` also makes the plots in `docs/images/` and needs Matplotlib.

## Your own NEF

```bash
python3 tests/check_nef_files.py --nef <file> [--nef <file> ...]
```

Reads any supported camera's NEF with the C reader and with the Python one, and compares what they found and the blend levels both select at four white balances. No darktable is needed. It writes nothing, and it does not show the camera's serial number.

## darktable on Linux

These need the build tree and a private darktable that holds the pair built in it. They use their own catalog, configuration and copies of the NEFs, and never your darktable's.

```bash
python3 tests/test_host_contract.py --build <build> --module <host>/lib/darktable/plugins/libcolorin.so
python3 tests/check_host.py --build <build> --module <host>/lib/darktable/plugins/libcolorin.so \
  --cli <host>/bin/darktable-cli --nef <file> --output <new-folder>
python3 tests/check_wb_images.py --build <build> --host <host> --nef <file> --as-shot-nef <file> \
  --output <new-folder>
python3 tests/check_version9_host.py --build <build> --host <host> --nef <version-9-file> \
  --v8-nef <version-8-file> --output <new-folder>
python3 tests/check_gui.py --build <build> --gui <host>/bin/darktable --nef <file> --output <new-folder>
python3 tests/check_profile.py --stock-host <stock-host> --nikon-host <host> --nef <file> \
  --output <new-folder>
```

- **`test_host_contract.py`** calls the module's own history migration and darktable's shutdown functions. Stock versions 1 to 8 load with Nikon off; versions the module never published are refused.
- **`check_host.py`** exports through a capture library loaded beside darktable. It checks the captured image, a failing `colorin` call, a Lab input profile, and edits saved by older and newer versions. A photo whose original is offline must export from darktable's local copy with the same pixels. A failure must stop the export and write no file. `--full-resolution --tiles --same-input-tiles` compares tiled with untiled processing of the same input. `--stock-original <stock libcolorin.so>` checks that with Nikon off the output equals that of stock darktable 5.8.0, bit for bit; build the stock module with the same compiler and options, since other options alone change a few bits. `--benchmark` times the module.
- **`check_wb_images.py`** exports each file at full size at several white balances and compares every pixel with the reference, within `2e-6 + 2e-6·|reference|`. The white balance is applied by darktable's own module, not afterwards.
- **`check_version9_host.py`** does the same for the version-9 cameras as shot, with changed gains, with a gain that gives no key and with white balance disabled. It also builds a second module with the Z 8 switched off (`NIKON_NEF_ADMIT_Z8=0`), which must refuse that camera, and checks that a version-8 file is unaffected.
- **`check_gui.py`** drives the real darkroom from inside: turning Nikon mode on and off, undo and redo, white-balance changes, saving and reopening, color calibration's instances, and recovery from errors, including edits that arrive while a pipe is failing. One session has only darktable's local copy of the photo. `--version9` runs the version-9 white-balance sequence instead, and `--refused` checks a camera the module refuses. `--liveness-only`, `--instances-only` and `--failures-only` each run one part. One part pauses darktable with a hardware watchpoint and needs `perf_event_paranoid` at 2 or lower; without it that part fails.
- **`check_profile.py`** starts a stock and a Nikon darktable as a user would, in disposable home folders. The Nikon build must keep to its own folder, `darktable-nikon`, leave the stock one untouched and write no sidecar files.

The GUI checks need a display.

## darktable on Windows

The scripts run in WSL and start native Windows programs. They need the build tree, its MSYS2 packages ([`tools/prepare_windows_sdk.py`](../tools/prepare_windows_sdk.py)) and private copies of the official darktable. Never point them at your installed darktable.

```bash
python3 tests/check_windows_core.py
python3 tests/check_windows_imports.py --host <official-host> --candidate-core <stage>/bin/libdarktable.dll \
  --candidate-colorin <stage>/lib/darktable/plugins/libcolorin.dll --strict --json-out <new-file>
python3 tests/check_windows.py --host <host> --build <build> --msys2-root <msys2> --nef <file> \
  --output <new-folder> --export-exr --as-shot
python3 tests/check_windows.py --host <host> --refusing-host <refusing-host> --build <build> \
  --msys2-root <msys2> --nef <version-9-file> --output <new-folder> --export-exr --version9
python3 tests/check_windows_gui.py --host <host> --official-host <official-host> --candidate-stage <stage> \
  --build <build> --msys2-root <msys2> --nef <file> --output <new-folder>
```

- **`check_windows_core.py`** builds the C helper with the Windows compiler and runs the goldens through it.
- **`check_windows_imports.py`** checks that every function the official darktable takes from its core library is in the replacement.
- **`check_windows.py`** loads the real module, checks its parameters, and exports each white balance to TIFF and OpenEXR while keeping `colorin`'s input and output. `--tiles` adds a tiled export. `--version9` and `--refused` are the counterparts of the Linux checks. `--refusing-host` holds a pair built from a copy of `src/` in which `NIKON_NEF_ADMIT_Z8` is 0.
- **`check_windows_gui.py`** drives the real darkroom, as on Linux, and with `--version9` the version-9 sequence. With `--local-copy` the original is taken away before Nikon is turned on, and an ordinary session's edit is reopened without it. A version-9 camera's NEF always needs `--version9`. It covers color calibration's instances less than the Linux check does.
- **`repeat_windows_gui.py`** repeats a GUI session many times and counts faults on exit, with stock darktable as the control.

The finished package has a check of its own, which runs with Windows' own Python and needs no build tree:

```powershell
python tests\check_windows_package.py --package darktable-5.8.0-nikon.1-win64.zip --stock-host <official-host> --nef <file> --output <new-folder>
```

Explorer unpacks the zip into a folder with a difficult name, and the package is started through its launcher, beside the official darktable and in either order. Each must keep its photos and settings to itself. Close every darktable before you run it.

Two further checks read what `check_windows.py` left. Run the pixel comparison first, once for each case:

```bash
python3 tests/compare_windows_pfm.py --input-pfm <case>/dump/<name>_colorin_cpu_in.pfm \
  --output-pfm <case>/dump/<name>_colorin_cpu_out.pfm --nef <file> --wb-q9 927 642 --report <case>/reference.json
python3 tests/check_windows_exports.py --evidence-dir <run> --report <new-file>
```

`compare_windows_pfm.py` compares every value with the reference; give the white balance the case used, or `--wb-disabled`. `check_windows_exports.py` decodes the exported files with other libraries and checks their size, orientation and that every value is finite. It needs OpenEXR's Python package.

darktable 5.8.0 clips its own debug images to 16-bit integers. `check_windows.py` therefore starts darktable through a small launcher that makes it write `colorin`'s values as floats. That changes only the running process, not the files of the host.

## Image files

A full-size run writes tens of gigabytes. Each check removes the images it was the last to need once it has passed and its report is written. Reports, logs and catalogs stay. A failing check removes nothing, and `--keep-buffers` keeps everything. The comparison tools remove images only when `--report` is given, since otherwise nothing would record the result.

## What the checks do not show

They compare the module with the reference and with recorded selections. They do not judge the look of an image, compare it with a camera JPEG, or cover a whole Picture Control. Each result holds for the darktable build, system and cameras it ran on.
