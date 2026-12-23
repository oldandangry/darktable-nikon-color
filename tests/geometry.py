"""The size a NEF must reach colorin and the exports at on the pinned host.

LibRaw, a decoder independent of darktable, gives the visible size and the
orientation; a quarter-turn flip (5 or 6) transposes the size, since
darktable orients the image before colorin. darktable 5.8.0 has two loaders
for these files. rawspeed crops some models beyond LibRaw's visible area: its
``cameras.xml`` gives the Z 9 ``<Crop x="0" y="0" width="-12" height="0"/>``,
so a Z 9 image is 12 columns narrower. The crop of every other
supported model is zero there. High-efficiency files, which rawspeed cannot
decode, come through darktable's own LibRaw at its visible size, uncropped. A
host that crops differently fails these checks' size comparison rather than
passing it.
"""
from __future__ import annotations

from pathlib import Path

import rawpy

QUARTER_TURNS = {0: False, 3: False, 5: True, 6: True}
# Columns and rows the pinned rawspeed removes beyond LibRaw's visible area, by EXIF model.
RAWSPEED_CROP = {"NIKON Z 9": (12, 0)}
# MakerNote NEFCompression values of high efficiency and high efficiency*.
HIGH_EFFICIENCY = (13, 14)


def expected_size(nef: Path, model: str, compression: int | None) -> tuple[list[int], dict]:
    """The oriented width and height, and how they were derived.

    model and compression are the ``model`` and ``nef_compression`` that
    ``reference.nef.read_nef`` gives."""
    with rawpy.imread(str(nef)) as raw:
        width, height, flip = raw.sizes.width, raw.sizes.height, raw.sizes.flip
    if flip not in QUARTER_TURNS:
        raise ValueError(f"{nef}: LibRaw flip {flip} is not a supported orientation")
    loader = "libraw" if compression in HIGH_EFFICIENCY else "rawspeed"
    crop = RAWSPEED_CROP.get(model, (0, 0)) if loader == "rawspeed" else (0, 0)
    cropped = [width - crop[0], height - crop[1]]
    expected = cropped[::-1] if QUARTER_TURNS[flip] else cropped
    return expected, {"libraw_visible_size": [width, height], "libraw_flip": flip, "model": model,
                      "nef_compression": compression, "loader": loader,
                      "host_crop": list(crop), "expected_size": expected,
                      "rawpy": rawpy.__version__, "libraw": ".".join(map(str, rawpy.libraw_version))}
