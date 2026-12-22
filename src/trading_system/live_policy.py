"""Pinned LIVE-01 shadow settings. Keep archived RUN-01 research settings intact."""
from pathlib import Path

from .core import check, decode, digest


def live_settings():
    path = Path(__file__).resolve().parents[2] / "config/parameters/live-01.json"
    check(path.is_file() and not path.is_symlink(), "LIVE_PARAMETERS")
    raw = path.read_bytes()
    check(digest(raw) == ("e14c22fd26a5f0bf5338e624cb3d0322"
                          "6aef9c917c309c223876a04ffec93b5e"), "LIVE_PARAMETERS")
    return decode(raw)
