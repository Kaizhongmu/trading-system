"""Explicit one-shot source maintenance. No scheduling, publication or plan writes."""
from copy import deepcopy
from datetime import date, datetime, timedelta
from http.client import HTTPException
from pathlib import Path

from . import desk_inputs, market_feed, symbol_status
from .core import ET, check, decode, instant
from .shadow_exchange import private_dir, private_read
from .trading_clock import calendar_rows


def _now():
    return datetime.now(ET).isoformat()


def _sessions(stamp, version):
    local = instant(stamp).astimezone(ET)
    day = local.date()
    rows = calendar_rows(max(date(2025, 1, 1), day - timedelta(days=170)), day,
                         available_at=stamp)
    check(rows[-1]["calendar_version"] == version, "CALENDAR_VERSION")
    days = [r["session_date"] for r in rows if r["open_at"]
            and (r is not rows[-1] or local >= instant(r["close_at"]))]
    check(days, "CALENDAR_RANGE")
    return days


def _issue(receipt, days):
    if receipt["status"] != "ok":
        return receipt["error"]
    dates = [bar["date"] for bar in receipt["bars"]]
    if not dates or dates[-1] != days[-1]:
        return "TARGET_MISSING"
    if dates != days[-len(dates):]:
        return "DAILY_GAP"
    return None


def _pending(target, stamp):
    """The calendar can advance before the existing raw-feed admission gate."""
    local = instant(stamp).astimezone(ET)
    return target == local.date().isoformat() and local < market_feed.daily_gate(target)


def _daily(data, days, stamp, online):
    rows = {}
    stop = None
    pending = _pending(days[-1], stamp)
    for symbol in sorted([*data["groups"], *data["funds"]]):
        receipt = market_feed.load_latest(symbol, "1d", data["prices"], as_of=stamp)
        initial = error = _issue(receipt, days)
        attempted = False
        if pending and initial in (None, "NO_RECEIPT", "TARGET_MISSING", "DAILY_GAP"):
            error = "DAILY_WINDOW_PENDING"
        elif online and initial in ("NO_RECEIPT", "TARGET_MISSING", "DAILY_GAP"):
            checked = _now()
            check(instant(checked) < instant(data["review"]["valid_until"]), "STALE_RESEARCH")
            check(instant(stamp) <= instant(checked), "REFRESH_CLOCK")
            check(_sessions(checked, data["params"]["calendar_version"])[-1] == days[-1],
                  "SESSION_CHANGED")
            if stop:
                error = stop
            else:
                attempted = True
                receipt = market_feed.fetch(symbol, "1d", data["prices"])
                error = _issue(receipt, days)
                if error in ("HTTP_429", "HTTP_401", "HTTP_403", "TLS_CERTIFICATE",
                             "NETWORK", "STORAGE"):
                    stop = "SOURCE_SUSPENDED"
        bars = receipt["bars"]
        rows[symbol] = dict(status="unknown" if error else "ok", error=error,
                            cache_issue=initial, attempted=attempted, source=market_feed.HOST,
                            timeout_seconds=15, request_seconds=receipt.get("request_seconds"),
                            latest_session=bars[-1]["date"] if bars else None,
                            receipt_id=receipt.get("receipt_id"),
                            available_at=receipt.get("available_at"))
    return rows


def _capture(plan, vault, name, expected):
    plan.pop("directory", None)
    try:
        batch = symbol_status.capture(vault)
    except (ValueError, OSError, HTTPException) as exc:
        reason = "CAPTURE_FAILED"
        if isinstance(exc, TimeoutError):
            reason = "TIMEOUT"
        elif isinstance(exc, ValueError) and str(exc) in ("RSS_RATE", "HTTP_FAILURE",
                                                         "RESPONSE_SIZE", "PRIVATE_ROOT"):
            reason = str(exc)
        return dict(status="unknown", rows=[], issues=[reason])
    plan["directory"] = [name, batch]
    return symbol_status.review(vault, batch, expected, as_of=_now())


