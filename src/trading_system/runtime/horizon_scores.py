"""Read-only, paired research scores for predeclared intraday forecast horizons.

Each planned grid end has one row per horizon. The caller supplies predictions
frozen at issue and only mature, correctly aligned labels. Never fit, impute a
missing comparator, rank horizons, or give a replay live-day credit here.
"""
from collections import defaultdict
from datetime import timedelta
from math import fsum, isfinite, sqrt
from statistics import stdev

from ..core import ET, check, instant
from ..trading_clock import calendar_rows
from .clock import SCHEDULE_NOTICE


def _ratio(x, n):
    return x / n if n else None


def _mean(values):
    return _ratio(fsum(values), len(values))


def _grid(rows, horizons, probabilities):
    """Normalize aliases of the same instant and check the exchange close independently."""
    check(
        isinstance(horizons, tuple)
        and horizons
        and all(type(h) is int and h > 0 for h in horizons)
        and len(set(horizons)) == len(horizons),
        "HORIZON_SET",
    )
    grid, sessions, priors = {}, {}, {}
    for row in rows:
        symbol, day, h = row["symbol"], row["day"], row["horizon"]
        check(type(symbol) is str and symbol.strip() == symbol and symbol, "HORIZON_SYMBOL")
        check(type(h) is int and h in horizons, "HORIZON_LENGTH")
        at = instant(row["at"])
        local = at.astimezone(ET).date()
        check(day == local.isoformat() and not (at.second or at.microsecond), "HORIZON_CLOCK")
        if day not in sessions:
            (session,) = calendar_rows(local, local, available_at=SCHEDULE_NOTICE)
            check(session["open_at"], "HORIZON_CLOSED")
            sessions[day] = instant(session["open_at"]), instant(session["close_at"])
        opening, closing = sessions[day]
        check(opening < at <= closing, "HORIZON_SESSION")
        fits = h <= (closing - at) // timedelta(minutes=1)
        check(row.get("eligible", True) is fits, "HORIZON_ELIGIBILITY")
        check(type(row.get("halted", False)) is bool, "HORIZON_HALT")
        y = row.get("actual_bps")
        check(y is None or type(y) in (int, float) and isfinite(y), "HORIZON_LABEL")
        if not fits:
            check(row.get("p_up") is None and y is None, "HORIZON_OVERRUN")
        for name in probabilities:
            p = row.get(name)
            if p is not None:
                check(type(p) in (int, float) and 0 <= p <= 1, "HORIZON_PROBABILITY")
                if name in ("prior_p_up", "shrunk_prior_p_up") and fits:
                    key = symbol, day, h, name
                    check(priors.setdefault(key, p) == p, "HORIZON_PRIOR_CHANGED")
        cells = grid.setdefault((day, symbol, at), {})
        check(h not in cells, "HORIZON_DUPLICATE")
        cells[h] = row
    check(all(len(cells) == len(horizons) for cells in grid.values()), "HORIZON_GRID")
    return [grid[k] for k in sorted(grid)]


def _hit(row, p):
    return (p > 0.5) == (row["actual_bps"] > 0)


def _pair(samples, baseline, candidate="p_up"):
    """Only paired, nonflat labels. Positive gain always means lower candidate loss."""
    day_scores = defaultdict(list)
    votes = hits = baseline_hits = 0
    for row in samples:
        p = row.get(candidate)
        q = 0.5 if baseline is None else row.get(baseline)
        if p is None or q is None:
            continue
        up = row["actual_bps"] > 0
        day_scores[row["day"]].append(((p - up) ** 2, (q - up) ** 2))
        if p != 0.5 and q != 0.5:
            votes += 1
            hits += _hit(row, p)
            baseline_hits += _hit(row, q)
    ours, theirs = [], []
    for points in day_scores.values():
        a, b = zip(*points)
        ours.append(_mean(a))
        theirs.append(_mean(b))
    brier, reference = _mean(ours), _mean(theirs)
    gains = [b - a for a, b in zip(ours, theirs)]
    n = len(gains)
    return dict(
        probability_n=sum(map(len, day_scores.values())),
        days=n,
        votes=votes,
        hits=hits,
        baseline_hits=baseline_hits,
        direction=_ratio(hits, votes),
        baseline_direction=_ratio(baseline_hits, votes),
        brier=brier,
        baseline_brier=reference,
        gain=_mean(gains),
        skill=1 - brier / reference if reference else None,
        wins=sum(x > 0 for x in gains),
        losses=sum(x < 0 for x in gains),
        se=stdev(gains) / sqrt(n) if n > 1 else None,
    )


