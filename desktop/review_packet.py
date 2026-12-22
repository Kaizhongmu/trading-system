"""Seal a local candidate projection from a separate, ordered two-file approval per company."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo


ET = ZoneInfo("America/New_York")
_BLOCKS = ("facts", "management", "assessment", "risks", "watch", "gaps")
_HEADER = ("symbol", "name", "category", "observation_at")
_SOURCE = ("id", "title", "publisher", "url", "date", "seen_at", "locator")
_EXTENDED = ("version", "accepted_at", "acceptance_url", "published_at",
             "time_precision", "verified_at")


def _check(ok):
    if not ok:
        raise ValueError("LOCAL_REVIEW")


def _text(s):
    return (type(s) is str and s.strip() and not re.search(r"[\x00-\x1f\x7f]", s)
            and not re.search(r"(?i)file:|(?:^|\s)(?:~|[A-Z]:)?[/\\][^/\s]+[/\\]", s))


def _url(value):
    _check(_text(value) and value.startswith("https://") and not re.search(r"[\s\\]", value))
    parsed = urlsplit(value)
    _check(parsed.hostname and "." in parsed.hostname and parsed.username is None
           and parsed.port in (None, 443) and not parsed.query and not parsed.fragment)
    return value


def _decode(raw):
    def unique(pairs):
        obj = dict(pairs)
        _check(len(obj) == len(pairs))
        return obj

    value = json.loads(raw.decode("utf-8"), object_pairs_hook=unique,
                       parse_constant=lambda _: _check(False))
    _check(type(value) is dict)
    return value


def _encode(data):
    return (json.dumps(data, allow_nan=False, ensure_ascii=False, separators=(",", ":"))
            + "\n").encode("utf-8")


def _time(text):
    _check(_text(text))
    parsed = datetime.fromisoformat(text)
    _check(parsed.tzinfo is not None)
    moment = parsed.astimezone(timezone.utc)
    _check(moment.astimezone(ET).isoformat(timespec="seconds") == text)
    return moment


def _accepted(local):
    """The compact register reports a local wall time. Reject a missing or repeated hour."""
    _check(_text(local))
    wall = datetime.strptime(local, "%Y-%m-%d %H:%M:%S")
    _check(wall.strftime("%Y-%m-%d %H:%M:%S") == local)
    early, late = (wall.replace(tzinfo=ET, fold=i) for i in (0, 1))
    _check(early.utcoffset() == late.utcoffset())
    return early.isoformat()


def _source(item, row, symbol, observed, start):
    _check(type(item) is dict and item.keys() in (set(_SOURCE), set(_SOURCE + _EXTENDED)))
    _check(all(_text(item[k]) and item[k] == row[k] for k in _SOURCE))
    _check(_text(row["excerpt"]) and sha256(row["excerpt"].encode()).hexdigest()
           == row["excerpt_sha256"])
    _url(item["url"])
    seen = _time(item["seen_at"])
    _check(date.fromisoformat(item["date"]) <= seen.astimezone(ET).date() and seen <= observed)
    if "verified_at" in item:
        _check(all(item[k] == row[k] for k in _EXTENDED)
               and row["published_at"] is None and row["timezone"] == ET.key
               and not {"accepted", "index_url", "checked_at"}.intersection(row))
        accepted, index, checked = row["accepted_at"], row["acceptance_url"], row["verified_at"]
    else:
        _check(row["symbol"] == symbol and row["publication_at"] is None
               and not {"accepted_at", "acceptance_url", "verified_at"}.intersection(row))
        checked, index = row["checked_at"], row.get("index_url")
        _check(_time(checked) <= _time(row["registered_at"]) <= start)
        accepted = None
        if row.get("accepted") is not None:
            accepted = _accepted(row["accepted"])
            _check(_time(accepted) <= _time(row["index_seen_at"]) <= _time(checked))
    _check(seen <= _time(checked) <= start)
    if accepted is None:
        _check(index is None)
    else:
        _check(_time(accepted) <= seen)
        _url(index)
    # Never pass through the full source, filing metadata or the private register.
    return dict({k: item[k] for k in _SOURCE}, accepted_at=accepted,
                checked_at=checked, index_url=index)


def _company(data, register, symbol, start):
    keys = set(_HEADER + _BLOCKS + ("scores", "sources"))
    _check(data.keys() in (keys, keys | {"scope", "evidence"}))
    _check(data["symbol"] == symbol and all(_text(data[k]) for k in _HEADER))
    observed = _time(data["observation_at"])
    _check(observed <= start)
    out = {k: data[k] for k in _HEADER}
    for block in _BLOCKS:
        notes = data[block]
        _check(type(notes) is list and all(map(_text, notes)))
        out[block] = notes
    _check(out["facts"] and out["assessment"])
    scores = data["scores"]
    _check(type(scores) is list and len(scores) == 6)
    for score in scores:
        _check(type(score) is dict and score.keys() == {"value", "reason"}
               and _text(score["reason"]))
        value = score["value"]
        _check(value is None or type(value) is int and 1 <= value <= 5)
    out["scores"] = scores
    lines = register.splitlines()
    _check(type(data["sources"]) is list and len(lines) == len(data["sources"]) > 0)
    sources = [_source(item, _decode(line), symbol, observed, start)
               for item, line in zip(data["sources"], lines)]
    _check(len({s["id"] for s in sources}) == len(sources))
    out["sources"] = sources
    return out


def _private_folder(folder):
    info = folder.lstat()
    _check(stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077)


def _read(path, pin):
    _check(type(pin) is str and re.fullmatch("[a-f0-9]{64}", pin))
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as file:
        info = os.fstat(fd)
        _check(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid()
               and info.st_nlink == 1 and not info.st_mode & 0o077)
        raw = file.read()
    _check(len(raw) == info.st_size and sha256(raw).hexdigest() == pin)
    return raw


def assemble(root, *, approved, topic, batch, as_of):
    """The independent, non-empty approval list defines both membership and order."""
    _check(_text(topic) and _text(batch) and re.fullmatch("[A-Za-z0-9_.-]+", batch))
    _check((type(approved) is list or type(approved) is tuple) and approved)
    start = _time(as_of)
    until = (start.astimezone(ET) + timedelta(days=21)).isoformat()
    _time(until)
    root = Path(root)
    _private_folder(root)
    companies, inputs, used = [], [], set()
    for pair in approved:
        _check((type(pair) is list or type(pair) is tuple) and len(pair) == 3)
        name, card_pin, evidence_pin = pair
        _check(_text(name) and re.fullmatch(r"[^/\\]+/[A-Za-z0-9_.-]+\.json", name))
        folder, file = name.split("/")
        _check(folder not in (".", ".."))
        path = root / folder / file
        symbol = path.stem
        _check(symbol not in used)
        used.add(symbol)
        _private_folder(path.parent)
        data = _decode(_read(path, card_pin))
        evidence = _read(path.with_suffix(".skill1.jsonl"), evidence_pin)
        company = _company(data, evidence, symbol, start)
        companies.append(company)
        inputs.append(dict(position=len(inputs), company_sha256=card_pin,
                           register_sha256=evidence_pin, sources=len(company["sources"]),
                           projection_sha256=sha256(_encode(company)).hexdigest()))
    payload = _encode(dict(schema=1, purpose="candidate_review", batch=batch, topic=topic,
                           as_of=as_of, valid_until=until, companies=companies))
    audit = dict(schema=1, purpose="candidate_review", batch=batch, as_of=as_of,
                 valid_until=until, sha256=sha256(payload).hexdigest(), inputs=inputs)
    return payload, audit


def seal(root, destination, *, approved, topic, batch, as_of):
    """Commit both files in a new private directory. No overwrite of a previous packet."""
    target = Path(destination)
    _private_folder(target.parent)
    _check(not target.is_symlink() and not target.exists())
    display, audit = assemble(root, approved=approved, topic=topic, batch=batch, as_of=as_of)
    with tempfile.TemporaryDirectory(dir=target.parent) as temporary:
        stage = Path(temporary) / "packet"
        stage.mkdir(mode=0o700)
        for name, raw in (("review.json", display), ("review.audit.json", _encode(audit))):
            fd = os.open(stage / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            _read(stage / name, sha256(raw).hexdigest())
        stage.rename(target)
    return audit


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--as-of", help="ET ISO second with offset, defaults to the current second")
    args = parser.parse_args()
    try:
        manifest = _decode(sys.stdin.buffer.read())
        _check(manifest.keys() == {"approved", "topic", "batch"})
        stamp = datetime.now(ET).isoformat(timespec="seconds") if args.as_of is None else args.as_of
        report = seal(args.root, args.destination, as_of=stamp, **manifest)
        print(json.dumps({k: report[k] for k in ("sha256", "as_of", "valid_until")}))
    except (ValueError, KeyError, TypeError, OSError, OverflowError, RecursionError):
        sys.exit("LOCAL_REVIEW_FAILED")
