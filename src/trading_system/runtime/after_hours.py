"""Agent 3 after-hours receipts. Never change the regular-session bar or an outcome."""
from __future__ import annotations

from datetime import date
from math import isclose

from ..core import canonical, check, decode, digest, instant
from ..observations import checked_bar, log_bps
from ..trading_clock import calendar_rows
from .book import ticker
from .integrity import adjustment_kind


def validate_post(row):
    """A closed, cumulative slice starting at the true exchange close."""
    allowed = {"symbol", "day", "source", "kind", "record", "available_at", "fixture", "upstream_at"}
    check(set(row) <= allowed and row["kind"] == "post", "POST_FIELDS")
    symbol, day, source = ticker(row["symbol"]), row["day"], row["source"]
    received = row["available_at"]
    upstream = row.get("upstream_at", received)
    check(instant(upstream) <= instant(received), "POST_CLOCK")
    observed = row["record"]
    trading = date.fromisoformat(day)
    (session,) = calendar_rows(trading, trading, available_at=upstream)
    check(day == session["session_date"] and session["close_at"], "NOT_SESSION")
    checked_bar(observed, session, upstream, after_hours=True)
    check(
        observed["instrument_id"] == symbol
        and observed["source_ref"] == source
        and source.strip()
        and len(source) <= 256
        and observed["venue_scope"].strip()
        and observed["currency"] == "USD",
        "POST_SCOPE",
    )
    # One local file can carry several original revisions of the same
    # slice. Keep all of them, including conflicting prints at one clock.
    stop = instant(observed["bar_end"]).isoformat(timespec="microseconds") + "/" + digest(canonical(row))
    return symbol, day, stop


def _observation(bar):
    """Compare the values of a validated observation, keeping both original receipts."""
    comparable = dict(bar)
    for k in ("bar_start", "bar_end", "received_at", "available_at", "corporate_action_as_of"):
        comparable[k] = instant(bar[k])
    comparable["missing_fields"] = sorted(bar["missing_fields"])
    return comparable


def _attach(daily, items, cutoff):
    # Only comparable regular and after-hours prices produce an observation.
    candidates = {}
    for sha, row in items:
        bar = row["record"]
        if not (
            daily["source"] == row["source"]
            and daily.get("currency") == bar["currency"]
            and daily.get("venue_scope") == bar["venue_scope"]
            and daily.get("instrument_kind", "equity") == "equity"
            and adjustment_kind(daily) == "adjusted"
            and daily.get("adjustment_version") == bar["adjustment_version"]
        ):
            continue
        # Rank cumulative slices by end, then by the source revision time.
        # A retransmitted old print does not become a new revision.
        rank = (instant(bar["bar_end"]), instant(bar["available_at"]))
        candidates.setdefault(rank, []).append((sha, row))
    if not candidates:
        return dict(daily, post_gap="POST_SCOPE")
    freshest = candidates[max(candidates)]
    result = {k: v for k, v in daily.items() if not k.startswith("post_")}
    # In local receipt order. ISO offset spelling, equivalent JSON numbers
    # and the order of missing field names do not supersede an original.
    sha, row = freshest[0]
    bar = row["record"]
    first = _observation(bar)
    if any(_observation(other["record"]) != first for _, other in freshest[1:]):
        return dict(result, post_gap="POST_CONFLICT")
    value = log_bps(daily["close"], bar["close"])
    # Only compare a legacy observation that was eligible at this cutoff.
    # log(end / start) and log(end) - log(start) may differ by a few ulps.
    # This absolute bound matches the display check, never the source prices.
    existing = daily.get("post_at", daily["available_at"])
    if existing and daily.get("post_bps") is not None:
        try:
            known = instant(existing)
        except (TypeError, ValueError):
            return dict(result, post_gap="POST_CONFLICT")
        if instant(bar["bar_start"]) < known <= cutoff and not isclose(
            daily["post_bps"], value, rel_tol=0, abs_tol=1e-8
        ):
            return dict(result, post_gap="POST_CONFLICT")
    result.update(
        post_bps=value,
        post_at=row["available_at"],
        post_input=dict(
            symbol=row["symbol"],
            day=row["day"],
            start=bar["bar_start"],
            end=bar["bar_end"],
            close=bar["close"],
            source=bar["source_ref"],
            venue_scope=bar["venue_scope"],
            edition=bar["adjustment_version"],
            currency=bar["currency"],
            received_at=bar["received_at"],
            available_at=bar["available_at"],
            upstream_at=row.get("upstream_at", row["available_at"]),
            transport_at=row["available_at"],
            sha256=sha,
        ),
    )
    return result


def for_research(feed, panel, at):
    """Join only the as-of Agent 3 view. Leave the original price panel untouched."""
    if not panel:
        return panel
    cutoff = instant(at)
    rows = feed.db.execute(
        """SELECT day,symbol,sha,data FROM inputs WHERE kind='post'
        AND day>=? AND day<=? AND ready<=? ORDER BY ready,sha""",
        (min(panel), max(panel), cutoff.isoformat(timespec="microseconds")),
    )
    groups = {}
    for day, symbol, sha, data in rows:
        regular = panel.get(day, {}).get(symbol)
        if regular and regular.get("kind") == "daily":
            groups.setdefault((day, symbol), []).append((sha, decode(data)))
    if not groups:
        return panel
    joined = {**panel}
    for (day, symbol), items in groups.items():
        if joined[day] is panel[day]:
            joined[day] = dict(panel[day])
        regular = panel[day][symbol]
        linked = _attach(regular, items, cutoff)
        if evidence := linked.get("post_input"):
            from .restrictions import window_interrupted

            if window_interrupted(
                feed, symbol, day, at, instant(evidence["start"]), instant(evidence["end"])
            ):
                linked = dict(
                    {k: v for k, v in regular.items() if not k.startswith("post_")},
                    post_gap="POST_INTERRUPTED",
                )
        joined[day][symbol] = linked
    return joined


def after_close(feed, regular, at):
    """A later observation against the original close, separate from the sealed label."""
    day, symbol = regular["day"], regular["symbol"]
    joined = for_research(feed, {day: {symbol: regular}}, at)[day][symbol]
    if joined.get("post_gap"):
        return dict(post_close=dict(reason=joined["post_gap"]))
    if not joined.get("post_input"):
        return {}
    return dict(
        post_close=dict(
            symbol=symbol,
            day=day,
            regular_close=regular["close"],
            regular_at=regular["available_at"],
            available_at=max(regular["available_at"], joined["post_at"], key=instant),
            bps=joined["post_bps"],
            evidence=joined["post_input"],
        )
    )
