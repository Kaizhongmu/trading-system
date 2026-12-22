"""Exact, offline method identities. These are not input or delivery authorizations."""
from __future__ import annotations

from pathlib import Path

from .core import canonical, check, decode, digest
from .desk_inputs import settings


def overlay():
    raw = (Path(__file__).resolve().parents[2] / "config/parameters/overlay-run01.json").read_bytes()
    check(digest(raw) == ("422effb43737a4e84747091b41a7ee82"
                          "9941679da6003bd1ec3c7e1ccd5be8a2"), "RUN_OVERLAY")
    return decode(raw)


def decision_ref(name):
    check(name in ("R01", "R02", "R04", "T07", "T08", "T09", "S22", "T14",
                   "T10", "T11", "T12", "T30", "D129", "T22", "S31"), "UNKNOWN_RULE")
    base, extra = settings(), overlay()
    check(base["version"] == extra["base"] and base["mode"] == extra["mode"] == "shadow"
          and base["production_signals"] is False and base["orders"] is False, "SHADOW_ONLY")
    return "sha256:" + digest(canonical([name, base, extra]))
