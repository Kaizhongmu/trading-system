"""One-way delayed outcome writer, outside the inference path."""
from __future__ import annotations

from datetime import timedelta
from math import fsum
from statistics import mean

from ..core import canonical, check, digest, instant
from ..observations import log_bps, volume_ratio
from ..slots import HORIZON, MINUTE
from .daily_data import volume_window
from .integrity import adjustment_kind, basis, price_scope, scope_ok
from .restrictions import crosses, trade_spans, window_interrupted


def bind(record):
    return digest(canonical(record))


def _record(book, topic, key, label):
    """A late scheduler tick cannot move the input cutoff or backdate a new label."""
    cutoff = label["available_at"]
    check(instant(cutoff) <= instant(book.at), "LABEL_FROM_FUTURE")
    if instant(cutoff) < instant(book.at):
        label = dict(label, input_cutoff=cutoff, available_at=book.at)
    book.label(topic, key, label)


def _residual_fit(rows, prior):
    """Bivariate ridge about a separate peer center. No unregularized stock fit."""
    y, x, z = zip(*rows)

    def cov(a, b):
        a0, b0 = mean(a), mean(b)
        return fsum((i - a0) * (j - b0) for i, j in zip(a, b))

    a, b, c = cov(x, x), cov(x, z), cov(z, z)
    if not min(a, c) > 0:
        return None
    strength = 30 / len(rows)
    u, v = cov(y, x) + strength * a * prior[0], cov(y, z) + strength * c * prior[1]
    a, c = a * (1 + strength), c * (1 + strength)
    det = a * c - b * b
    return ((c * u - b * v) / det, (a * v - b * u) / det)


def _beta(settings, feed, dates, traded, event, symbol, prior_events):
    first = event["first_day"]
    public = event.get("first_published_at") or event.get("published_at")
    if not public or first not in traded:
        return None
    prior = traded[: traded.index(first)]
    if len(prior) < 61:
        return None
    skip = set()
    for e in prior_events:
        d = e["first_day"]
        if symbol in e["symbols"] and d in prior and instant(e["available_at"]) < instant(public):
            i = prior.index(d)
            skip.update(prior[i : i + 11])
    window = [d for d in prior[-60:] if d not in skip]
    if len(window) < 20:
        return None
    panel = feed.panel(settings, (instant(public) - timedelta(microseconds=1)).isoformat(), first)
    market, sector = settings["market"], settings["sector"]

    def rows(sym):
        out = []
        for day in window:
            prev = dates[day]["previous_session"]
            values = []
            for k in (sym, market, sector):
                a, b = panel.get(prev, {}).get(k), panel.get(day, {}).get(k)
                if not _observable(a, k, prev) or not _observable(b, k, day) or not _adjusted(a, b):
                    return []
                values.append(log_bps(a["close"], b["close"]))
            out.append(values)
        return out

    local = rows(symbol)
    peers = [r for sym in (settings["symbol"], *settings["peers"]) if sym != symbol and (r := rows(sym))]
    if not local or not peers:
        return None
    joint = [(mean(u[0] for u in group), group[0][1], group[0][2]) for group in zip(*peers)]
    center = _residual_fit(joint, (1.0, 0.0))
    fit = center and _residual_fit(local, center)
    if fit:
        return dict(
            market=fit[0],
            sector=fit[1],
            prior=list(center),
            window=window,
            first=prior[-60],
            excluded=sorted(skip.intersection(prior[-60:])),
            cutoff=public,
            panel=bind([local, peers]),
        )


def _adjusted(a, b):
    value = a.get("adjustment_version")
    return (
        a.get("symbol")
        and a["symbol"] == b.get("symbol")
        and scope_ok(a, a["symbol"], a.get("day"))
        and scope_ok(b, a["symbol"], b.get("day"))
        and price_scope(a) == price_scope(b)
        and isinstance(value, str)
        and value.strip()
        and value == b.get("adjustment_version")
        and adjustment_kind(a) == adjustment_kind(b) == "adjusted"
    )


