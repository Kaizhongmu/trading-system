"""Project sealed LIVE-01 pre-open evidence only. No writer, scheduler or credit path."""
from datetime import date
from pathlib import Path
import re
import stat

from trading_system import forward_session, history_panel, live_book, live_streak, news_routes
from trading_system.news_receipts import assess_run
from trading_system.core import ET, canonical, decode, digest, instant
from trading_system.shadow_exchange import private_dir, private_read, timestamp
from trading_system.slots import slot_schedule
from trading_system.trading_clock import calendar_rows


_ALLOWED = {"daily_plan", "registration", "minute_gap", "safety", "source_run", "news_run",
            "checkpoint", "backup_audit", "defect", "call_start", "call_finish",
            "call_gap", "meter_note", "close_receipt"}


def _require(ok):
    if not ok:
        raise ValueError("PROJECTION")


def _count(n):
    _require(type(n) is int and 0 <= n <= 2**53 - 1)
    return n


def _latest(rows):
    last = {}
    for row in rows:
        kind, data = row["kind"], row["data"]
        _require(kind in _ALLOWED and _count(data.get("day_credit", 0)) == 0)
        if kind == "checkpoint":
            _require(data["status"] == "NO_PREDICTION")
        elif kind == "backup_audit":
            _require(data["status"] == "INDEPENDENT_COPY_UNVERIFIED")
        elif kind == "minute_gap":
            _require(data["status"] == "NO_APPROVED_MINUTE_SOURCE"
                     and data["ofi_mode"] == "MISSING" and data.get("released", False) is False)
            if "as_of" in data:
                _require(instant(data["as_of"]) <= instant(row["recorded_at"]))
        elif kind in ("registration", "close_receipt"):
            forward_session.verify_observation_window(row)
        last[kind] = row
    _require({"registration", "source_run", "news_run", "minute_gap", "safety"} <= last.keys())
    return last


def _scope(row, now):
    data = row["data"]
    report, plans = data["report"], data["plans"]
    start = report["first_day"]
    earlier = report["as_of"]
    _require(instant(earlier) <= instant(row["recorded_at"])
             and data["registration_digest"] == live_streak.registry_pin(plans))
    args = dict(plans=plans, records={}, first_day=start,
                calendar_available_at=data["calendar_available_at"])
    original = live_streak.summarize(**args, through=report["through"], as_of=earlier)
    _require(canonical(original) == canonical(report))
    today = instant(now).astimezone(ET).date().isoformat()
    target = date.fromisoformat(start)
    session, = calendar_rows(target, target, available_at=data["calendar_available_at"])
    _require(instant(now) < instant(session["open_at"]))
    current = live_streak.summarize(**args, through=today, as_of=now)
    _require(current["status"] == ("NOT_STARTED" if today < start else "OPEN_SESSION")
             and current["closed"] == [] and current["registry_verified"] is False
             and current["system"]["status"] == "UNVERIFIED_REGISTRY"
             and current["system"]["missing_targets"] == []
             and current["system"]["total"] == current["system"]["current"] == 0)
    masks = {frozenset(p["instrument_ids"]) for p in plans.values()}
    _require(len(masks) == 1)
    return start, masks.pop(), session["open_at"]


def _history(row, history_root, prices_root, symbols):
    data = row["data"]
    result = history_panel.audit_history_panel(history_root, prices_root, **data["params"])
    _require(canonical(data["results"]) == canonical(result)
             and result["eligible"] is False and result["adjusted"] is False
             and result["point_in_time"] is False and result["sectors"].keys() == symbols
             and instant(result["as_of"]) <= instant(row["recorded_at"]))
    rows = result["symbols"].values()
    # A missing file cannot silently reduce the denominator on the dashboard.
    sizes = [r["history"]["count"] for r in rows]
    return dict(symbols=len(sizes), min_days=min(sizes), max_days=max(sizes),
                matched=sum(r["matched"] for r in rows),
                total=sum(r["daily"]["count"] for r in rows))


def _manifest(root, groups):
    root = private_dir(Path(root))
    files = {}
    for group in groups.values():
        for key, pin in group.items():
            path = Path(key)
            _require(key and key not in files and not path.is_absolute() and str(path) == key
                     and ".." not in path.parts and key != "." and "\\" not in key
                     and type(pin) is str and re.fullmatch("[0-9a-f]{64}", pin))
            # lstat every prefix, including nested folders. Do not follow aliases,
            # even if a link happens to point at another registered input.
            folder = root
            for part in path.parts[:-1]:
                folder /= part
                _require(stat.S_ISDIR(folder.lstat().st_mode))
            file = folder / path.name
            _require(stat.S_ISREG(file.lstat().st_mode))
            files[key] = private_read(file, pin)
    return files


def _route(merged, channel, counts, attempts):
    summary = merged["summary"][channel]
    failed = summary["failures"]
    _require(failed <= attempts)
    bodies = [r["item"] for r in merged["routes"][channel]["records"] if r["observation"] == "body"]
    full = sum(item["coverage"] == "complete" for item in bodies)
    return dict(planned=len(counts), covered=sum(n > 0 for n in counts),
                attempts=attempts, failed=failed, full=full, partial=len(bodies) - full,
                leads=summary["leads"], admitted=merged["admitted"])


