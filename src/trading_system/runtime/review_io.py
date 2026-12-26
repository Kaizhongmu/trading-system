"""Read-only admission of independently examined evidence and execution tapes.

A flag inside the inbox never suffices to authorize a research day or recovery.
The designated reviewer places a separate content pin outside the inbox.
There is no production release or order permission.
"""
from __future__ import annotations

from collections import Counter
import os
import re

from ..core import canonical, check, decode, digest, instant


def reviewed_fill(record):
    """Partial or invalid shadow credentials are never legacy fill evidence."""
    return bool(
        {"opening_pin", "forecast_id", "issued_at", "minute_ref", "venue_scope"}.intersection(record)
    )


def executions(feed, symbol, at, *, reviewed=False):
    unique, conflicts = {}, set()
    from .signal_checks import review_cutoff

    for ready, row in feed.envelopes("execution", at):
        if reviewed_fill(row) != reviewed:
            continue
        if instant(ready) > review_cutoff(row["day"], instant(at)):
            continue
        if row.get("symbol") != symbol or row.get("instrument_id") != symbol:
            continue
        key = row["day"], row.get("slot")
        if type(key[1]) is not int or key[1] < 0 or not row.get("verified_ref"):
            continue
        if key in unique and unique[key] != row:
            conflicts.add(key)
        unique[key] = row
    return {k: v for k, v in unique.items() if k not in conflicts}


def continuous_execution(tape, issued, close, spans):
    """A six-minute target may end before the first executable exit."""
    if tape is None or not spans:
        return tape
    from ..fills import _first_pair
    from .restrictions import crosses

    try:
        times = [instant(point["at"]) for point in tape["points"]]
        pair, _ = _first_pair(times, issued, close)
        if pair and not crosses(spans, issued, times[pair[1]]):
            return tape
    except (KeyError, ValueError, TypeError, IndexError, AttributeError, OverflowError):
        pass
    return None


def _pin(book, row, at):
    """Check a separate reviewer record on first use. Journal its original digest."""
    key = digest(canonical(row))
    old = book.read("attestation", key)
    if old:
        return old if instant(old["seen"]) <= instant(at) else None
    folder = book.root.parent / "reviews"
    path = folder / (key + ".json")
    try:
        check(
            not folder.is_symlink()
            and not folder.stat().st_mode & 0o077
            and folder.stat().st_uid == os.getuid(),
            "REVIEW_DIRECTORY",
        )
        check(
            path.is_file()
            and not path.is_symlink()
            and path.stat().st_uid == os.getuid()
            and path.stat().st_nlink == 1
            and path.stat().st_size <= 8192,
            "REVIEW_RECORD",
        )
        raw = path.read_bytes()
        pin = decode(raw)
        check(
            pin["reviewer"] in ("professional_supervisor", "independent_qa")
            and pin["decision"] == "approved"
            and pin["receipt"] == key
            and pin["review_ref"] == row["review_ref"]
            and pin["purpose"] == row["purpose"]
            and instant(row["available_at"]) <= instant(pin["reviewed_at"]) <= instant(at)
            and path.stat().st_mtime <= instant(at).timestamp(),
            "UNREVIEWED",
        )
    except (ValueError, OSError, KeyError, TypeError, OverflowError):
        return None
    entry = dict(seen=at, receipt=key, source=digest(raw), review=pin)
    book.send("attestation", key, entry)
    return entry


def admitted(book, feed, at, settings, old_model):
    if book.mode != "local":
        return [], []
    from .signal_checks import review_cutoff

    rows = [
        r
        for ready, r in feed.envelopes("review_receipt", at)
        if r.get("purpose") == "recovery" or instant(ready) <= review_cutoff(r["day"], instant(at))
    ]
    candidates, recoveries = [], []
    refs = Counter(r["review_ref"] for r in rows)
    version = ((old_model or {}).get("shadow") or {}).get("version")
    for row in rows:
        if (
            row["symbol"] != settings["symbol"]
            or row.get("mode") != "local"
            or refs[row["review_ref"]] != 1
            or not row.get("review_ref")
            or row.get("purpose") not in ("shadow", "recovery")
        ):
            continue
        pin = _pin(book, row, at)
        if not pin:
            continue
        if row["purpose"] == "recovery":
            if (
                row.get("scope") in ("ALL", settings["symbol"])
                and re.fullmatch("[0-9a-f]{64}", str(row.get("incident")))
                and row.get("cause_resolved") is True
                and row.get("health_ref")
                and pin["review"].get("incident") == row["incident"]
            ):
                issue = book.read("incident", row["incident"])
                if issue and row.get("part", issue["part"]) == issue["part"]:
                    recoveries.append(dict(row, part=issue["part"]))
        elif version and row.get("candidate") == version and row.get("samples"):
            candidates.append(
                dict(row, verified=True, reviewed_at=pin["review"]["reviewed_at"], seen=pin["seen"])
            )
    groups = Counter(r["day"] for r in candidates)
    return [r for r in candidates if groups[r["day"]] == 1], recoveries
