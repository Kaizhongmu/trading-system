"""Private historical OHLCV, observed late. Never substitute a bar clock for a live receipt."""
from __future__ import annotations

from collections import Counter
from functools import lru_cache
from datetime import date, timedelta

from ..core import ET, canonical, check, decode, digest, instant
from .. import market_feed, split_sample
from ..shadow_exchange import private_dir, private_read
from .book import selection
from ..trading_clock import calendar_rows
from .clock import calendar, SCHEDULE_NOTICE
from .inputs import names
from ..slots import MINUTE

VERSION = "research-bars/1"
LAG = timedelta(seconds=1)


def _groups(home):
    folder = home / "历史行情"
    if not (folder / "groups.json").exists():
        return {}
    raw = private_read(private_dir(folder) / "groups.json")
    catalog = decode(raw)
    check(
        len(raw) <= 65536 and catalog["version"] == VERSION and 0 < len(catalog["groups"]) <= 50,
        "BAR_CATALOG",
    )
    result = {}
    for item in catalog["groups"]:
        config = selection(**item["settings"])
        scope = names(config)
        check(set(item["minute"]) == set(scope[:3]) and set(item["daily"]) == set(scope), "BAR_GROUP")
        check(config == item["settings"] and scope[0] not in result, "BAR_GROUP")
        result[scope[0]] = (digest(canonical([VERSION, item])), item)
    return result


@lru_cache(maxsize=18)
def _bounds(folder, symbol, pin):
    # A menu hint only. The actual run always reopens the exact source versions.
    ticks = split_sample.read_sample(folder, symbol, pin)["1min"]
    return frozenset(t.date().isoformat() for t in ticks if 570 <= t.hour * 60 + t.minute < 960)


def available(home):
    choices = []
    try:
        groups = _groups(home)
    except (TypeError, ValueError, OSError, KeyError):
        return choices
    for symbol, (ref, g) in groups.items():
        try:
            shared = frozenset.intersection(
                *(_bounds(home / "历史行情" / "samples", s, p) for s, p in g["minute"].items())
            )
            if shared:
                choices.append(
                    dict(
                        symbol=symbol,
                        ref=ref,
                        market=g["settings"]["market"],
                        sector=g["settings"]["sector"],
                        first=min(shared),
                        last=max(shared),
                    )
                )
        except (TypeError, ValueError, OSError, KeyError):
            continue
    return choices


def choose(home, symbol, ref, saved):
    groups = _groups(home)
    check(symbol in groups and groups[symbol][0] == ref, "BAR_GROUP_CHANGED")
    settings = groups[symbol][1]["settings"]
    if saved and names(saved) == names(settings):
        return selection(**saved)
    return selection(**settings)


def _record(kind, symbol, session, finished, source, receipt, actual, values, ref):
    ready = finished + LAG
    check(finished <= instant(actual), "BAR_RECEIPT_CLOCK")
    return dict(
        kind=kind,
        symbol=symbol,
        day=session,
        source=source,
        receipt=receipt,
        available_at=ready.isoformat(),
        archive_received_at=actual,
        bar_clock=VERSION,
        bar_catalog=ref,
        **{k: float(values[k]) for k in ("open", "high", "low", "close", "volume")},
    )


def study_receipts(plan):
    """Only a single sealed study may authorize a virtual receipt clock on reload."""
    bundle = (plan.get("sources") or {}).get("bar_study")
    warm = (plan.get("initialization") or {}).get("bar_study")
    if bundle is None and warm is None:
        return None, {}
    check(
        type(bundle) is dict
        and canonical(bundle) == canonical(warm)
        and bundle.get("version") == VERSION
        and bundle.get("actual_latency") is False
        and bundle.get("seconds_after_close") == LAG.seconds
        and bundle.get("production") is bundle.get("orders") is False
        and bundle.get("shadow_credit") == 0
        and type(bundle.get("ref")) is str
        and plan.get("scope") == "isolated"
        and not (plan.get("initialization") or {}).get("price_study"),
        "BAR_MODE",
    )
    origins = {(x["kind"], x["symbol"]): x for x in bundle["sources"]}
    check(len(origins) == len(bundle["sources"]) > 0, "BAR_MODE")
    return bundle["ref"], origins


@lru_cache(maxsize=1100)
def _hours(day):
    key = date.fromisoformat(day)
    (session,) = calendar_rows(key, key, available_at=SCHEDULE_NOTICE)
    check(session["open_at"] and day == session["session_date"], "BAR_RECEIPT_CLOCK")
    return instant(session["open_at"]), instant(session["close_at"])