def register_events(book, feed, settings, dates, events, at):
    """Preserve every revision. One immutable cohort of targets per event and symbol."""
    traded = [d for d, s in dates.items() if s["open_at"]]
    history = [x for _, x, _ in book.rows("event", at)]
    for event in sorted(events, key=lambda e: instant(e["available_at"])):
        check(instant(event["available_at"]) <= instant(at), "FUTURE_EVENT")
        version = bind(event)
        first_receipt = not book.read("event", version)
        if first_receipt:
            book.send("event", version, event)
        # An earlier list may have seen the news before this symbol was
        # selected. The event is global, its outcome windows are per symbol.
        first = event["first_day"]
        if first not in traded:
            continue
        for symbol in (settings["symbol"], *settings["peers"]):
            if symbol not in event["symbols"]:
                continue
            origin = bind([symbol, event["event_id"]])
            if book.read("event_origin", origin):
                continue
            beta = _beta(settings, feed, dates, traded, event, symbol, history)
            book.send(
                "event_origin",
                origin,
                dict(
                    event=event,
                    symbol=symbol,
                    beta=beta,
                    market=settings["market"],
                    sector=settings["sector"],
                ),
            )
            i = traded.index(first)
            for k, day in enumerate(traded[i : i + 11]):
                book.send("event_window", origin + "/" + str(k), dict(origin=origin, day=day, k=k))
        if first_receipt:
            history.append(event)


def _event_pair(feed, symbol, previous, day, at, version=None):
    """First two observable adjusted prints with the same identity and version."""
    first = {}
    for row in feed.prices(symbol, previous, at):
        if (
            _observable(row, symbol, previous)
            and adjustment_kind(row) == "adjusted"
            and (version is None or row.get("adjustment_version") == version)
        ):
            first.setdefault(canonical(price_scope(row)), row)
    pairs = []
    for row in feed.prices(symbol, day, at):
        old = first.get(canonical(price_scope(row)))
        if old and _observable(row, symbol, day) and _adjusted(old, row):
            pairs.append((old, row))
    return min(
        pairs, key=lambda pair: max(instant(r["available_at"]) for r in pair), default=(None, None)
    )


def _event_label(feed, dates, traded, item, origin, at, *, evidence=None, legacy_volume=False):
    symbol, event, beta = origin["symbol"], origin["event"], origin["beta"]
    d, k = item["day"], item["k"]
    if not beta:
        return None, "NO_PRE_EVENT_BETA"
    nameset = (symbol, origin["market"], origin["sector"])
    prior = dates[d]["previous_session"]
    if any(
        crosses(
            trade_spans(feed, s, d, at), instant(dates[prior]["close_at"]), instant(dates[d]["close_at"])
        )
        for s in nameset
    ):
        return None, "EVENT_INTERRUPTED"
    available = instant(event["available_at"])
    partial = k == 0 and available >= instant(dates[d]["open_at"])
    trades = None
    if partial:
        # The reviewed first execution fixes the adjusted series for all three legs.
        receipts = {}
        for received, record in feed.envelopes("event_trade", at):
            if record["event_id"] == event["event_id"] and record["symbols"] == list(nameset):
                receipts.setdefault(bind(record), (received, record))
        if len(receipts) == 1:
            trade_received, candidate = next(iter(receipts.values()))
            if available < instant(candidate["at"]) < instant(dates[d]["close_at"]) and instant(
                candidate["at"]
            ) <= instant(candidate["available_at"]) <= instant(at):
                trades = candidate
    version = trades["adjustment_version"] if trades else None
    pair = [_event_pair(feed, s, prior, d, at, version) for s in nameset]
    if not all(
        _observable(a, s, prior) and _observable(b, s, d) and _adjusted(a, b)
        for s, (a, b) in zip(nameset, pair)
    ):
        return None, "ADJUSTED_LABEL_MISSING"
    prices = [b for _, b in pair]
    begin = [b["open"] for b in prices]

    def residual(changes):
        return changes[0] - beta["market"] * changes[1] - beta["sector"] * changes[2]

    on = residual([log_bps(a["close"], b["open"]) for a, b in pair])
    if partial:
        on = None
        if not trades or any(version != p["adjustment_version"] for p in prices):
            return None, "PARTIAL_TRADE_MISSING"
        begin = trades["adjusted"]
        check(len(begin) == 3, "PARTIAL_TRADE_COUNT")
    changes = [log_bps(a, b["close"]) for a, b in zip(begin, prices)]
    intraday = residual(changes)
    if evidence is not None:
        # Project the exact inputs verified at the label cutoff. This is a view,
        # not another copy of the stored outcome or of the full execution receipt.
        evidence.update(
            start=trades["at"] if partial else dates[d]["open_at"],
            end=dates[d]["close_at"],
            trade_received=trade_received if partial else None,
            legs=[
                dict(
                    symbol=s,
                    source=b["source"],
                    version=b["adjustment_version"],
                    previous_close=a["close"],
                    previous_day=prior,
                    previous_received=a["available_at"],
                    opening=b["open"],
                    start_price=p,
                    close=b["close"],
                    received=b["available_at"],
                    move_bps=move,
                    coefficient=weight,
                    contribution_bps=move * weight,
                )
                for s, (a, b), p, move, weight in zip(
                    nameset, pair, begin, changes, [1.0, -beta["market"], -beta["sector"]]
                )
            ],
        )
    prior_days = traded[: traded.index(d)][-20:]
    volumes = [
        (feed.price(symbol, day, at, scope=price_scope(prices[0])) or {}).get("volume")
        for day in prior_days
    ]
    sample = volume_window(prior_days, volumes, d, prices[0]["volume"], dates=dates)
    ratio = volume_ratio(prices[0]["volume"], volumes) if legacy_volume else sample["ratio"]
    if evidence is not None:
        evidence["volume_window"] = sample
        evidence["legacy_volume"] = legacy_volume
    yesterday, today = pair[0]
    gap = not yesterday["low"] <= today["open"] <= yesterday["high"]
    return (
        dict(
            event=event,
            symbol=symbol,
            day=d,
            k=k,
            on_bps=on,
            id_bps=intraday,
            partial=partial,
            volume_ratio=ratio,
            **({} if legacy_volume else {"volume_window": sample}),
            gap=gap,
            gap_rule="open_outside_yesterday_range",
            available_at=at,
            source=bind(pair),
            beta=bind(beta),
            first_trade_ref=bind(trades) if partial else None,
        ),
        None,
    )


