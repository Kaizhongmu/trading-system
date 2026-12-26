"""Read-only admission of independently examined evidence and execution tapes.

A flag inside the inbox never suffices to authorize a research day or recovery.
The designated reviewer places a separate content pin outside the inbox.
There is no production release or order permission.
"""
from __future__ import annotations

from collections import Counter
import os

from ..core import canonical, check, decode, digest, instant
from .clock import date_at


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


def _pin(book, row, at, *, capture=True):
    """Check a separate reviewer record on first use. Journal its original digest."""
    key = digest(canonical(row))
    old = book.read("attestation", key)
    if old and (capture or row.get("purpose") != "recovery"):
        return old if instant(old["seen"]) <= instant(at) else None
    folder = book.root.parent.resolve() / "reviews"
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
        if row["purpose"] == "recovery":
            from ..shadow_exchange import private_read

            raw = private_read(path)
        else:
            raw = path.read_bytes()
        pin = decode(raw)
        if row["purpose"] == "recovery":
            check(pin.get("fixture", False) is (book.mode == "fixture"), "REVIEW_MODE")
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
    except (ValueError, OSError, KeyError, TypeError, OverflowError, AttributeError, RecursionError):
        return None
    entry = dict(seen=at, receipt=key, source=digest(raw), review=pin)
    if capture:
        book.send("attestation", key, entry)
    return entry


def _unique_receipts(feed, at):
    """Redelivery changes the transport clock, not the identity of the reviewed document."""
    rows = {}
    for received, record in feed.envelopes("review_receipt", at):
        rows.setdefault(digest(canonical(record)), (received, record))
    return rows.values()


def admitted(book, feed, at, settings, old_model):
    """Read model decisions at the scheduled cutoff. Never use the recovery poll to vote."""
    if book.mode != "local":
        return []
    from .signal_checks import review_cutoff

    rows = [
        r
        for ready, r in feed.envelopes("review_receipt", at)
        if r.get("purpose") == "recovery" or instant(ready) <= review_cutoff(r["day"], instant(at))
    ]
    candidates = []
    refs = Counter(r["review_ref"] for r in rows)
    version = ((old_model or {}).get("shadow") or {}).get("version")
    for row in rows:
        if (
            row["symbol"] != settings["symbol"]
            or row.get("mode") != "local"
            or refs[row["review_ref"]] != 1
            or not row.get("review_ref")
            or row.get("purpose") != "shadow"
            or not version
            or row.get("candidate") != version
            or not row.get("samples")
        ):
            continue
        pin = _pin(book, row, at)
        if pin:
            candidates.append(
                dict(row, verified=True, reviewed_at=pin["review"]["reviewed_at"], seen=pin["seen"])
            )
    groups = Counter(r["day"] for r in candidates)
    return [r for r in candidates if groups[r["day"]] == 1]


def _ref(value):
    return type(value) is str and 0 < len(value) <= 512 and value.strip() == value


def _confirmation(book, at, issue, row, pin):
    """Mu's separate receipt covers a particular reviewed restoration, not a permanent waiver."""
    from ..shadow_exchange import private_read

    path = book.root.parent.resolve() / "reviews" / ("mu-" + pin["receipt"] + ".json")
    try:
        check(path.lstat().st_size <= 8192, "CONFIRMATION_SIZE")
        raw = private_read(path)
        doc = decode(raw)
        check(
            doc["approved_by"] == "Mu"
            and doc.get("fixture", False) is (book.mode == "fixture")
            and doc["decision"] == "approved"
            and doc["purpose"] == "recovery"
            and doc["receipt"] == pin["receipt"]
            and doc["review_pin"] == pin["source"]
            and doc["part"] == issue["part"]
            and doc["scope"] == issue["scope"]
            and doc.get("symbol", row["symbol"]) == row["symbol"]
            and doc.get("day", row["day"]) == row["day"]
            and all(doc[k] == row[k] for k in ("incident", "health_ref", "review_ref"))
            and _ref(doc["mu_approval_ref"])
            and instant(issue["at"]) <= instant(doc["notified_at"]) <= instant(doc["approved_at"])
            and instant(pin["review"]["reviewed_at"]) <= instant(doc["approved_at"]) <= instant(at)
            and path.stat().st_mtime <= instant(at).timestamp(),
            "RECOVERY_CONFIRMATION",
        )
        return dict(
            approval=digest(raw),
            mu_approval_ref=doc["mu_approval_ref"],
            approved_at=doc["approved_at"],
            notified_at=doc["notified_at"],
        )
    except (ValueError, OSError, KeyError, TypeError, OverflowError, AttributeError, RecursionError):
        return None


