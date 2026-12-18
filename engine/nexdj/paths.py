"""Where NexDJ keeps its data (analysis cache, projects, renders)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

# When running from source, keep data inside the repo (.data/, git-ignored).
_SOURCE_ROOT = Path(__file__).resolve().parents[2]


def data_dir() -> Path:
    base = os.environ.get("NEXDJ_DATA")
    if base:
        p = Path(base)
    elif not getattr(sys, "frozen", False):
        p = _SOURCE_ROOT / ".data"
    elif os.name == "nt":
        p = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "NexDJ Music"
    else:
        p = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "nexdj-music"
    p.mkdir(parents=True, exist_ok=True)
    return p