def settle_events(book, feed, dates, at):
    gaps = {}
    traded = [d for d, s in dates.items() if s["open_at"]]
    n = 0
    for key, item in book.unsettled("event_window", at):
        if item["day"] not in dates or instant(dates[item["day"]]["close_at"]) > instant(at):
            continue
        origin = book.read("event_origin", item["origin"])
        label, reason = _event_label(feed, dates, traded, item, origin, at)
        if label:
            _record(book, "event_window", key, label)
            n += 1
        else:
            gaps[reason] = gaps.get(reason, 0) + 1
    return dict(filled=n, gaps=gaps)


def _observable(bar, symbol, day):
    return bool(
        bar
        and bar.get("symbol") == symbol
        and bar.get("day") == day
        and bar.get("source")
        and scope_ok(bar, symbol, day)
        and not bar.get("halted")
        and not bar.get("is_gap")
        and not bar.get("missing_fields")
        and bar.get("halt_status", "trading") == "trading"
    )


def close_anchor_mismatch(row, previous):
    """A first-print return cannot score a forecast from a revised close."""
    anchor = (row.get("card") or {}).get("previous_close")
    return anchor is not None and (not previous or previous["close"] != anchor)


def scoring_label(feed, row, label):
    """Project older receipts onto the same eligibility rule as new settlements."""
    card = row["card"]
    if card.get("previous_close") is None or (label["on"] is None and label["close"] is None):
        return label
    previous = feed.price(
        row["symbol"],
        card["window_end"],
        label.get("input_cutoff", label["available_at"]),
        scope=row.get("price_scope"),
    )
    if not close_anchor_mismatch(row, previous):
        return label
    view = dict(label, on=None, close=None, close_gap="CLOSE_ANCHOR_MISMATCH")
    if label.get("day_slot"):
        view["day_slot"] = {
            k: v for k, v in label["day_slot"].items() if k not in ("up", "up_brier", "error_bps")
        }
    return view


def settle_daily(book, feed, dates, at):
    n = 0
    for key, row in book.unsettled("daily", at):
        symbol, day = row["symbol"], row["day"]
        if not row["issued"] or day not in dates or instant(dates[day]["close_at"]) > instant(at):
            continue
        spans = trade_spans(feed, symbol, day, at, row.get("settings", {}).get("peers", ()))
        if crosses(spans, instant(dates[day]["open_at"]), instant(dates[day]["close_at"])):
            continue
        prev_day = dates[day]["previous_session"]
        prev, bar = feed.daily_pair(row, prev_day, at)
        if not _observable(bar, symbol, day) or (
            "price_scope" in row and price_scope(bar) != row["price_scope"]
        ):
            continue
        same = (
            _observable(prev, symbol, prev_day)
            and prev_day in dates
            and not crosses(spans, instant(dates[prev_day]["close_at"]), instant(dates[day]["open_at"]))
            and all(
                prev.get(k) == bar.get(k)
                for k in (
                    "instrument_id",
                    "currency",
                    "price_basis",
                    "adjustment",
                    "adjustment_version",
                    "source",
                    "venue_scope",
                )
            )
            and (
                _adjusted(prev, bar)
                or (
                    adjustment_kind(bar) == "raw"
                    and not (bar.get("corporate_action") or prev.get("corporate_action"))
                )
            )
        )
        mismatch = same and close_anchor_mismatch(row, prev)
        if mismatch:
            same = False
        outcome = dict(
            id=log_bps(bar["open"], bar["close"]),
            on=log_bps(prev["close"], bar["open"]) if same else None,
            close=log_bps(prev["close"], bar["close"]) if same else None,
            basis=adjustment_kind(bar) or "unspecified",
            source=bind([prev, bar]),
            observed_at=bar["available_at"],
            available_at=at,
        )
        from .day_slot import settle

        if mismatch:
            outcome["close_gap"] = "CLOSE_ANCHOR_MISMATCH"
        outcome.update(settle(row.get("card") or {}, bar, dates[day], outcome["close"]))
        _record(book, "daily", key, outcome)
        n += 1
    return n


