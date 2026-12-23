"""Reconcile the actual close with the last safety log and freeze missing inputs.

This reader handles unscored, unreleased observations only. No timer or network.
"""
from datetime import date

from trading_system import forward_session as session, live_book, live_streak, trading_clock
from trading_system.close_receipts import audit_close
from trading_system.core import canonical, check, decode, digest, instant
from trading_system.desk_inputs import inside
from trading_system.desk_refresh import verify_update
from trading_system.shadow_exchange import private_read
from trading_system.live_policy import live_settings
from trading_system.run_policy import decision_ref

from .forward_projection import _draft, _latest, _safety, _scope, _slot_counts


def _pin(value):
    return digest(canonical(value))


def _sealed(rows, book, seals, receipt, kind):
    row = session.verified_seal(seals, confirmation=receipt, book=book)
    check(receipt["in_time"] is True and row["kind"] == kind
          and 0 < row["seq"] <= len(rows)
          and canonical(row) == canonical(rows[row["seq"] - 1]), "CLOSE_WITNESS")
    return row


def _manual_proof(path, update, safety_data, audit):
    name, pin = update
    proof = inside(path.parent, name)
    check(proof.parent == path.parent, "CLOSE_LOCATION")
    record = decode(private_read(proof, pin))
    check(record["plan"] == [path.name, audit["plan_pin"]]
          and instant(record["verified_at"]) <= instant(safety_data["as_of"]), "CLOSE_UPDATE")
    plan = decode(private_read(path, audit["plan_pin"]))
    run = inside(inside(path.parent, plan["output"]), record["run_id"])
    receipt = decode(private_read(run / "receipt.json", record["receipt"]))
    check(receipt["session"] == audit["target_session"]
          and canonical(receipt["journal"]) == canonical(safety_data["journal"]), "CLOSE_JOURNAL")
    verify_update(proof, pin)


def _payload(rows, book, seals, safety, audit, path, update):
    row = _sealed(rows, book, seals, safety, "safety")
    check(row["seq"] == len(rows) and row["data"]["plan_pin"] == audit["plan_pin"]
          and row["data"]["journal"]["session"] == audit["target_session"]
          and instant(audit["finished_at"]) <= instant(row["data"]["as_of"])
          <= instant(safety["synced_at"]) <= instant(audit["observed_at"]), "CLOSE_SWEEP")
    symbols = {k for k, r in audit["rows"].items() if r["kind"] == "equity"}
    slots = _safety(row, symbols, book, seals, safety)
    _manual_proof(path, update, row["data"], audit)
    return dict(status="RAW_ONLY", safety=safety, audit=audit, slots=slots, day_credit=0,
                update=list(update))


def capture_close(book, seals, *, anchor, safety, path, pin, update, calendar_available_at):
    """Append once per pinned manual plan, immediately after its matching safety receipt."""
    rows = live_book.read(book, anchor=anchor)
    audit = audit_close(path, pin=pin, calendar_available_at=calendar_available_at)
    data = _payload(rows, book, seals, safety, audit, path, update)
    return session._confirmed(seals, book, anchor=anchor, kind="close_receipt",
                              identity=pin, data=data)


def verify_close(book, seals, *, anchor, confirmation, path, pin):
    """Re-read raw bytes at the original batch time. Subsequent arrivals cannot repair it."""
    rows = live_book.read(book, anchor=anchor)
    row = _sealed(rows, book, seals, confirmation, "close_receipt")
    original = row["data"]["audit"]
    check(row["key"] == _pin(["close_receipt", pin]) and original["plan_pin"] == pin,
          "CLOSE_PLAN")
    audit = audit_close(path, pin=pin, calendar_available_at=original["calendar_available_at"],
                        observed_at=original["observed_at"])
    data = _payload(rows[:row["seq"]-1], book, seals, row["data"]["safety"], audit, path,
                    row["data"]["update"])
    check(canonical(data) == canonical(row["data"]), "CLOSE_REPLAY")
    return data


def _night_scope(rows, registration, audit):
    """Only night gaps can advance beyond the first open. Never move the draft clock."""
    data = registration["data"]
    check(sum(r["kind"] == "registration" for r in rows) == 1
          and data.get("released", False) is False, "NIGHT_REGISTRY")
    day = date.fromisoformat(audit["target_session"])
    first = date.fromisoformat(data["report"]["first_day"])
    if day < first:
        return _scope(registration, audit["observed_at"])

    args, symbols = _draft(registration)
    available = args["calendar_available_at"]
    history = trading_clock.calendar_rows(first, day, available_at=available)
    closed = [s["session_date"] for s in history if s["open_at"]]
    check(closed and closed[-1] == audit["target_session"]
          and history[-1]["close_at"] == audit["close_at"]
          and instant(audit["close_at"]) <= instant(audit["started_at"]), "NIGHT_SESSION")
    current = live_streak.summarize(**args, through=closed[-1], as_of=audit["observed_at"])
    system = current["system"]
    check(current["status"] == "CLOSED" and current["closed"] == closed and not current["pending"]
          and current["registry_digest"] == data["registration_digest"]
          and current["registry_verified"] is current["released"] is current["production_changed"] is False
          and system["status"] == "UNVERIFIED_REGISTRY" and system["missing_targets"] == []
          and system["missing"] == closed and system["total"] == system["current"] == 0, "NIGHT_DRAFT")
    for row in rows:
        if row["kind"] == "safety":
            _slot_counts(row, symbols)
    target = history[-1]["next_session"]
    next_date = date.fromisoformat(target)
    upcoming, = trading_clock.calendar_rows(next_date, next_date, available_at=available)
    return target, symbols, upcoming["open_at"]