def _sample(cells, horizons):
    """Intersect clocks before filtering outcomes. Neither flats nor halts are missing predictions."""
    planned = [c for c in cells if all(c[h].get("eligible", True) for h in horizons)]
    issued = [c for c in planned if all(c[h].get("p_up") is not None for h in horizons)]
    labeled = [c for c in issued if all(c[h].get("actual_bps") is not None for h in horizons)]
    clean = [c for c in labeled if not any(c[h].get("halted", False) for h in horizons)]
    points = [c for c in clean if all(c[h]["actual_bps"] != 0 for h in horizons)]
    votes = [c for c in points if all(c[h]["p_up"] != 0.5 for h in horizons)]
    priors = [c for c in points if all(c[h].get("prior_p_up") is not None for h in horizons)]
    counts = dict(
        planned=len(planned),
        outside=len(cells) - len(planned),
        issued=len(issued),
        stopped=len(planned) - len(issued),
        labeled=len(labeled),
        missing_label=len(issued) - len(labeled),
        halted=sum(any(c[h].get("halted", False) for h in horizons) for c in planned),
        halted_labeled=len(labeled) - len(clean),
        flat=len(clean) - len(points),
        probability_n=len(points),
        votes=len(votes),
        neutral=len(points) - len(votes),
        coverage=_ratio(len(issued), len(planned)),
        score_coverage=_ratio(len(points), len(planned)),
    )
    results = {}
    for h in horizons:
        sample = [c[h] for c in points]
        half = _pair(sample, None)
        hits = sum(_hit(c[h], c[h]["p_up"]) for c in votes)
        results[str(h)] = dict(
            **counts,
            hits=hits,
            direction=_ratio(hits, len(votes)),
            brier=half["brier"],
            up=sum(row["actual_bps"] > 0 for row in sample),
            up_votes=sum(c[h]["p_up"] > 0.5 for c in votes),
            prior=_pair([c[h] for c in priors], "prior_p_up"),
            half=half,
        )
    return counts, results, points


def _six_controls(points):
    sample = [c[6] for c in points]
    return {k: _pair(sample, k + "_p_up") for k in ("original", "w6")}


def _offset(cells, points):
    rows = [c[6] for c in cells if c[6].get("eligible", True)]
    originals = [r for r in rows if r.get("original_ref") or r.get("original_p_up") is not None]
    issued = [r for r in rows if r.get("p_up") is not None]
    check(
        all(r.get("original_p_up") is not None and not r.get("original_warmup") for r in issued),
        "OFFSET_ORIGINAL",
    )
    changed = sum(r["original_p_up"] != r["p_up"] for r in issued)
    return dict(
        original_issued=len(originals),
        original_warmup=sum(bool(r.get("original_warmup")) for r in originals),
        original_missing_probability=sum(r.get("original_p_up") is None for r in originals),
        original_only=len(originals) - len(issued),
        adjusted=changed,
        unchanged=len(issued) - changed,
        shrunk_prior=_pair((c[6] for c in points), "shrunk_prior_p_up"),
    )


def _summary(cells, horizons, *, offset=False):
    independent = {}
    for h in horizons:
        _, scores, points = _sample(cells, (h,))
        independent.update(scores)
        if h == 6:
            paired = _six_controls(points)
    common, scores, points = _sample(cells, horizons)
    common.update(
        horizons=scores,
        paired=_six_controls(points),
        issue_coverage=common["coverage"],
        coverage=common["score_coverage"],
    )
    summary = dict(horizons=independent, common=common, paired=paired)
    if offset:
        summary["offset"] = _offset(cells, points)
    return summary


def summarize(rows, *, horizons, offset=False):
    """Counts pool opportunities. Brier and gains weight each observed exchange day equally."""
    columns = ("p_up", "prior_p_up", "original_p_up", "w6_p_up")
    if offset:
        check(horizons == (6,), "HORIZON_PROBABILITY_SCOPE")
        columns += ("shrunk_prior_p_up",)
    cells = _grid(rows, horizons, columns)
    check(6 in horizons, "HORIZON_SIX")
    days = defaultdict(list)
    for c in cells:
        days[c[6]["day"]].append(c)
    return dict(
        **_summary(cells, horizons, offset=offset),
        daily=[dict(day=day, **_summary(items, horizons, offset=offset)) for day, items in days.items()],
    )


def factor_pairs(rows, *, horizons, candidate="p_up", baseline="without_p_up"):
    """One paired test per requested horizon, including single-horizon ablations."""
    check(
        all(type(k) is str and k for k in (candidate, baseline)) and candidate != baseline,
        "HORIZON_FACTOR",
    )
    grid = _grid(rows, horizons, (candidate, baseline))
    scores = {}
    for h in horizons:
        planned = [c[h] for c in grid if c[h].get("eligible", True)]
        pair = _pair(
            (r for r in planned if not r.get("halted", False) and r.get("actual_bps")),
            baseline,
            candidate,
        )
        scores[str(h)] = dict(
            **pair,
            planned=len(planned),
            issued=sum(r.get(candidate) is not None for r in planned),
            baseline_issued=sum(r.get(baseline) is not None for r in planned),
            joint_issued=sum(
                r.get(candidate) is not None and r.get(baseline) is not None for r in planned
            ),
            score_coverage=_ratio(pair["probability_n"], len(planned)),
        )
    return scores