def minute_targets(feed, sample, peers, at, *, legacy=False):
    """The six original prints, from the source frozen at issue, or the first gap."""
    return _window_targets(feed, sample, peers, at, minutes=HORIZON // MINUTE, legacy=legacy)


def _window_targets(feed, sample, peers, at, *, minutes, legacy=False):
    """Shared point-in-time first-print checks. The live caller always requests six."""
    check(type(minutes) is int and 1 <= minutes <= 390, "HORIZON_MINUTES")
    due = instant(sample["end"]) + minutes * MINUTE
    symbol, day = sample["symbol"], sample["day"]
    t = instant(sample["end"])
    if instant(at) < due:
        return None, "BEFORE_WINDOW_END"
    # A later interruption can disqualify the exact minute used to
    # establish the start. Do not include an earlier disjoint halt or
    # replace the anchor with a subsequent quote.
    trio = sample["features"]["scope"][:3]
    check(len(trio) == 3 and trio[0] == symbol, "TARGET_SCOPE")
    if any(window_interrupted(feed, key, day, at, t - MINUTE, t, peers) for key in trio):
        return None, "ANCHOR_INTERRUPTED"
    if window_interrupted(feed, symbol, day, at, t, due, peers):
        return None, "WINDOW_INTERRUPTED"
    reference = sample["features"]["quality"]["feeds"]["symbol"]
    scope = [reference["source"], *reference["basis"]]
    bars = []
    for j in range(1, minutes + 1):
        end = t + j * MINUTE
        row = feed.price(symbol, day, at, end=end.isoformat(), scope=None if legacy else scope)
        if row is None:
            if not legacy and feed.price(symbol, day, at, end=end.isoformat()):
                return None, "LABEL_BASIS_MISMATCH"
            return None, "MINUTE_WINDOW_GAP"
        if (
            not _observable(row, symbol, day)
            or instant(row["end"]) != end
            or instant(row["start"]) != end - MINUTE
        ):
            return None, "MINUTE_WINDOW_GAP"
        actual = list(basis(row))
        if (
            row["source"] != reference["source"]
            or (actual[: len(reference["basis"])] if legacy else actual) != reference["basis"]
        ):
            return None, "LABEL_BASIS_MISMATCH"
        bars.append(row)
    return bars, None


def settle_minutes(book, feed, at, *, day=None):
    n = 0
    # Intraday work is bounded to the pending six minutes via a pending index.
    query = (
        "SELECT id,day,symbol,start,base FROM pending p WHERE due<=? AND NOT EXISTS "
        "(SELECT 1 FROM labels l WHERE l.topic='slot' AND l.id=p.id)"
    )
    params = [instant(at).isoformat(timespec="microseconds")]
    if day:
        query += " AND day=?"
        params.append(day)
    for key, d, symbol, start, base in book.conn.execute(query, params).fetchall():
        t = instant(start)
        locked = book.read("daily", d) or {}
        sample = book.read("slot", key)
        check(
            sample["symbol"] == symbol and sample["day"] == d and instant(sample["end"]) == t,
            "PENDING_TARGET",
        )
        from .minute_resume import settlement_gap

        bars, reason = minute_targets(feed, sample, locked.get("settings", {}).get("peers", ()), at)
        if reason or settlement_gap(book, t, t + HORIZON, at):
            continue
        _record(
            book,
            "slot",
            key,
            dict(
                actual_bps=log_bps(base, bars[-1]["close"]),
                source=bind(bars),
                available_at=at,
                end=(t + HORIZON).isoformat(),
            ),
        )
        n += 1
    return n
