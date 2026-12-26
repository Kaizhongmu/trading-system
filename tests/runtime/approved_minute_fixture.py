"""Disposable arithmetic inputs only. No request, clock read or live journal."""

from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from tempfile import gettempdir
from unittest.mock import patch

from trading_system import minute_intake
from trading_system.core import canonical, check, decode, digest, instant
from trading_system.health import Guard
from trading_system.runtime import minute_bridge as bridge
from trading_system.runtime.minute_producer_source import _packet
from trading_system.shadow_exchange import private_dir, private_read, store_new
from trading_system.slots import MINUTE
from trading_system.trading_clock import calendar_rows


def prepare(home, daily):
    """Set up one temporary M3 source for the uppercase application fixture."""
    if __package__:
        from .test_approved_daily import part2_args
    else:
        from test_approved_daily import part2_args

    home = private_dir(Path(home).resolve())
    check(
        any(p.resolve() in home.parents for p in (Path(gettempdir()), Path("/tmp")))
        and daily["sources"]["batch"]["run_id"] == "arithmetic-only"
        and daily["session"]["session_date"] == "2026-03-31",
        "FIXTURE_ONLY",
    )
    args = part2_args(daily)
    day = daily["session"]
    feeds = args["factor_review"]["feeds"]
    root = private_dir(home / "m3-minute-fixture", create=True)
    info = root.stat()
    plan = dict(
        location=digest(canonical([str(root), info.st_dev, info.st_ino])),
        run_id="fixture-only",
        reviewer="fixture-qa",
        purpose="LIVE-01/minute-shadow",
        calendar_version=day["calendar_version"],
        session_date=day["session_date"],
        calendar_available_at=day["available_at"],
        approved_at=args["as_of"],
        valid_until=(instant(day["close_at"]) + timedelta(minutes=1)).isoformat(),
        code_version="fixture",
        data_version="fixture",
        feeds={},
    )
    for name, kind in (
        ("equity", "equity"),
        ("market", "market_index"),
        ("sector", "sector_index"),
    ):
        source = feeds[name]
        plan["feeds"][source["instrument_id"]] = dict(
            kind=kind,
            exchange=day["exchange"],
            venue_scope=source["venue_scope"],
            source_ref=source["source_ref"],
            adjustment_version=source["adjustment_version"],
            sector=feeds["sector"]["instrument_id"] if name == "equity" else None,
        )
    pin = store_new(root / "approval.json", canonical(plan))
    profile = {day["session_date"]: dict(root=str(root), approval_pin=pin)}
    store_new(home / "minutes.json", canonical(profile))
    return root, pin


@lru_cache(maxsize=8)
def _receiver(root, pin):
    # A single stateful test receiver per disposable day, including across Book reopens.
    return minute_intake.MinuteReceiver(root, approval_pin=pin, guard=Guard({}))


def _wrap(item, plan, pin, session, symbol, end):
    """Require a byte-for-byte round trip from the model input through the real adapter."""
    raw = item["raw"].encode()
    bar = decode(raw)
    check(digest(raw) == item["sha256"] and instant(item["frozen_at"]) == end, "FIXTURE_BAR")
    export = {
        k: bar[k]
        for k in (
            "kind",
            "source_ref",
            "venue_scope",
            "currency",
            "price_basis",
            "adjustment_version",
            "corporate_action_as_of",
            "halt_status",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "vwap",
            "spread_bps",
        )
    }
    export.update(
        symbol=symbol,
        fixture=True,
        is_final=True,
        is_backfill=False,
        exchange=session["exchange"],
        start=bar["bar_start"],
        end=bar["bar_end"],
        published_at=bar["bar_end"],
    )
    name, payload, envelope = _packet(
        canonical(export),
        symbol,
        plan,
        pin,
        session,
        end,
        True,
        end,
        end,
    )
    check(payload == raw, "FIXTURE_ROUND_TRIP")
    return name, payload, envelope


def deliver(root, pin, feed, settings, evaluation, *, expected="MINUTE_ONLY"):
    """Advance to this slot with original closed minutes. Repeats return no new reports."""
    check(feed.book.mode == "fixture" and expected in ("MINUTE_ONLY", "PARTIAL_MINUTE"), "FIXTURE_ONLY")
    plan = decode(private_read(root / "approval.json", pin))
    check(plan["run_id"] == "fixture-only", "FIXTURE_ONLY")
    symbols = bridge._selection(plan, settings)
    stop = evaluation["at"]
    day = instant(stop).date()
    (session,) = calendar_rows(
        day,
        day,
        available_at=plan["calendar_available_at"],
        exchange=plan["feeds"][symbols[0]]["exchange"],
    )
    opened = instant(session["open_at"])
    columns = evaluation["delivery"]["minutes"]
    count = (instant(stop) - opened) // MINUTE
    check(
        count > 0
        and set(columns) == {"equity", "market", "sector"}
        and all(len(rows) == count for rows in columns.values()),
        "FIXTURE_GAP",
    )
    previous = feed.minutes(settings, stop, plan["session_date"], stop)
    reports = []
    for i in range(count):
        batch = [columns[key][i] for key in ("equity", "market", "sector")]
        end = instant(decode(batch[0]["raw"].encode())["bar_end"])
        check(end == opened + (i + 1) * MINUTE, "FIXTURE_CLOCK")
        if i < len(previous[symbols[0]]):
            for symbol, item in zip(symbols, batch):
                old = previous[symbol][i]
                check(
                    old["approval"] == pin
                    and old["bar_hash"] == item["sha256"] == digest(item["raw"].encode()),
                    "FIXTURE_CHANGED",
                )
            if i == count - 1:
                repeated = bridge.pull(
                    feed, root, at=end.isoformat(), settings=settings, approval_pin=pin
                )
                check(repeated["duplicate"] and not repeated["rows"], "FIXTURE_DUPLICATE")
            continue
        packets = [_wrap(item, plan, pin, session, symbol, end) for symbol, item in zip(symbols, batch)]
        pins = set()
        for name, payload, envelope in packets:
            store_new(root / (name + ".bar"), payload)
            pins.add(store_new(root / (name + ".envelope"), envelope))
        with patch.object(minute_intake, "_now", return_value=end):
            received = bridge.receive(
                _receiver(root, pin), end=end.isoformat(), verified_packets=pins, fixture=True
            )
        check(received["status"] == expected, "FIXTURE_RECEIVE")
        report = bridge.pull(feed, root, at=end.isoformat(), settings=settings, approval_pin=pin)
        check(report["status"] == expected and report["rows"] == 3, "FIXTURE_IMPORT")
        reports.append(report)
    return reports
