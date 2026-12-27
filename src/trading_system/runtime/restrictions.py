"""As-received trading halts, withdrawals and independently confirmed resumptions."""
from __future__ import annotations

from datetime import timedelta
from ..core import decode, instant
from .research_companies import listing_clock, listing_states
from .research_evidence import register, ref


def _relevant(rows, symbol):
    """Keep article versions and review conflicts even if superseded by the current edition."""
    materials = []
    for ready, r in rows:
        if r.get("kind") in ("company", "listing") and r.get("symbol") == symbol:
            materials.append((ready, r))
    if not materials:
        return []
    sources = {
        key
        for _, r in materials
        if type(r.get("article_refs")) is list
        for key in r["article_refs"]
        if type(key) is str
    }

    def article_id(r):
        return str(r.get("channel")), str(r.get("article_id"))

    identities = {
        article_id(r) for _, r in rows if r.get("kind", "article") == "article" and ref(r) in sources
    }
    materials.extend(
        (t, r)
        for t, r in rows
        if r.get("kind", "article") in ("article", "edition_notice") and article_id(r) in identities
    )
    targets = {ref(r) for _, r in materials}
    reviews = [(t, r) for t, r in rows if r.get("kind") == "verification"]
    ids = {
        r.get("review_ref")
        for _, r in reviews
        if type(r.get("review_ref")) is str and str(r.get("source_sha256")) in targets
    }
    materials.extend(
        (t, r)
        for t, r in reviews
        if str(r.get("source_sha256")) in targets or str(r.get("review_ref")) in ids
    )
    return sorted(materials, key=lambda item: instant(item[0]))


def _history(materials, symbol, peers):
    settings = dict(symbol=symbol, peers=list(peers))
    changes, known = [], []
    last, held = None, None
    for i, (t, row) in enumerate(materials):
        now = instant(t)
        known.append(dict(kind="news", available_at=t, record=row))
        if i + 1 < len(materials) and instant(materials[i + 1][0]) == now:
            continue
        if last and not held and last.get("valid_until") and instant(last["valid_until"]) <= now:
            held = instant(last["valid_until"])
        _, _, timeline, jobs, _, errors = register(
            known, at=t, start=instant(materials[0][0]) - timedelta(days=1)
        )
        state = listing_states(settings, jobs, t, errors, timeline).get(symbol)
        if not state:
            if last and not held:
                held = now
            continue
        evidence = next(
            (
                r
                for r in (*jobs["company"], *jobs["listing"], *jobs.get("retired_stops", ()))
                if r["ref"] == state["status_version"]
            ),
            {},
        )
        submitted = listing_clock(evidence, timeline) if evidence else (now, now)
        if state["status"] != "active" or state["start"]:
            held = held or now
            if last:
                submitted = max(submitted, last["submitted"])
        elif held:
            # A superseded or late pre-halt active report cannot release the hold.
            if instant(state["status_at"]) <= held or (last and submitted <= last["submitted"]):
                continue
            changes.append((held, now))
            held = None
        last = dict(state, submitted=submitted)
    if not held and last and last.get("valid_until"):
        held = instant(last["valid_until"])
    if held:
        changes.append((held, None))
    return tuple(changes)


def intervals(feed, symbol, at, peers=()):
    """Cache only the time-bounded news frontier. An expiry can lie after as-of."""
    frontier = tuple(feed.marker(at))
    if not frontier[0]:
        return ()
    key = symbol, tuple(peers), frontier
    cache = getattr(getattr(feed, "book", None), "_desk_intervals", feed.restrictions)
    if cache is not feed.restrictions:
        # Multiple readers in the same query-only transaction. Only identical
        # as-of times may reuse a result, even when the news count did not move.
        key = (*key, instant(at))
    if key not in cache:
        materials = _relevant(feed.envelopes("news", at), symbol)
        result = _history(materials, symbol, peers) if materials else ()
        if len(cache) >= 32:
            cache.clear()
        cache[key] = result
    return cache[key]


def interrupted(bar):
    return bar.get("halted") or bar.get("halt_status") in ("halted", "resumed")


def _minute_spans(feed, symbol, day, at, *, after=None):
    """One discontinuity per affected minute, regardless of retransmissions."""
    from .inputs import utc

    found = set()
    rows = feed.db.execute(
        """SELECT data FROM inputs WHERE kind IN ('minute','interruption') AND day=? AND symbol=? AND ready>? AND ready<=?
        AND (instr(data,?) OR instr(data,?) OR instr(data,?))""",
        (
            day,
            symbol,
            utc(after) if after else "",
            utc(at),
            b'"halted":true',
            b'"halt_status":"halted"',
            b'"halt_status":"resumed"',
        ),
    )
    for (raw,) in rows:
        bar = decode(raw)
        if interrupted(bar):
            found.add((instant(bar["start"]), instant(bar["end"])))
    return found


