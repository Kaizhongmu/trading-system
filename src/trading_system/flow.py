"""Q30/R09 point-in-time order flow from a preverified, continuous venue feed."""
from __future__ import annotations

from datetime import timedelta
from math import fsum, isfinite

from .core import check, decode, digest, instant, validate
from .slots import step


def event_delta(old, new):
    """Cont, Kukanov and Stoikov. Each tuple is bid px/qty, ask px/qty."""
    bp, bq, ap, aq = old
    bid, bids, ask, asks = new
    return ((bids if bid >= bp else 0) - (bq if bid <= bp else 0)
            - (asks if ask <= ap else 0) + (aq if ask >= ap else 0))


def tick_sign(before, now, previous):
    check(previous in (-1, None, 1) and type(previous) is not bool, "TICK_SIGN")
    if now == before:
        return previous
    return 1 if now > before else -1


def _book(row):
    check(row["bid_price"] <= row["ask_price"], "CROSSED_QUOTES")
    return tuple(row[k] for k in ("bid_price", "bid_size", "ask_price", "ask_size"))


def _aggregate(rows, kind, *, scope, start, end, valid_from, frozen, hashes):
    # An independently verified manifest includes the anchor and all events
    # in the aligned window. Fail closed on an unknown end-of-stream gap.
    check(len(rows) == len(hashes) >= 2 and valid_from <= start, "FLOW_INCOMPLETE")
    total, previous, last, sign = [], None, None, None
    for raw, expected in zip(rows, hashes):
        check(digest(raw) == expected, "FLOW_VERSION")
        row = decode(raw)
        validate("markets.flow", row)
        at, ready = instant(row["exchange_at"]), instant(row["available_at"])
        check(valid_from <= at < end and at <= ready <= frozen, "FLOW_TIME")
        check(row["kind"] == kind and (row["instrument_id"], row["venue_scope"],
              row["source_ref"]) == scope, "FLOW_SCOPE")
        check(type(row["sequence"]) is int, "FLOW_SEQUENCE")
        if previous is None:
            check(at < start, "FLOW_NO_ANCHOR")
        else:
            check(last <= at and row["sequence"] == previous["sequence"] + 1, "FLOW_GAP")
            if kind == "trade":
                sign = tick_sign(previous["price"], row["price"], sign)
            if at >= start:
                if kind == "trade":
                    check(sign is not None, "UNKNOWN_TICK")
                    total.append(sign * row["size"])
                else:
                    total.append(event_delta(_book(previous), _book(row)))
        previous, last = row, at
    check(total and isfinite(fsum(total)), "FLOW_EMPTY")
    return fsum(total)


def choose_flow(*, slot_end, slot_minutes, frozen_at, valid_from, instrument_id,
                quotes, trades, manifests):
    """Optional bundles. No raw row, price or exception contents in the result.

    manifests[kind] = (approved venue, source, complete ordered raw hashes).
    valid_from is the latest open or restart, checked by the exchange-data caller.
    This decision is taken once, never refreshed after submission.
    """
    t, freeze = instant(slot_end), instant(frozen_at)
    check(t <= freeze <= t + timedelta(seconds=10), "FLOW_DEADLINE")
    start = t - step(slot_minutes)
    failures = []
    for kind, raw, mode, gate in (
        ("best_quotes", quotes, "TRUE_OFI", min(freeze, t + timedelta(seconds=7))),
        ("trade", trades, "SIGNED_VOLUME_PROXY", freeze),
    ):
        if not raw or kind not in manifests:
            failures.append(kind + "_MISSING")
            continue
        try:
            venue, source, hashes = manifests[kind]
            check(instrument_id.strip() and source.strip() and venue.strip(), "FLOW_REF")
            value = _aggregate(raw, kind, scope=(instrument_id, venue, source),
                               start=start, end=t, valid_from=instant(valid_from),
                               frozen=gate, hashes=hashes)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            failures.append(kind + "_INCOMPLETE_OR_LATE")
            continue
        return dict(ofi_mode=mode, value=value, gaps=tuple(failures))
    return dict(ofi_mode="MISSING", value=None, gaps=tuple(failures))
