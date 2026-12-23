"""HIST-26. Four-member open-to-close research in log bps, no live output.

The caller supplies a continuous, already matured prefix and keeps the target
labels separate. The optional R04 input is the original alpha_id_bps only.
"""
from datetime import date
from math import fsum, isfinite, sqrt

from . import daily_tuning, midquote_fit
from .core import check

PRIOR = (15, 30, 60)
ARMS = ("signal", "zero", "alpha", "weak", "strong")
METHOD = dict(schema="HIST-26", members=4, minimum=60, window=120,
              prior=list(PRIOR), variance_prior=30, clip_x=3., slope_cap=.25, arms=list(ARMS),
              target="open to close log bps", feature="previous session open to close log bps",
              variance="uncentered y second moment pooled across four members with weight n/(n+30) on own",
              ridge="one pooled through-origin slope on normalized returns; denominator sum(x*x)+4*prior",
              controls="same sigma, zero and optional original R04 alpha_id_bps",
              intervals="Gaussian central 80/90, full widths in bps", eligible=False, orders=False, day_credit=0)
_RIDGE = dict(zip(("weak", "signal", "strong"), PRIOR))


def _date(value):
    check(type(value) is str and date.fromisoformat(value).isoformat() == value, "PREOPEN_DATE")
    return value


def _finite(value):
    try:
        return type(value) in (float, int) and isfinite(value)
    except OverflowError:
        return False


def _members(values, names=None):
    check(type(values) is dict and len(values) == METHOD["members"]
          and all(type(k) is str and k and k == k.strip() for k in values)
          and (names is None or values.keys() == names), "PREOPEN_MEMBERS")
    check(all(_finite(x) for x in values.values()), "PREOPEN_VALUES")
    return values.keys()


def _clip(x, limit):
    return max(-limit, min(x, limit))


def fit(history):
    """Fit at most 120 adjacent pairs. Retain the extra day for the oldest lag."""
    check(type(history) is list, "PREOPEN_HISTORY")
    names, through = None, ""
    for row in history:
        check(type(row) is dict and row.keys() == {"day", "values"}
              and _date(row["day"]) > through, "PREOPEN_ORDER")
        names = _members(row["values"], names)
        through = row["day"]
    n = min(len(history)-1, METHOD["window"])
    if n < METHOD["minimum"]:
        return None
    panel = [row["values"] for row in history[-n-1:]]
    names = sorted(names)
    weight = n/(n+METHOD["variance_prior"])
    try:
        second = {k: fsum(row[k]*row[k] for row in panel[1:])/n for k in names}
        common = fsum(second.values())/len(names)
        sigma = {k: sqrt(weight*second[k] + (1-weight)*common) for k in names}
        check(all(isfinite(s) and s > 0 for s in sigma.values()), "PREOPEN_SIGMA")
        pairs = [(_clip(before[k]/sigma[k], METHOD["clip_x"]), after[k]/sigma[k])
                 for before, after in zip(panel, panel[1:]) for k in names]
        xy = fsum(x*y for x,y in pairs)
        xx = fsum(x*x for x,_ in pairs)
    except OverflowError as exc:
        raise ValueError("PREOPEN_OVERFLOW") from exc
    check(isfinite(xy) and isfinite(xx), "PREOPEN_MOMENTS")
    slope = {arm: _clip(xy/(xx+len(names)*p), METHOD["slope_cap"]) for arm,p in _RIDGE.items()}
    return dict(through=through, n=n, sigma=sigma, slope=slope)


def predict(model, lag, alpha=None):
    """Freeze all requested alternatives on each member's one fitted risk scale."""
    check(type(model) is dict and model.keys() == {"through","n","sigma","slope"}
          and type(model["n"]) is int and METHOD["minimum"] <= model["n"] <= METHOD["window"],
          "PREOPEN_MODEL")
    _date(model["through"])
    sigma, slope = model["sigma"], model["slope"]
    names = _members(sigma)
    check(all(s > 0 for s in sigma.values()) and type(slope) is dict and slope.keys() == _RIDGE.keys()
          and all(_finite(b) and abs(b) <= METHOD["slope_cap"] for b in slope.values()), "PREOPEN_MODEL")
    _members(lag, names)
    if alpha is not None:
        _members(alpha, names)
    points = {}
    for k in sorted(names):
        s = sigma[k]
        x = _clip(lag[k]/s, METHOD["clip_x"])
        means = {arm: slope[arm]*x*s for arm in _RIDGE}
        means["zero"] = 0.
        if alpha is not None:
            means["alpha"] = alpha[k]
        points[k] = {arm: [means[arm],s] for arm in ARMS if arm in means}
    return points


def grade(points, actual):
    """Paired cross-sectional sums for one session. Direction excludes ties."""
    names = _members(actual)
    check(type(points) is dict and points.keys() == names
          and all(type(v) is dict for v in points.values()), "PREOPEN_POINTS")
    with_alpha = "alpha" in points[min(names)]
    scores = {arm: dict(log_sum=0., square_sum=0., abs_sum=0., hits=0, votes=0,
                        h80=0, h90=0, w80=0., w90=0.)
              for arm in ARMS if with_alpha or arm != "alpha"}
    for k in sorted(names):
        row = points[k]
        check(row.keys() == scores.keys(), "PREOPEN_ARMS")
        sigma = None
        for arm,score in scores.items():
            point = row[arm]
            check(type(point) is list and len(point) == 2 and all(_finite(v) for v in point)
                  and point[1] > 0 and (sigma is None or sigma == point[1])
                  and (arm != "zero" or point[0] == 0), "PREOPEN_POINT")
            sigma = point[1]
            try:
                result = daily_tuning._score(actual[k], point, score)
            except OverflowError as exc:
                raise ValueError("PREOPEN_OVERFLOW") from exc
            score["h80"] += int(result["covered_80"])
            score["h90"] += int(result["covered_90"])
            score["w80"] += 2*midquote_fit._Z80*sigma
            score["w90"] += 2*midquote_fit._Z90*sigma
    check(all(_finite(v) for score in scores.values() for v in score.values()), "PREOPEN_SCORE")
    return scores
