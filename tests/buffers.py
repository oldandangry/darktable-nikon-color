"""Removal of a run's full-frame image files once their last reader has passed.

Each harness passes only files whose last reader in the documented procedure
has passed and written its receipt; its --keep-buffers option skips the call,
and a failing check never reaches it. Receipts, logs, catalogs, parameter
blobs and kernel caches are not image files and are refused here.
"""
from __future__ import annotations

from pathlib import Path
import sys


IMAGE_SUFFIXES = {".pfm", ".f32", ".tif", ".exr", ".nef"}


def remove_spent(paths: list[Path]) -> None:
    """Delete these image files and report their count and size on stderr."""
    others = [path for path in paths if path.suffix.lower() not in IMAGE_SUFFIXES]
    if others:
        raise ValueError(f"refusing to remove files that are not image buffers: {others}")
    freed = 0
    for path in paths:
        freed += path.stat().st_size
        path.unlink()
    if paths:
        print(f"removed {len(paths)} spent image files, {freed / 1e9:.2f} GB; "
              "--keep-buffers keeps them", file=sys.stderr)
