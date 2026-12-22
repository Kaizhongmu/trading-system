"""Independent custody of a single sealed, offline holdout and its prior receipts."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re

from .core import canonical, check, decode, digest, instant
from .shadow_exchange import private_dir, private_read, store_new, timestamp

_VERSION = "HIST-01-CUSTODY-1"
_STABLE = ("sha256", "receipt_id", "symbol_id", "bars", "first_session",
           "latest_session", "observed_at", "stored_at", "available_at", "request_seconds")


def _key(path):
    path = private_dir(path)
    st = path.stat()
    return dict(location=digest(os.fsencode(path)), device=st.st_dev, inode=st.st_ino)


def _dirs(folder, witness):
    check(folder != witness, "HOLDOUT_INDEPENDENT_DIRECTORY")
    return dict(folder=_key(folder), witness=_key(witness))


def _valid(pin):
    return type(pin) is str and re.fullmatch(r"[0-9a-f]{64}", pin)


def _record(folder, seal, pin, scored):
    check(_valid(seal) and _valid(pin) and type(scored) is bool, "HOLDOUT_CUSTODY_PIN")
    return folder / (seal + "-" + ("score" if scored else pin) + ".json")


def _journal(witness, seal, n):
    check(_valid(seal) and type(n) is int and n >= 0, "HOLDOUT_CUSTODY_INDEX")
    return witness / (seal + f"-{n:09d}.custody")


def _link(folder, witness, seal, previous, entries):
    obj = dict(version=_VERSION, seal=seal, locations=_dirs(folder, witness),
               previous=previous, entries=entries, stored_at=timestamp())
    return store_new(_journal(witness, seal, len(entries)), canonical(obj))


def _inventory(folder, seal):
    return {p.name for p in folder.iterdir() if p.name.startswith(seal+"-")}


def _entry(folder, seal, pin, scored):
    path = _record(folder, seal, pin, scored)
    obj = decode(private_read(path, pin))
    check(obj["seal_sha256"] == seal and scored == (obj["metrics"] is not None)
          and obj["eligible"] is False and obj["day_credit"] == 0, "HOLDOUT_PREVIOUS")
    return dict(pin=pin, scored=scored, at=obj["checked_as_of"]), obj


def establish(folder: Path, witness: Path, seal: str, *, verified_gap=None):
    """One-time custody ceremony. Independent reviewer keeps the returned pin.

    An already witnessed first pre-maturity gap can be adopted, never a score.
    This does not establish authenticity or authorize a new frozen question.
    """
    check(_valid(seal), "HOLDOUT_CUSTODY_PIN")
    _dirs(folder, witness)
    check(not any(witness.glob(seal+"-*.custody")), "HOLDOUT_ALREADY_BOUND")
    entries, expected = [], set()
    if verified_gap is not None:
        meta, obj = _entry(folder, seal, verified_gap, False)
        check(obj["status"] == "GAP" and obj["observations"] == 0
              and instant(meta["at"]) < instant(obj["audit"]["close_at"][obj["target"]]),
              "HOLDOUT_SEED")
        entries.append(meta)
        expected.add(_record(folder, seal, verified_gap, False).name)
    check(_inventory(folder, seal) == expected, "HOLDOUT_SEED_FILES")
    return _link(folder, witness, seal, None, entries)


def _check_history(witness, index):
    """Cumulative rows protect the results. Also require the entire witness chain."""
    latest = index
    while latest["previous"] is not None:
        n = len(latest["entries"])
        prior_pin = latest["previous"]
        check(n > 0 and _valid(prior_pin), "HOLDOUT_CHAIN")
        prior = decode(private_read(_journal(witness, latest["seal"], n-1), prior_pin))
        check(prior["version"] == _VERSION and prior["seal"] == index["seal"]
              and prior["locations"] == index["locations"]
              and canonical(prior["entries"]) == canonical(latest["entries"][:-1])
              and instant(prior["stored_at"]) <= instant(latest["entries"][-1]["at"])
              <= instant(latest["stored_at"]), "HOLDOUT_CHAIN")
        latest = prior
    first = latest["entries"]
    check(not first or (len(first) == 1 and first[0]["scored"] is False), "HOLDOUT_GENESIS")


def _load(folder, witness, seal, pin, *, current):
    check(_valid(seal) and _valid(pin), "HOLDOUT_CUSTODY_PIN")
    files = sorted(witness.glob(seal+"-*.custody"))
    if current:
        files = files[-1:]
    found = next((path for path in reversed(files)
                  if digest(private_read(path)) == pin), None)
    check(found is not None, "HOLDOUT_CUSTODY_HEAD")
    index = decode(private_read(found, pin))
    entries = index["entries"]
    check(index["version"] == _VERSION and index["seal"] == seal
          and found == _journal(witness, seal, len(entries)), "HOLDOUT_CUSTODY_INDEX")
    _check_history(witness, index)
    if current:
        check(index["locations"] == _dirs(folder, witness), "HOLDOUT_WRITE_LOCATION")
    expected, previous = set(), []
    for meta in entries:
        rebuilt, obj = _entry(folder, seal, meta["pin"], meta["scored"])
        check(canonical(rebuilt) == canonical(meta)
              and instant(meta["at"]) <= instant(index["stored_at"]), "HOLDOUT_PRIOR_TIME")
        expected.add(_record(folder, seal, meta["pin"], meta["scored"]).name)
        previous.append(obj)
    check(len(expected) == len(entries), "HOLDOUT_REPEATED_ENTRY")
    if current:
        check(_inventory(folder, seal) == expected, "HOLDOUT_UNREGISTERED_OUTPUT")
    return index, previous


@contextmanager
def locked(folder, witness, seal, pin):
    """Exclusive writer. A crash leaving an unregistered result blocks further writes."""
    private_dir(witness)
    fd = os.open(witness, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield _load(folder, witness, seal, pin, current=True)
    finally:
        os.close(fd)


def archive(folder, witness, current_pin, index, obj):
    """Called inside locked. The first scored output has exactly one name."""
    seal = index["seal"]
    check(index["locations"] == _dirs(folder, witness)
          and obj["seal_sha256"] == seal and obj["custody_pin"] == current_pin
          and instant(index["stored_at"]) <= instant(obj["checked_as_of"]),
          "HOLDOUT_REGISTER")
    scored = obj["metrics"] is not None
    check(not scored or not any(e["scored"] for e in index["entries"]), "HOLDOUT_ALREADY_SCORED")
    raw = canonical(obj)
    output = store_new(_record(folder, seal, digest(raw), scored), raw)
    entry, _ = _entry(folder, seal, output, scored)
    new_pin = _link(folder, witness, seal, current_pin, index["entries"]+[entry])
    _load(folder, witness, seal, new_pin, current=True)
    return output, new_pin


def known_receipts(pair, live_rows, previous):
    """All authenticated, relevant versions seen by this cutoff must still be present."""
    at = instant(pair["as_of"])
    required = {s: [] for s in pair["rows"]}
    for row in live_rows:
        if row["kind"] != "close_receipt" or instant(row["recorded_at"]) > at:
            continue
        for s, item in row["data"]["audit"]["rows"].items():
            if s in required:
                required[s].extend(x for x in (item["previous"], item["receipt"]) if x)
    for prior in previous:
        check(prior["audit"]["scope_sha256"] == pair["scope_sha256"]
              and instant(prior["checked_as_of"]) <= at, "HOLDOUT_PRIOR_SCOPE")
        for s in required:
            required[s].extend(prior["audit"]["rows"][s]["receipts"])
    for s, items in required.items():
        row = pair["rows"][s]
        present = {info["receipt_id"]: info for info in row["receipts"]}
        lost = []
        for old in items:
            if old["latest_session"] < pair["training_end"] or old["first_session"] > pair["target"]:
                continue
            current = present.get(old["receipt_id"])
            if current is None or any(canonical(old[k]) != canonical(current[k]) for k in _STABLE):
                lost.append(old["receipt_id"])
        if lost:
            row.update(status="CONFLICT", selected=None, missing_or_changed=sorted(set(lost)))
            row["issues"].append("KNOWN_RECEIPT_LOST")
            pair.update(status="CONFLICT", ready=False, closes={})
    return pair
