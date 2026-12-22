"""A private receipt chain for source runs, preregistrations and usage.

No control record is a forecast or a business message. Digest anchors must be
retained independently by the caller. They are not proof of source authorship.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import timedelta
import fcntl
import os
from pathlib import Path
import re
from uuid import uuid4

from .core import ET, canonical, check, decode, digest, instant
from .live_policy import live_settings
from .shadow_exchange import private_dir, private_read, store_new, timestamp


_VERSION = "LIVE-01/local-receipts/1"
_KINDS = frozenset({"daily_plan", "daily_anchor", "daily_outcome", "daily_gap",
                    "source_run", "news_run", "rehearsal", "safety", "checkpoint",
                    "registration", "accounting", "defect", "call_start", "call_finish",
                    "call_gap", "meter_note", "backup_audit", "minute_gap", "close_receipt"})
_HEADER = "identity.json"


def _pin(x):
    return digest(canonical(x))


def _name(seq):
    return f"{seq:09d}.json"


def _sync(root):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def create(root: Path):
    """Create once. No implicit reset or adoption of a nonempty directory."""
    private_dir(root.parent)
    private_dir(root, create=True)
    genesis = dict(schema=_VERSION, id=uuid4().hex, opened_at=timestamp())
    pin = store_new(root / _HEADER, canonical(genesis))
    _sync(root)
    _sync(root.parent)
    return dict(count=0, head=pin)


@contextmanager
def _locked(root, exclusive):
    private_dir(root)
    header = root / _HEADER
    raw = private_read(header)
    fd = os.open(header, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        check(os.path.samestat(os.fstat(fd), header.lstat()) and private_read(header) == raw,
              "BOOK_IDENTITY")
        stamp = decode(raw)
        check(stamp["schema"] == _VERSION and re.fullmatch("[a-f0-9]{32}", stamp["id"])
              and canonical(stamp) == raw, "BOOK_HEADER")
        yield digest(raw), instant(stamp["opened_at"])
    finally:
        os.close(fd)


def _read(root, genesis, created, anchor):
    now = instant(timestamp())
    check(created <= now, "BOOK_CLOCK")
    files = sorted(p.name for p in root.iterdir() if p.name != _HEADER)
    count = len(files)
    check(type(anchor) is dict and type(anchor.get("count")) is int
          and anchor["count"] == count and set(anchor) == {"count", "head"}, "BOOK_COUNT")
    previous, stamp = genesis, created
    known, rows = set(), []
    for i, name in enumerate(files, 1):
        check(name == _name(i), "BOOK_SEQUENCE")
        raw = private_read(root / name)
        row = decode(raw)
        check(canonical(row) == raw and set(row) == {"seq", "previous", "recorded_at",
              "kind", "key", "data"} and type(row["seq"]) is int and row["seq"] == i
              and row["previous"] == previous and row["kind"] in _KINDS
              and type(row["data"]) is dict and type(row["key"]) is str
              and re.fullmatch("[a-f0-9]{64}", row["key"]), "BOOK_CHAIN")
        stamp2 = instant(row["recorded_at"])
        check(stamp <= stamp2 <= now, "BOOK_CLOCK")
        check(row["key"] not in known, "BOOK_DUPLICATE")
        known.add(row["key"])
        rows.append(row)
        previous, stamp = digest(raw), stamp2
    check(previous == anchor["head"], "BOOK_HEAD")
    return rows


def read(root, *, anchor):
    with _locked(root, False) as identity:
        return _read(root, *identity, anchor)


def append(root, *, anchor, kind, identity, data, before=None, not_before=None):
    """Serialize the writer, validate its *previous* external anchor and append one receipt."""
    check(kind in _KINDS and type(identity) is str and identity.strip()
          and type(data) is dict and data, "BOOK_INPUT")
    key = _pin([kind, identity])
    with _locked(root, True) as start:
        rows = _read(root, *start, anchor)
        check(not any(row["key"] == key for row in rows), "BOOK_DUPLICATE")
        stamp = timestamp()
        check(instant(stamp) >= (instant(rows[-1]["recorded_at"]) if rows else start[1]),
              "BOOK_CLOCK")
        check(not_before is None or instant(stamp) >= instant(not_before), "BOOK_EARLY")
        check(before is None or instant(stamp) < instant(before), "BOOK_LATE")
        seq = len(rows) + 1
        row = dict(seq=seq, recorded_at=stamp, kind=kind, key=key, data=data,
                   previous=anchor["head"])
        raw = canonical(row)
        check(decode(raw) == row, "BOOK_JSON")
        pin = store_new(root / _name(seq), raw)
        _sync(root)
        return dict(count=seq, head=pin)


def backup_scope(root, *, anchor):
    """A prospective rolling backup manifest. Never modifies a live or archived file."""
    items = read(root, anchor=anchor)
    rules = live_settings()["R03"]
    now = timestamp()
    today = instant(now).astimezone(ET).date()
    first = today - timedelta(days=rules["backup_rolling_days"] - 1)
    # Each retained snapshot must include the whole chain, not just recent rows.
    return dict(as_of=now, retention=rules, snapshot_first_keep=first.isoformat(),
                last_day=today.isoformat(), anchor=anchor,
                manifest=digest(canonical([anchor, [_pin(row) for row in items]])),
                required_independent_copies=rules["independent_copies"],
                status="INDEPENDENT_COPY_UNVERIFIED")