def _run(path, pin, online, directory):
    stamp = _now()
    data = desk_inputs.load_plan(path, pin, stamp)
    plan = deepcopy(data["plan"])
    if online:
        check("refresh" not in plan, "USE_ORIGINAL_PLAN")
    days = _sessions(stamp, data["params"]["calendar_version"])
    if online:
        if "directory" in plan:
            name, _ = plan["directory"]
            check(directory is None or directory == name, "DIRECTORY_CHANGE")
        else:
            name = directory
        vault = private_dir(desk_inputs.inside(path.parent, name))
        check(vault not in (data["prices"], data["output"],
                            desk_inputs.inside(path.parent, plan["candidates"])), "DIRECTORY_SCOPE")
    daily = _daily(data, days, stamp, online)
    screen = data["screen"]
    if online:
        check(instant(_now()) < instant(data["review"]["valid_until"]), "STALE_RESEARCH")
        expected = {s: s in data["funds"] for s in daily}
        screen = _capture(plan, vault, name, expected)
    finished = _now()
    check(instant(stamp) <= instant(finished) < instant(data["review"]["valid_until"]),
          "REFRESH_CLOCK")
    issues = []
    if days[-1] != _sessions(finished, data["params"]["calendar_version"])[-1]:
        issues.append("SESSION_CHANGED")
    if any(row["error"] for row in daily.values()):
        issues.append("DAILY_INCOMPLETE")
    if screen["status"] != "screened" or screen["issues"]:
        issues.append("DIRECTORY_UNRESOLVED")
    return dict(mode="refresh" if online else "offline", plan=plan, started_at=stamp,
                finished_at=finished, target_session=days[-1], daily=daily, issues=issues,
                directory=dict(screen, attempted=online, source="www.nasdaqtrader.com",
                               timeout_seconds=12))


def check_once(path, pin):
    """Read pinned inputs and cached evidence only, as of the invocation."""
    return _run(Path(path), pin, False, None)


def refresh_once(path, pin, *, directory=None):
    """Fetch missing daily receipts and one new screen into existing private vaults."""
    return _run(Path(path), pin, True, directory)


def bind_refresh(root, plan, symbols, version, now):
    """Verify the original input set. Never authorize a new universe by refreshing."""
    report = plan["refresh"]
    name, pin = report["origin"]
    check(type(pin) is str and len(pin) == 64, "REFRESH_PARENT")
    parent = decode(private_read(desk_inputs.inside(root, name), pin))
    base = dict(parent)
    old = base.pop("directory", None)
    new = plan.get("directory")
    check("refresh" not in parent and report["mode"] == "refresh"
          and base == {k: v for k, v in plan.items() if k not in ("directory", "refresh")}
          and (not old or not new or old[0] == new[0]), "REFRESH_PARENT")
    started, finished = report["started_at"], report["finished_at"]
    check(instant(parent["report_through"]) <= instant(started) <= instant(finished)
          <= instant(now), "REFRESH_CLOCK")
    wanted = _sessions(started, version)[-1]
    check(report["target_session"] == wanted and all(
        _sessions(stamp, version)[-1] == wanted for stamp in (finished, now)), "SESSION_CHANGED")
    directory = report["directory"]
    check(directory["attempted"] is True and directory["source"] == "www.nasdaqtrader.com"
          and (directory["status"] == "unknown" or
               (new and directory["status"] == "screened" and
                directory["batch_id"] == new[1] and
                instant(started) <= instant(directory["sealed_at"]) <= instant(finished))),
          "REFRESH_DIRECTORY")
    check(set(report["daily"]) == set(symbols), "REFRESH_SET")
    for row in report["daily"].values():
        if _pending(wanted, started):
            check(row["status"] == "unknown" and row.get("attempted") is False
                  and row["error"] == ("DAILY_WINDOW_PENDING" if row.get("cache_issue") in
                  (None, "NO_RECEIPT", "TARGET_MISSING", "DAILY_GAP") else row["cache_issue"]),
                  "REFRESH_PENDING")
        check(row["source"] == market_feed.HOST and
              ((row["status"] == "unknown" and type(row["error"]) is str and row["error"])
               or (row["status"] == "ok" and row["error"] is None and row["receipt_id"]
                   and row["latest_session"] == wanted
                   and instant(row["available_at"]) <= instant(finished))), "REFRESH_QUOTE")
    return report


def selected_daily(symbol, prices, stamp, report):
    """Only use a receipt seen in this check. Any failure leaves a gap."""
    if report is None:
        return market_feed.load_latest(symbol, "1d", prices, as_of=stamp)
    item = report["daily"][symbol]
    if item["error"]:
        return dict(status="error", error=item["error"], bars=[])
    receipt = market_feed.load_latest(symbol, "1d", prices, as_of=report["finished_at"])
    if (receipt["status"] != "ok" or receipt["receipt_id"] != item["receipt_id"]
            or receipt["available_at"] != item["available_at"] or not receipt["bars"]
            or receipt["bars"][-1]["date"] != report["target_session"]):
        return dict(status="error", error="REFRESH_CHANGED", bars=[])
    return receipt
