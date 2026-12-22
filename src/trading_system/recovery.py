"""M6 metadata checks only. Never read archives, perform a restore or authorize a copy.

Independent review supplies SHA-256 pins for original metadata bytes and verifies
site identity, encryption, permissions, actual counts, test results and isolation.
The caller routes any alarm to operations immediately and records notification.
A match does not establish that an operation occurred or release the R03 hold.
"""
from __future__ import annotations

import re
from datetime import timedelta

from .core import ET, check, decode, digest, instant

_OBJECTS = {"events", "DECISIONS.md", "PROGRESS.md", "MEMORY.md", "parameters", "prediction_log"}
_COPIES = {"external": "EXTERNAL_DISK", "remote": "CONTROLLED_REMOTE"}
_BATCH = timedelta(minutes=30)  # S63 validation start only
_MANIFEST = "site_ref objects started_at captured_at regression"
_COPY = ("site_ref objects manifest_sha256 kind independent controlled encryption custodian "
         "sealed_at copied_at verified_at attempts")
_RESTORE = ("site_ref objects copy_sha256 clean isolated started_at restored_at verified_at "
            "attempts regression passed")


def _fields(obj, keys):
    check(type(obj) is dict and set(obj) == set(keys.split()), "FIELDS")


def _ref(value):
    check(type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value), "REFERENCE")
    return value


def _hash(value):
    check(type(value) is str and re.fullmatch("[0-9a-f]{64}", value), "DIGEST")
    return value


def _objects(items):
    check(type(items) is dict and set(items) == _OBJECTS, "INVENTORY")
    for name, item in items.items():
        _fields(item, "version count sha256")
        _ref(item["version"])
        _hash(item["sha256"])
        minimum = 0 if name in ("events", "prediction_log") else 1
        check(type(item["count"]) is int and item["count"] >= minimum, "COUNT")


def _regression(spec):
    _fields(spec, "suite_sha256 result_sha256 count")
    _hash(spec["suite_sha256"])
    _hash(spec["result_sha256"])
    check(type(spec["count"]) is int and spec["count"] > 0, "TEST_COUNT")


def _attempts(item):
    check(type(item["attempts"]) is int and item["attempts"] in (1, 2), "ATTEMPTS")


def _day(stamp):
    return stamp.astimezone(ET).date().isoformat()


def _verify(records, pins, as_of, backup_day, restoring):
    keys = {"manifest", *_COPIES}
    if restoring:
        keys.add("restore")
    check(type(records) is dict and type(pins) is dict and set(records) == set(pins) == keys,
          "RECEIPTS")
    for name in keys:
        check(digest(records[name]) == _hash(pins[name]), "RECEIPT_PIN")
    now = instant(as_of)
    day = backup_day if restoring else _day(now)
    source = decode(records["manifest"])
    _fields(source, _MANIFEST)
    _objects(source["objects"])
    _regression(source["regression"])
    sites = {_ref(source["site_ref"])}
    start, captured = instant(source["started_at"]), instant(source["captured_at"])
    check(_day(start) == day and start <= captured <= now, "BACKUP_DAY")
    finished = {}
    for key, kind in _COPIES.items():
        copy = decode(records[key])
        _fields(copy, _COPY)
        _attempts(copy)
        site = _ref(copy["site_ref"])
        check(site not in sites and copy["kind"] == kind and copy["independent"] is True
              and copy["controlled"] is True, "SITE")
        sites.add(site)
        check(copy["encryption"] == "INDEPENDENT_ARCHIVE" and copy["custodian"] == "MU",
              "ARCHIVE")
        sealed, copied, verified = (instant(copy[k]) for k in ("sealed_at", "copied_at", "verified_at"))
        check(captured <= sealed <= copied <= verified <= now and verified - start <= _BATCH
              and _day(verified) == day, "BACKUP_CLOCK")
        _objects(copy["objects"])
        check(copy["manifest_sha256"] == pins["manifest"]
              and copy["objects"] == source["objects"], "COPY_MISMATCH")
        finished[pins[key]] = verified
    if not restoring:
        return
    restore = decode(records["restore"])
    _fields(restore, _RESTORE)
    _attempts(restore)
    check(_ref(restore["site_ref"]) not in sites and restore["clean"] is True
          and restore["isolated"] is True, "RESTORE_SITE")
    selected = _hash(restore["copy_sha256"])
    begin, end, verified = (instant(restore[k]) for k in ("started_at", "restored_at", "verified_at"))
    check(selected in finished and finished[selected] <= begin <= end <= verified <= now
          and verified - begin <= _BATCH, "RESTORE_CLOCK")
    _objects(restore["objects"])
    check(restore["objects"] == source["objects"], "RESTORE_MISMATCH")
    _regression(restore["regression"])
    check(restore["regression"] == source["regression"] and type(restore["passed"]) is int
          and restore["passed"] == source["regression"]["count"], "REGRESSION")


def _audit(records, pins, as_of, day, restoring):
    stage = "RESTORE" if restoring else "BACKUP"
    try:
        _verify(records, pins, as_of, day, restoring)
    except (ValueError, TypeError, OverflowError, RecursionError):
        alarm = stage + "_FAILED"
    else:
        alarm = None
    return dict(stage=stage, evidence="GAP" if alarm else "MATCH", alarm=alarm,
                policy_hold="R03", transfer_allowed=False, deletion_allowed=False,
                production_changed=False)


def audit_backup(*, as_of, records, verified_digests):
    """At daily closeout require same ET day manifest, external and remote receipts."""
    return _audit(records, verified_digests, as_of, None, False)


def audit_restore(*, as_of, backup_day, records, verified_digests):
    """Milestone check. Add restore receipt and pin the original backup day (YYYY-MM-DD)."""
    return _audit(records, verified_digests, as_of, backup_day, True)