def check_origin(row, origins, as_of):
    source = origins.get((row["kind"], row["symbol"]))
    check(
        source
        and row["source"] == source["source"]
        and row["receipt"] == source["receipt"]
        and row["archive_received_at"] == source["received"]
        and row["adjustment"] == source["adjustment"]
        and instant(source["received"]) <= instant(as_of)
        and instant(row["available_at"]) - LAG <= instant(source["received"]),
        "BAR_RECEIPT_CLOCK",
    )
    opening, closing = _hours(row["day"])
    if row["kind"] == "minute":
        end = instant(row["end"])
        check(
            row["adjustment_version"] == source["digest"]
            and opening <= instant(row["start"]) == end - MINUTE
            and end <= closing
            and not (end - opening) % MINUTE
            and instant(row["available_at"]) == end + LAG,
            "BAR_RECEIPT_CLOCK",
        )
    else:
        check(
            row["kind"] == "daily"
            and row["date"] == row["day"]
            and instant(row["available_at"]) == closing + LAG,
            "BAR_RECEIPT_CLOCK",
        )


def ingest(feed, home, settings, ref, *, as_of, last):
    """Use only regular-session bars known at the chosen virtual clock.

    The package and each inserted row retain the true, later receipt clock.
    No book, trades, cost estimate, original news receipt or live permission is inferred.
    """
    check(
        feed.book.mode == "replay" and not feed.db.execute("SELECT 1 FROM inputs LIMIT 1").fetchone(),
        "BAR_MODE",
    )
    groups = _groups(home)
    symbol = settings["symbol"]
    check(symbol in groups and groups[symbol][0] == ref, "BAR_GROUP_CHANGED")
    _, g = groups[symbol]
    check(names(settings) == names(g["settings"]), "BAR_GROUP_CHANGED")
    folder = private_dir(home / "历史行情")
    sessions = {
        x["session_date"]: (instant(x["open_at"]).astimezone(ET), instant(x["close_at"]).astimezone(ET))
        for x in calendar(last, last)
        if x["session_date"] <= last and x["open_at"]
    }
    identity = dict(
        version=VERSION,
        ref=ref,
        seconds_after_close=LAG.seconds,
        actual_latency=False,
        coverage_scope="session",
        shadow_credit=0,
        sources=[],
        counts={},
        daily={},
        production=False,
        orders=False,
    )
    with feed.book.transaction():
        for s in names(settings):
            daily = market_feed.load_latest(s, "1d", folder / "days", as_of=as_of)
            check(
                daily.get("status") == "ok"
                and daily["receipt_id"] == g["daily"][s]
                and daily["adjustment"] == "raw"
                and instant(daily["available_at"]) <= instant(as_of),
                "BAR_DAILY_RECEIPT",
            )
            seen = 0
            for bar in daily["bars"]:
                day = bar["date"]
                if day > last:
                    continue
                check(day in sessions, "BAR_DAILY_SESSION")
                row = _record(
                    "daily",
                    s,
                    day,
                    sessions[day][1],
                    daily["source"],
                    daily["receipt_id"],
                    daily["available_at"],
                    bar,
                    ref,
                )
                feed._store(dict(row, adjustment="raw", date=day), received=as_of, bar_ref=ref)
                seen += 1
            identity["daily"][s] = seen
            identity["sources"].append(
                dict(
                    symbol=s,
                    kind="daily",
                    source=daily["source"],
                    receipt=daily["receipt_id"],
                    digest=daily["sha256"],
                    received=daily["available_at"],
                    adjustment="raw",
                )
            )
            if s not in g["minute"]:
                continue
            receipt = g["minute"][s]
            sample = split_sample.read_sample(folder / "samples", s, receipt)
            m = sample["meta"]
            check(
                instant(m["stored_at"]) <= instant(as_of)
                and m["permission"] == "private_evaluation"
                and m["kind"] == ("stock" if s == symbol else "etf"),
                "BAR_MINUTE_RECEIPT",
            )
            count = Counter()
            for point, bar in sample["1min"].items():
                day = point.date().isoformat()
                if day not in sessions:
                    continue
                opening, closing = sessions[day]
                if not opening <= point < closing:
                    continue
                finish = point + MINUTE
                row = _record("minute", s, day, finish, m["source"], receipt, m["received_at"], bar, ref)
                feed._store(
                    dict(
                        row,
                        start=point.isoformat(),
                        end=finish.isoformat(),
                        adjustment=m["adjustment"],
                        adjustment_version=m["sha256"],
                    ),
                    received=as_of,
                    bar_ref=ref,
                )
                count[day] += 1
            identity["counts"][s] = dict(count)
            identity["sources"].append(
                dict(
                    symbol=s,
                    kind="minute",
                    source=m["source"],
                    receipt=receipt,
                    digest=m["sha256"],
                    received=m["received_at"],
                    adjustment=m["adjustment"],
                )
            )
        check(any(identity["counts"][symbol].values()), "NO_ARCHIVE_MINUTES")
    return identity