def trade_spans(feed, symbol, day, at, peers=()):
    """Keep explicit interruptions from either channel, at their received time.

    A resumed minute is a discontinuity too. Do not infer a synthetic
    trade, halt or release in an unobserved interval. Scan the canonical
    minute versions, including corrections, only for this equity and day.
    """
    found = _minute_spans(feed, symbol, day, at)
    found.update(intervals(feed, symbol, at, peers))
    return tuple(sorted(found, key=lambda s: s[0]))


def crosses(spans, start, end):
    return any(a <= end and (b is None or b > start) for a, b in spans)


def window_interrupted(feed, symbol, day, at, start, end, peers=()):
    """A halt in a later minute starting exactly at the target end is outside it."""
    if crosses(intervals(feed, symbol, at, peers), start, end):
        return True
    return any(a < end and b > start for a, b in _minute_spans(feed, symbol, day, at))


def interrupted_day(feed, row, session, at):
    spans = trade_spans(feed, row["symbol"], row["day"], at, row["settings"]["peers"])
    return crosses(spans, instant(session["open_at"]), instant(session["close_at"]))


def blocked(feed, settings, at):
    t = instant(at)
    return crosses(intervals(feed, settings["symbol"], at, settings["peers"]), t, t)


def inactive_peers(feed, settings, at):
    """Recheck negative evidence without promoting a company or importing its score."""
    now = instant(at)
    cohort = [settings["symbol"], *settings["peers"]]
    return [
        name
        for name in settings["peers"]
        if crosses(intervals(feed, name, at, [x for x in cohort if x != name]), now, now)
    ]


def next_veto_clock(feed, after, deadline):
    """A preloaded clock can tick while the previous veto check runs.

    Read only the next receipt time in the frozen transaction. No receipt
    content is used until it has actually arrived, and none reaches the model.
    """
    from .inputs import utc

    start, stop = utc(after), utc(deadline.isoformat())
    row = feed.db.execute(
        """
        SELECT min(clock) FROM (
          SELECT min(ready) AS clock FROM inputs WHERE kind IN
            ('minute','interruption','news','source_gap','learning','execution',
             'flow_evidence','proxy_flow_evidence','cost_evidence')
          AND ready>? AND ready<=?
          UNION ALL SELECT min(at) AS clock FROM messages
          WHERE topic IN ('incident','minute_veto') AND at>? AND at<=?
        )""",
        (start, stop, start, stop),
    ).fetchone()
    return instant(row[0]) if row[0] else None


def interruption_since(feed, settings, day, at, completed):
    """Only veto a frozen forecast. Never move its price or evidence cutoff."""
    start, finish = instant(at), instant(completed)
    gaps = []
    for leg in ("symbol", "market", "sector"):
        symbol = settings[leg]
        spans = intervals(feed, symbol, completed, settings["peers"])
        notice = crosses(spans, start, finish)
        changed = False
        if finish > start:
            observed = _minute_spans(feed, symbol, day, completed, after=at)
            if observed:
                changed = bool(observed - _minute_spans(feed, symbol, day, at))
        if notice or changed:
            if leg == "symbol":
                gaps.append("INACTIVE_TARGET" if notice else "SYMBOL_HALTED_OR_WARMUP")
            else:
                gaps.append(leg.upper() + "_HALT_STATUS")
    return gaps


def apply_to_minutes(feed, settings, at, minutes):
    """Annotate a private working projection. Never alter original bars."""
    for symbol, rows in minutes.items():
        spans = intervals(feed, symbol, at, settings["peers"])
        for bar in rows:
            if spans:
                start, end = instant(bar["start"]), instant(bar["end"])
                if any(a < end and (b is None or b > start) for a, b in spans):
                    bar["halt_status"] = "halted"
                    bar["listing_interruption"] = True
            if interrupted(bar):
                # A status envelope can itself contain an apparent trade.
                for field in (
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "vwap",
                    "signed_volume",
                    "ofi",
                    "flow_evidence",
                    "proxy_flow_evidence",
                    "cost_evidence",
                    "spread_bps",
                    "slippage_bps",
                    "entry_slippage_bps",
                    "exit_slippage_bps",
                ):
                    bar.pop(field, None)
