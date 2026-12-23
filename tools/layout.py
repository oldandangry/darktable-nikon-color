"""Where the tools and tests keep downloads, builds and results.

ROOT is the folder that holds src, tools and tests. WORK is .local in it,
unless the environment variable NIKON_COLOR_WORK names another folder.
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = Path(os.environ.get("NIKON_COLOR_WORK") or ROOT / ".local").resolve()
