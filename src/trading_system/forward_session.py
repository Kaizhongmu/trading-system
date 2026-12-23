"""One foreground shadow observation or close check, without a scheduler.

Desk sweep/journal messages remain the business handoff. This local evidence
book records only observed facts and unscored preregistration controls.
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from . import live_book
from .core import ET, canonical, check, decode, digest, instant
from .daily_capture import capture_daily, mature_daily
from .desk_audit import exclusive
from .desk_inputs import load_plan
from .live_policy import live_settings
from .run_policy import decision_ref
from .shadow_exchange import private_dir, private_read, store_new, timestamp
from .slots import slot_schedule
from .symbol_status import review
from .trading_clock import calendar_rows, live_checkpoint


def _pin(x):
    return digest(canonical(x))


def _venues(inputs, now):
    """Only replay venue identity at the original seal, never clear a current halt."""
    plan = inputs["plan"]
    check("directory" in plan and inputs.get("refresh") is not None, "DIRECTORY_REQUIRED")
    folder, batch = plan["directory"]
    snap = inputs["refresh"]["directory"]
    check(snap.get("status") == "screened" and batch == snap.get("batch_id")
          and snap.get("sealed_at") and instant(snap["sealed_at"]) <= instant(now),
          "SCREEN_ID")
    groups, funds = inputs["groups"], inputs["funds"]
    expected = {s: s in funds for s in sorted([*groups, *funds])}
    check(folder == Path(folder).name and folder not in ("", ".", ".."), "DIRECTORY_NAME")
    original = review(inputs["prices"].parent / folder, batch, expected, as_of=snap["sealed_at"])
    check(original["status"] == "screened" and _pin(original["rows"]) ==
          _pin(sorted(snap["rows"], key=lambda x: x["symbol"])), "SCREEN_REPLAY")
    venues = {}
    for row in original["rows"]:
        if row["symbol"] not in groups:
            continue
        check(row.get("etf_flag") == "N" and row.get("test_flag") == "N", "SCREEN_EQUITY")
        if row.get("source") == "listed" and row.get("venue_code") in ("Q", "G", "S"):
            venue = "NASDAQ"
        elif row.get("source") == "other" and row.get("venue_code") == "N":
            venue = "NYSE"
        else:
            raise ValueError("SCREEN_VENUE")
        venues[row["symbol"]] = venue
    check(venues.keys() == groups.keys(), "SCREEN_SCOPE")
    return venues


def _screen(inputs):
    fields = inputs["screen"]
    original = (inputs.get("refresh") or {}).get("directory")
    source = inputs["plan"].get("directory")
    check(original and (source is None or len(source) == 2), "DIRECTORY_REQUIRED")
    batch = source[1] if source is not None else None
    if original.get("status") == "unknown":
        # An attempted screen can fail before capture or while reading a captured batch.
        # A batch reference is not a certification of its venue or timestamp.
        check(original.get("attempted") is True and original.get("rows") == []
              and original.get("batch_id") is original.get("sealed_at") is None
              and fields.get("status") == "unknown" and fields.get("rows") == []
              and type(fields["issues"]) is list and fields["issues"]
              and fields["issues"] == original.get("issues"), "SCREEN_UNRESOLVED")
        return dict(directory=batch, status="unknown", issues=fields["issues"], source_sealed_at=None)
    check(original.get("status") == "screened" and batch and batch == original.get("batch_id")
          and original.get("sealed_at") and fields["status"] in ("screened", "unknown"), "SCREEN_ID")
    instant(original["sealed_at"])
    return dict(directory=batch, status=fields["status"], issues=fields["issues"],
                source_sealed_at=original["sealed_at"])


def _window(kind, data):
    """Recover the admissible half-open interval from the underlying observation."""
    if kind in ("daily_plan", "daily_anchor"):
        return data["frozen"]["finished_at"], data["frozen"]["open_at"]
    if kind in ("daily_gap", "daily_outcome"):
        return data["outcome"]["finished_at"], None
    if kind == "registration":
        # A sealed draft is a clock witness only, never an approved model or observer.
        report = data["report"]
        first = date.fromisoformat(report["first_day"])
        session, = calendar_rows(first, first, available_at=data["calendar_available_at"])
        check(session["open_at"] and data["status"] == "DRAFT_SCOPE_FOR_INDEPENDENT_REVIEW"
              and data["candidate_only"] is True and data["valid_credit"] is False
              and data["real_training_version"] is None and type(data["day_credit"]) is int
              and data["day_credit"] == 0
              and instant(data["calendar_available_at"]) <= instant(report["as_of"])
              and data["plans"] and all(p["first_day"] == report["first_day"]
                  and instant(p["locked_at"]) <= instant(report["as_of"])
                  for p in data["plans"].values()), "DRAFT_CLOCK")
        return report["as_of"], session["open_at"]
    if kind == "close_receipt":
        result = data["audit"]
        day = date.fromisoformat(result["target_session"])
        available = result["calendar_available_at"]
        previous, = calendar_rows(day, day, available_at=available)
        next_day = date.fromisoformat(previous["next_session"])
        upcoming, = calendar_rows(next_day, next_day, available_at=available)
        check(data["status"] == "RAW_ONLY" and result["eligible"] is False
              and result["adjusted"] is False and result["published_at"] is None
              and all(type(x["day_credit"]) is int and x["day_credit"] == 0 for x in (data, result))
              and result["close_at"] == previous["close_at"]
              and result["next_open_at"] == upcoming["open_at"]
              and instant(result["close_at"]) <= instant(result["started_at"])
              <= instant(result["finished_at"]) <= instant(data["safety"]["synced_at"])
              <= instant(result["observed_at"]), "CLOSE_CLOCK")
        return result["observed_at"], upcoming["open_at"]
    if kind == "safety":
        return data["as_of"], None
    check(kind == "checkpoint", "SEAL_KIND")
    cutoff = data["checkpoint"]["cutoff_at"]
    return cutoff, (instant(cutoff) + timedelta(minutes=1)).isoformat()


def verify_observation_window(record):
    """Unify the clock check for a confirmed observation and its read-only projection."""
    lower, before = _window(record["kind"], record["data"])
    written = instant(record["recorded_at"])
    check(instant(lower) <= written and (before is None or written < instant(before)), "SEAL_WINDOW")
    return before


def _confirmed(root, book, *, anchor, kind, identity, data):
    """Seal completion *after* fsync. Missing/late confirmation never confers timeliness."""
    private_dir(root)
    lower, before = _window(kind, data)
    new = live_book.append(book, anchor=anchor, kind=kind, identity=identity, data=data,
                           not_before=lower, before=before)
    synced = timestamp()
    confirm = dict(anchor=new, synced_at=synced, before=before, kind=kind,
                   in_time=before is None or instant(synced) < instant(before))
    pin = store_new(root / (new["head"] + ".seal"), canonical(confirm))
    return dict(**confirm, seal_pin=pin)


def verified_seal(root, *, confirmation, book):
    key = confirmation["anchor"]["head"]
    check(type(key) is str and len(key) == 64 and all(c in "0123456789abcdef" for c in key),
          "SEAL_HEAD")
    signed = decode(private_read(root / (key + ".seal"), confirmation["seal_pin"]))
    check(signed == {k: v for k, v in confirmation.items() if k != "seal_pin"}
          and instant(signed["synced_at"]) <= instant(timestamp()), "SEAL_MISMATCH")
    record = decode(private_read(book / live_book._name(signed["anchor"]["count"]), key))
    check(record["seq"] == signed["anchor"]["count"] and record["kind"] == signed["kind"]
          and instant(record["recorded_at"]) <= instant(signed["synced_at"]), "SEAL_CLOCK")
    before = verify_observation_window(record)
    check(before == signed["before"], "SEAL_WINDOW")
    check(signed["in_time"] is (before is None or instant(signed["synced_at"]) < instant(before)),
          "SEAL_DEADLINE")
    return record


def capture_controls(book, seals, *, anchor, path, pin, target, calendar_available_at):
    """Freeze one provisional or anchored raw baseline per key. No inferred live quotes."""
    now = timestamp()
    inputs = load_plan(path, pin, now)
    venues = _venues(inputs, now)
    frozen = capture_daily(inputs["prices"], codes=sorted(venues), exchange=venues,
                           target=target, market=inputs["plan"]["market"],
                           calendar_available_at=calendar_available_at)
    scope = _pin([target, frozen["codes"], venues, frozen["market"],
                  frozen["version"], inputs["plan"]["list_version"]])
    existing = {}
    for item in live_book.read(book, anchor=anchor):
        if item["kind"] not in ("daily_plan", "daily_anchor"):
            continue
        prior = item["data"]
        if prior["frozen"]["target"] != target:
            continue
        check(prior["scope"] == scope, "FORWARD_SCOPE_CHANGE")
        for entry in prior["frozen"]["entries"].values():
            key = entry["day_key"]
            if key not in existing or entry["status"] == "ok":
                existing[key] = entry
    changed = []
    for entry in frozen["entries"].values():
        key = entry["day_key"]
        previous = existing.get(key)
        if previous is None or (entry["status"] == "ok" and previous["status"] != "ok"):
            changed.append(key)
        elif previous["status"] == entry["status"] == "ok":
            check(previous["result"]["previous_bar_digest"] ==
                  entry["result"]["previous_bar_digest"], "REVISED_ANCHOR")
    check(changed, "NO_NEW_CONTROL")
    kind = "daily_anchor" if any(v["status"] == "ok" for v in frozen["entries"].values()) else "daily_plan"
    item = dict(scope=scope, frozen=frozen, frozen_sha256=_pin(frozen), changed_keys=changed,
                plan_pin=pin, screening=_screen(inputs), day_credit=0)
    return _confirmed(seals, book, anchor=anchor, kind=kind,
                      identity=_pin([scope, changed]), data=item)


def reconcile_controls(book, seals, *, anchor, confirmation, prices):
    """Append a gap or a new raw outcome, using the exact pre-open sealed batch."""
    live_book.read(book, anchor=anchor)
    item = verified_seal(seals, confirmation=confirmation, book=book)
    check(item["kind"] in ("daily_plan", "daily_anchor") and confirmation["in_time"]
          and item["seq"] <= anchor["count"], "CONTROL_RECEIPT")
    data = item["data"]
    frozen = data["frozen"]
    check(confirmation["before"] == frozen["open_at"]
          and instant(frozen["finished_at"]) <= instant(item["recorded_at"]), "CONTROL_CLOCK")
    result = mature_daily(prices, frozen=frozen, frozen_sha256=data["frozen_sha256"])
    rows = [e for e in result["entries"].values() if e["day_key"] in data["changed_keys"]]
    matured = [e["day_key"] for e in rows if e["status"] == "ok" and e["result"]["mature"]]
    outcomes = {k for row in live_book.read(book, anchor=anchor) if row["kind"] == "daily_outcome"
                for k in row["data"]["mature_keys"]}
    new = sorted(set(matured) - outcomes)
    check(new or not matured, "CONTROL_ALREADY_SETTLED")
    status = "daily_outcome" if new else "daily_gap"
    key = _pin([data["frozen_sha256"], new, [e["reason"] for e in rows]])
    return _confirmed(seals, book, anchor=anchor, kind=status, identity=key,
                      data=dict(freeze_ref=confirmation["anchor"]["head"], outcome=result,
                                mature_keys=new, day_credit=0))


def reconcile_slots(book, seals, *, anchor, path, pin):
    """Read the real cumulative desk grid so far. Do not synthesize the unobserved slots."""
    at = timestamp()
    inputs = load_plan(path, pin, at)
    today = instant(at).astimezone(ET).date()
    session, = calendar_rows(today, today, available_at=at)
    check(session["open_at"] is not None, "NO_SESSION")
    minutes = inputs["params"]["slot_minutes"]
    grid = slot_schedule(session, slot_minutes=minutes, as_of=at)
    needed = [(s, t) for s in sorted(inputs["groups"]) for t in grid if instant(t) <= instant(at)]
    check(needed, "NO_CLOSED_SLOT")
    output = inputs["output"]
    check((output / "journal/initialized").is_file(), "NO_OBSERVED_JOURNAL")
    with exclusive(output) as journal:
        result = journal.reconcile(session["session_date"], needed)
    check(not result["unexpected"], "UNEXPECTED_SLOT")
    counts = dict(expected=len(needed), missing=len(result["missing"]),
                  withheld=len(result["withheld"]),
                  observed=len(needed)-len(result["missing"]))
    return _confirmed(seals, book, anchor=anchor, kind="safety",
                      identity=_pin([pin, today.isoformat(), result["head"], needed]),
                      data=decode(canonical(dict(as_of=at, counts=counts, plan_pin=pin,
                           journal=result, screen=_screen(inputs), day_credit=0))))


def night_gap(book, seals, *, anchor, target, calendar_available_at, input_pins, reasons):
    """Run in the official minute only. No approved prior means a gap, never a card."""
    check(type(input_pins) is dict and input_pins and all(
        type(p) is str and len(p) == 64 and set(p) <= set("0123456789abcdef")
        for p in input_pins.values()), "CHECKPOINT_PINS")
    check(type(reasons) is list and reasons and all(type(s) is str and s.strip() for s in reasons),
          "CHECKPOINT_REASONS")
    day = date.fromisoformat(target)
    session, = calendar_rows(day, day, available_at=calendar_available_at)
    sessions = calendar_rows(date.fromisoformat(session["previous_session"]), day,
                             available_at=calendar_available_at)
    stamp = live_checkpoint(day, sessions)
    check(stamp.version != "v2", "PREMARKET_SEPARATE")
    data = dict(checkpoint=vars(stamp), inputs=input_pins, calendar_available_at=calendar_available_at,
                status="NO_PREDICTION", reasons=reasons, day_credit=0,
                rule=decision_ref("R05"), version=live_settings()["version"])
    return _confirmed(seals, book, anchor=anchor, kind="checkpoint", identity=_pin(vars(stamp)),
                      data=data)
