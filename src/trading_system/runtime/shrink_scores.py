"""Pair before scoring. No missing W6, warm-up or neutral vote becomes a hit."""
from collections import defaultdict
from math import erfc, sqrt
from statistics import mean, stdev

from .minute_shrink import VERSION

PAIR = ("model", "window")
ALL = (*PAIR, "prior", "shrink")


def _avg(values):
    observed = [v for v in values if v is not None]
    return mean(observed) if observed else None


def _forecasts(forecasts, prior):
    # A direction is determined by the mean even if Phi rounds to exactly 0.5.
    out = {}
    for name, key in (("model", "model"), ("window", "alternative"), ("shrink", "shrink")):
        if forecasts.get(key):
            mu, sigma = forecasts[key]
            out[name] = (erfc(-mu / sigma / sqrt(2)) / 2, mu)
    if prior is not None and "shrink" in out:
        out["prior"] = (prior, prior - 0.5)
    return out


def _matched(points, keys):
    sample = [(y, f) for y, f in points if all(k in f for k in keys)]
    probs = [(y > 0, f) for y, f in sample if y]
    votes = [(up, f) for up, f in probs if all(f[k][1] != 0 for k in keys)]
    hits = {k: sum((f[k][1] > 0) == up for up, f in votes) for k in keys}
    brier = {k: _avg((f[k][0] - up) ** 2 for up, f in probs) for k in keys}
    return dict(
        labeled=len(sample),
        flat=len(sample) - len(probs),
        probability_n=len(probs),
        votes=len(votes),
        neutral=len(probs) - len(votes),
        always_down=sum(not up for up, _ in votes),
        up_rate=_avg(up for up, _ in probs),
        p_up={k: _avg(f[k][0] for _, f in probs) for k in keys},
        hits=hits,
        direction={k: hits[k] / len(votes) if votes else None for k in keys},
        brier=brier,
        delta={k: brier[keys[-1]] - brier[k] if probs else None for k in keys[:-1]},
    )


def _full(points, key, issued, planned, warm):
    sample = _matched(points, (key,))
    return dict(
        issued=issued,
        missing=planned - issued,
        labeled=sample["labeled"] + warm,
        **{k: sample[k] for k in ("flat", "probability_n", "neutral", "votes", "up_rate")},
        **{k: sample[k][key] for k in ("hits", "direction", "brier", "p_up")},
    )


def _selection(full, pair, key):
    """W6 minus original. Never subtract across non-comparable dates."""
    a, b = (full[k][key] for k in PAIR)
    x, y = (pair[key][k] for k in PAIR)
    if None in (a, b, x, y):
        return dict.fromkeys(("total", "window_selection", "paired", "model_selection"))
    return dict(total=b - a, window_selection=b - y, paired=y - x, model_selection=x - a)


def _day(line, points):
    info = line.get("shrink_counts", {})
    planned, warm = line["planned"], line["clock_warmup_labeled"]
    issued = dict(
        model=line["issued"],
        window=line.get("window_issued", 0),
        prior=info.get("prior", 0),
        shrink=info.get("fitted", 0) + info.get("fallback", 0),
    )
    full = {k: _full(points, k, issued[k], planned, warm if k == "model" else 0) for k in ALL}
    pair = _matched(points, PAIR)
    return dict(
        planned=planned,
        warmup=line["clock_warmup"],
        warmup_labeled=warm,
        fitted=info.get("fitted", 0),
        changed=info.get("changed", 0),
        fallback=info.get("fallback", 0),
        full=full,
        pair=pair,
        common=_matched(points, ALL),
        coverage={k: _selection(full, pair, k) for k in ("brier", "direction")},
    )


def _totals(rows, average=False):
    """Sum denominators, average defined daily rates and differences."""
    if isinstance(rows[0], dict):
        return {
            k: _totals(
                [r[k] for r in rows],
                average or k in ("p_up", "up_rate", "brier", "direction", "delta", "coverage"),
            )
            for k in rows[0]
        }
    return _avg(rows) if average else sum(rows)


def _uncertainty(deltas):
    values = [d for d in deltas if d is not None]
    n = len(values)
    return dict(
        days=n,
        mean=_avg(values),
        min=min(values, default=None),
        max=max(values, default=None),
        se=stdev(values) / sqrt(n) if n > 1 else None,
    )


def summary(scored, lines, records):
    active = [line for line in lines if not line.get("initialization") and line["session"] != "closed"]
    fits = {line["day"]: records.get(line["day"], {}).get("minute_shrink_fit") for line in active}
    if not any(fits.values()):
        return None
    points = defaultdict(list)
    for day, y, f in scored:
        prior = (fits.get(day) or {}).get("prior_up")
        points[day].append((y, _forecasts(f, prior)))
    rows = [_day(line, points[line["day"]]) for line in active]
    totals = _totals(rows)
    for row, line in zip(rows, active):
        day = line["day"]
        fit = fits[day]
        row.update(
            day=day,
            symbol=line.get("symbol"),
            fit=dict(
                last_date=fit["dates"][-1] if fit["dates"] else None,
                prior_last_date=fit["prior_dates"][-1] if fit["prior_dates"] else None,
                **{
                    k: fit[k]
                    for k in (
                        "days",
                        "samples",
                        "prior_days",
                        "prior_samples",
                        "coefficient",
                        "prior_up",
                        "gap",
                        "prior_gap",
                        "digest",
                        "at",
                    )
                },
            )
            if fit
            else None,
        )
    return dict(
        version=VERSION,
        days=rows,
        totals=totals,
        deltas={k: _uncertainty(r["common"]["delta"][k] for r in rows) for k in ALL[:-1]},
        pair_delta=_uncertainty(r["pair"]["delta"]["model"] for r in rows),
    )
