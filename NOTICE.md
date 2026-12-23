# Notices

## Unofficial

This is an independent project. Nikon Corporation and the darktable project did not make it, have not checked it and do not support it.

*Nikon*, *Z*, *NX Studio*, *Picture Control* and *Active D-Lighting* are names or trademarks of Nikon Corporation. They are used here only to say which cameras and which software are meant.

This package is a changed version of darktable. Please report problems with it [here](README.md#reporting-a-problem), and not to the darktable project.

## Licence

Copyright © 2026 oldandangry, for the parts written for this project.

This program is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version. It is distributed in the hope that it will be useful, but **without any warranty**; without even the implied warranty of merchantability or fitness for a particular purpose. The full text is in [LICENSE](LICENSE).

The built package contains software by others under their own licences. They come with darktable's official package and are unchanged, except for the two files named under [What was changed](#what-was-changed). [THIRD-PARTY.txt](package/THIRD-PARTY.txt) lists them, with their licences and where to find their source.

The two photos in `docs/images/`, `nikon-off.jpg` and `nikon-on.jpg`, are also © 2026 oldandangry, and are not under this licence. They may be shown together with this project, but not used elsewhere without permission.

## Work by others

- **[darktable](https://www.darktable.org/)** 5.8.0, © 2009–2026 the darktable developers, GPL version 3 or later. The patch in `src/` changes its files, and the built package is darktable with these changes.
- **[ExifTool](https://exiftool.org/)** by Phil Harvey, under the Artistic License or the GPL. The two tables that decrypt Nikon's colour record, in `src/nikon_nef.c` and `tests/reference/nef.py`, are from `Nikon.pm` of version 12.76. The NEF tags that the module reads are documented there as well.
- **DPReview**'s studio test photos were used for testing. They are not included. `tests/fixtures/chart_patches.json` holds average values of a colour chart in two of them.
- **[raw.pixls.us](https://raw.pixls.us/)**, the public raw sample archive, provided further test files. They are not included.

## Where the colour data come from

`src/data/nikon_scene.json` holds matrices, hue coefficients and small tables: the numbers that describe how Nikon's NX Studio 1.11.0 treats the colours of each supported camera. They were found by reverse engineering that software. The conversion to linear Rec.2020 and the scaling with exposure were added by this project.

The research also used the firmware of three cameras. The Z 7II's was disassembled and read, and compared in places with the Z 7's and the Z 6II's. Some of the same numbers occur in the Z 7II's and the Z 7's. No camera's firmware was changed.

No firmware and no program code of Nikon's is included here, in any form, and the disassembly is not published. Our understanding of the firmware has not been thoroughly validated, and misunderstandings about how it works could have consequences. We also want to stay clear of the legal questions that sharing such details could raise. [The colour pipeline](docs/COLOR_PIPELINE.md#where-this-comes-from) says what was found at a conceptual level.

The project claims no rights in these numbers beyond its own work in selecting, arranging and testing them.

## What was changed

In the Windows package, two files differ from the official darktable 5.8.0:

- `bin/libdarktable.dll`
- `lib/darktable/plugins/libcolorin.dll`

Added are:

- `darktable-nikon.cmd`, which starts it;
- `README.txt`, `NOTICE.txt` (this text) and `THIRD-PARTY.txt`, the list of the libraries in the package;
- the theme `share/darktable/themes/grey-orange.css`.

Left out is `bin/.debug/libdarktable.dll.dbg`, debug information that fits only the official `libdarktable.dll`. Everything else is the official file, byte for byte.

The source of the two changed files is this repository together with darktable's own at commit `f3d053079ad7634bb614d9fa5f51ea6f181600a2`, and [Building](docs/BUILDING.md) says how to make them. The release page also has darktable's source with these changes in it, as one archive.