def _recovery(book, at, issue, row, *, changes):
    if book.mode not in ("local", "fixture") or row.get("mode") != book.mode:
        return None
    if not (
        row.get("scope") == issue["scope"]
        and row["day"] == date_at(row["available_at"])
        and row.get("part", issue["part"]) == issue["part"]
        and row.get("cause_resolved") is True
        and _ref(row.get("health_ref"))
        and _ref(row["review_ref"])
        and instant(issue["at"]) < instant(row["available_at"]) <= instant(at)
    ):
        return None
    key = digest(canonical(row))
    pin = book.read("attestation", key)
    if pin and instant(pin["seen"]) > instant(at):
        pin = None
    item = dict(
        stage="REVIEW",
        receipt=key,
        health_ref=row["health_ref"],
        review_ref=row["review_ref"],
        health_at=row["available_at"],
    )
    withdrawn = book.read("recovery_change", key)
    if withdrawn and instant(withdrawn["at"]) <= instant(at):
        return dict(item, stage=withdrawn.get("stage", "CHANGED"), changed_at=withdrawn["at"]), None
    if changes is not None:
        fresh = _pin(book, row, at, capture=False)
        if pin and (not fresh or pin["source"] != fresh["source"]):
            if not withdrawn:
                changes[key] = dict(at=at, incident=row["incident"], receipt=key, previous=pin["source"])
            return dict(item, stage="CHANGED", changed_at=at), None
        pin = pin or fresh
    if not pin or pin["review"].get("incident") != row["incident"]:
        return item, None
    if any(
        key in pin["review"] and pin["review"][key] != expected
        for key, expected in (
            ("part", issue["part"]),
            ("scope", issue["scope"]),
            ("health_ref", row["health_ref"]),
            ("symbol", row["symbol"]),
            ("day", row["day"]),
            ("fixture", book.mode == "fixture"),
        )
    ):
        return item, None
    item.update(
        stage="MU" if issue["requires_mu"] else "READY",
        review_seen=pin["seen"],
        reviewed_at=pin["review"]["reviewed_at"],
        review_pin=pin["source"],
    )
    if changes is not None and issue["requires_mu"]:
        evidence = _confirmation(book, at, issue, row, pin)
        if evidence:
            item.update(stage="READY", **evidence)
    return item, pin


def pending_responses(book, feed, at, open_issues, used, symbol, *, changes=None):
    """Only the scheduler reads new authorizations. The desk reads as-of journal data."""
    if not open_issues or book.mode not in ("local", "fixture"):
        return {}
    rows = _unique_receipts(feed, at)
    reviews = Counter(r["review_ref"] for _, r in rows)
    received = []
    counts = Counter()
    for seen, row in rows:
        key = row.get("incident")
        if (
            row["symbol"] != symbol
            or row.get("purpose") != "recovery"
            or type(key) is not str
            or key not in open_issues
        ):
            continue
        info = _recovery(book, at, open_issues[key], row, changes=changes)
        if not info:
            continue
        item, pin = info
        item["health_seen"] = seen
        refs = [item[k] for k in ("review_ref", "health_ref", "mu_approval_ref") if k in item]
        received.append((key, item, pin, refs))
        counts.update(set(refs))

    # A second valid response for one fault must not conceal an overlapping proof for another.
    candidates = {}
    for key, item, pin, refs in received:
        common = sorted({r for r in refs if counts[r] > 1})
        if (
            item["stage"] == "REUSED"
            or common
            or reviews[item["review_ref"]] != 1
            or len(set(refs)) != len(refs)
            or used.intersection(refs)
        ):
            if common and changes is not None and not book.read("recovery_change", item["receipt"]):
                # Retain the conflict after a different response resolves the other incident.
                changes[item["receipt"]] = dict(
                    at=at, incident=key, receipt=item["receipt"], stage="REUSED", reused=common
                )
            item = dict(stage="REUSED")
            pin = None
        priority = {"READY": 3, "MU": 2, "REVIEW": 1, "REUSED": 0, "CHANGED": 0}
        if key not in candidates or priority[item["stage"]] >= priority[candidates[key][0]["stage"]]:
            candidates[key] = (item, pin)
    return candidates