def _context(rows, close, confirmation):
    last = _latest(rows)
    audit = close["audit"]
    target, symbols, opening = _night_scope(rows, last["registration"], audit)
    check(confirmation["anchor"]["head"] == _pin(last["close_receipt"])
          and close["safety"]["anchor"]["head"] == _pin(last["safety"])
          and instant(opening) == instant(audit["next_open_at"])
          and symbols == {k for k, r in audit["rows"].items() if r["kind"] == "equity"}
          and last["registration"]["data"]["calendar_available_at"] == audit["calendar_available_at"]
          and type(last["news_run"]["data"].get("admitted")) is int
          and last["news_run"]["data"]["admitted"] == 0, "NIGHT_SCOPE")
    day = date.fromisoformat(audit["target_session"])
    calendar = trading_clock.calendar_rows(day, date.fromisoformat(target),
                                           available_at=audit["calendar_available_at"])
    pins = {k: _pin(last[k]) for k in ("source_run", "registration", "news_run", "minute_gap",
                                      "safety", "close_receipt")}
    pins.update(book=_pin(rows[-1]), close_witness=confirmation["seal_pin"])
    reasons = ["NO_REVIEWED_PRIOR", "NO_REGISTERED_TRAINING_VERSION", "RAW_ONLY",
               "NO_APPROVED_MINUTE_SOURCE", "NO_TRUE_OFI"]
    # Preserve legacy pre-open checkpoint bytes. A later all-missing grid is a gap only.
    if audit["target_session"] >= last["registration"]["data"]["report"]["first_day"] and not close["slots"]["withheld"]:
        reasons.append("NO_OBSERVED_SLOTS")
    counts = audit["counts"]
    if counts["arrived"] + counts["cached"] != counts["total"]:
        reasons.append("CLOSE_INPUT_INCOMPLETE")
    if counts["with_revisions"]:
        reasons.append("HISTORICAL_REVISION")
    if audit["directory"]["resolved"] is not True:
        reasons.append("DIRECTORY_UNRESOLVED")
    return date.fromisoformat(target), calendar, pins, reasons


def _before_cutoff(point, confirmation, rows):
    cutoff = instant(point.cutoff_at)
    check(point.version != "v2" and instant(confirmation["synced_at"]) <= cutoff
          and instant(rows[-1]["recorded_at"]) <= cutoff, "NIGHT_LATE_EVIDENCE")


def record_night(book, seals, *, anchor, confirmation, path, pin):
    """Only an on-time no-prediction receipt. The clock is sampled again inside night_gap."""
    data = verify_close(book, seals, anchor=anchor, confirmation=confirmation, path=path, pin=pin)
    rows = live_book.read(book, anchor=anchor)
    day, calendar, pins, reasons = _context(rows, data, confirmation)
    point = trading_clock.live_checkpoint(day, calendar)
    _before_cutoff(point, confirmation, rows)
    return session.night_gap(book, seals, anchor=anchor, target=day.isoformat(),
                             calendar_available_at=data["audit"]["calendar_available_at"],
                             input_pins=pins, reasons=reasons)


def verify_night(book, seals, *, anchor, confirmation, path, pin, night):
    """Rebuild the checkpoint against its own prefix, even after prospective new observations."""
    close = verify_close(book, seals, anchor=anchor, confirmation=confirmation, path=path, pin=pin)
    rows = live_book.read(book, anchor=anchor)
    row = _sealed(rows, book, seals, night, "checkpoint")
    prefix = rows[:row["seq"]-1]
    day, calendar, pins, reasons = _context(prefix, close, confirmation)
    points = trading_clock.version_plan(day, calendar, as_of=row["recorded_at"])
    matches = [p for p in points if canonical(vars(p)) == canonical(row["data"]["checkpoint"])]
    check(len(matches) == 1, "NIGHT_CALENDAR")
    point = matches[0]
    _before_cutoff(point, confirmation, prefix)
    wanted = dict(checkpoint=vars(point), inputs=pins,
                  calendar_available_at=close["audit"]["calendar_available_at"],
                  status="NO_PREDICTION", reasons=reasons, day_credit=0, rule=decision_ref("R05"),
                  version=live_settings()["version"])
    check(row["key"] == _pin(["checkpoint", _pin(vars(point))])
          and canonical(row["data"]) == canonical(wanted), "NIGHT_REPLAY")
    return wanted