def _verified_coverage(assessed):
    """Use request-level denominators and current revisions only."""
    def summary(data):
        names = ("planned", "covered", "attempts", "failed", "full", "partial", "leads")
        return dict({k: data[k] for k in names}, admitted=0)
    a, w = assessed["apple"], assessed["web"]
    def ms(value):
        return None if value is None else round(value * 1000)
    span = dict(apple_ms=ms(a["elapsed_seconds"]), web_ms=ms(w["elapsed_seconds"]),
                wall_ms=ms(assessed["wall_seconds"]), overlap_ms=ms(assessed["overlap_seconds"]),
                active_ms=ms(assessed["overlap_active_seconds"]),
                inquiries=w["search"]["attempts"], empty=w["search"]["failed"],
                opens=w["open"]["attempts"], blocked=w["open"]["failed"],
                conflicts=a["timing_conflicts"], bodies=a["body_publishers"])
    return summary(a), summary(w), span


def _news(row, root, apple_key, web_key, merged_key, trace_key=None):
    files = _manifest(root, row["data"]["routes"])
    _require(len({apple_key, web_key, merged_key}) == 3)
    apple, web, merged = (decode(files[k]) for k in (apple_key, web_key, merged_key))
    _require(instant(merged["cutoff"]) <= instant(row["recorded_at"]))
    raw = {digest(v): v for v in files.values()}
    channels = news_routes.APPLE, news_routes.WEB
    routes = [merged["routes"][key] for key in channels]
    replay = news_routes.merge_routes(*(raw[r["sha256"]] for r in routes), cutoff=merged["cutoff"],
                                      failures=[f for route in routes for f in route["failures"]])
    _require(canonical(replay) == canonical(merged) and replay["admitted"] == 0
             and canonical(row["data"]["access"]) == canonical(replay["summary"]))
    if trace_key is not None:
        _require(trace_key not in (apple_key, web_key, merged_key))
        metrics = assess_run(replay, apple=apple, web=web, trace=files[trace_key], at=merged["cutoff"])
        _require(_count(row["data"]["web_attempts"]) == metrics["web"]["attempts"])
        return _verified_coverage(metrics)
    _require(type(apple["first_view"]) is list and len(apple["first_view"]) == 7)
    views = [_count(r["story_cards"]) for r in apple["first_view"]]
    groups = [source["requests"] for source in web.values()]
    _require(all(type(requests) is list for requests in groups))
    hits = [sum(_count(r["url_count"]) for r in requests) for requests in groups]
    return (_route(replay, channels[0], views, _count(apple["body_attempts"])),
            _route(replay, channels[1], hits, sum(map(len, groups))), None)


def _safety(row, symbols, book, seals, confirmation):
    _require(type(confirmation["seal_pin"]) is str
             and confirmation["before"] is None and confirmation["in_time"] is True
             and _count(confirmation["anchor"]["count"]) == row["seq"])
    sealed = forward_session.verified_seal(private_dir(Path(seals)), confirmation=confirmation, book=book)
    _require(canonical(sealed) == canonical(row))
    data = row["data"]
    at, journal = data["as_of"], data["journal"]
    end = instant(at)
    day = end.astimezone(ET).date()
    _require(end <= instant(row["recorded_at"]) and journal["session"] == day.isoformat()
             and journal["unexpected"] == [] and journal["backup_verified"] is False
             and _count(journal["effective_sessions"]) == 0)
    session, = calendar_rows(day, day, available_at=at)
    grid = slot_schedule(session, slot_minutes=2, as_of=at)
    pairs = {(s, instant(t).isoformat()) for t in grid if instant(t) <= end for s in symbols}
    missing, withheld = journal["missing"], journal["withheld"]
    _require(pairs and type(missing) is list and type(withheld) is list
             and _count(journal["expected_count"]) == len(pairs) == len(missing) + len(withheld)
             and all(type(pair) is list and len(pair) == 2 for pair in missing + withheld)
             and {tuple(pair) for pair in missing + withheld} == pairs)
    counts = dict(expected=len(pairs), missing=len(missing), withheld=len(withheld),
                  observed=len(withheld))
    _require(canonical(data["counts"]) == canonical(counts))
    return dict(counts, as_of=at, observed=0, anomalous=0)


def project(book, *, anchor, history_root, prices_root, news_root, apple_key, web_key, merged_key,
            seals, confirmation, trace_key=None):
    """Read a draft under an external book anchor and the latest independent safety seal."""
    stage = "BOOK"
    try:
        book = Path(book)
        rows = live_book.read(book, anchor=anchor)
        last = _latest(rows)
        stage = "DRAFT"
        started = timestamp()
        start, symbols, opening = _scope(last["registration"], started)
        stage = "HISTORY"
        history = _history(last["source_run"], history_root, prices_root, symbols)
        stage = "NEWS"
        apple, web, timing = _news(last["news_run"], news_root, apple_key, web_key, merged_key,
                                   trace_key)
        stage = "SAFETY"
        slots = _safety(last["safety"], symbols, book, seals, confirmation)
        stage = "CUTOFF"
        live_book.read(book, anchor=anchor)
        now = timestamp()
        _require(instant(rows[-1]["recorded_at"]) <= instant(started) <= instant(now) < instant(opening)
                 and instant(confirmation["synced_at"]) <= instant(now))
        if instant(started).astimezone(ET).date() != instant(now).astimezone(ET).date():
            _scope(last["registration"], now)
        report = dict(as_of=now, target_day=start, collection_days=0, baseline_days=0,
                      paired_days=0, common_days=0, streak=0, slots=slots, history=history,
                      apple=apple, web=web, gates=dict(minutes=False, ofi=False, prior=False,
                                                      model=False, backup=None))
        if timing is not None:
            report["timing"] = timing
        return report
    except (ValueError, TypeError, KeyError, IndexError, OSError, AttributeError, ArithmeticError,
            RuntimeError):
        raise ValueError("FORWARD_PROJECTION_" + stage) from None
