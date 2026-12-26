"""LIVE-01 R02. Pure calculation on a verified, single-series as-of panel."""
from __future__ import annotations

from math import cos, fsum, hypot, sin, tau
from typing import NamedTuple

from .core import check, instant
from .intraday import _finite, _quantile, _slot_position
from .live_policy import live_settings
from .sessions import trading_days
from .slots import MINUTE, latency_status


def _average(values, weights):
    return fsum(w * x for w, x in zip(weights, values))


def _fourier(means, count, target):
    """Least squares with intercept. Center both columns before solving."""
    angles = [tau * (i + .5) / count for i in means]
    xs, ys = [sin(t) for t in angles], [cos(t) for t in angles]
    n = len(means)
    x0, y0, z0 = (fsum(v) / n for v in (xs, ys, means.values()))
    x, y = [v - x0 for v in xs], [v - y0 for v in ys]
    z = [v - z0 for v in means.values()]

    def dot(a, b):
        return fsum(i * j for i, j in zip(a, b))

    xx, xy, yy = dot(x, x), dot(x, y), dot(y, y)
    xz, yz = dot(x, z), dot(y, z)
    det = xx * yy - xy * xy
    check(det > 0, "SINGULAR_PHASE")
    a, b = (xz * yy - yz * xy) / det, (yz * xx - xz * xy) / det
    t = tau * (target + .5) / count
    return z0 + a * (sin(t) - x0) + b * (cos(t) - y0)


def _weights(rule):
    window = rule["sessions"]
    # Trading-day age zero is the most recent closed observation. No infinite tail.
    decay = tuple(2 ** (-age / rule["half_life_sessions"]) for age in reversed(range(window)))
    total = fsum(decay)
    return tuple(w / total for w in decay)


def centered_flag(current, history, rule):
    """Caller supplies exactly the previous same-length dates, with holes in place."""
    window = rule["sessions"]
    check(len(history) <= window and type(current) is bool
          and all(x is None or type(x) is bool for x in history), "FLAG_REFERENCE")
    if len(history) != window or None in history:
        return None
    return int(current) - _average(history, _weights(rule))


def _score(value, binary, center, bounds, scale):
    if binary:
        return int(value) - center
    lo, hi = bounds
    score = (min(hi, max(lo, value)) - center) / scale
    check(_finite(score), "INVALID_DIAGNOSTIC")
    return score


def _check_value(value, binary):
    check(value is None or (type(value) is bool if binary else _finite(value)), "FACTOR_TYPE")


class _Fit(NamedTuple):
    """Historic constants for one target. Never contains a current observation."""
    series_ref: str
    binary: bool
    reason: str | None
    center: float | None
    bounds: tuple | None
    scale: float | None

    def apply(self, value, end, available_at):
        ready = instant(available_at)
        check(end <= ready and latency_status(ready - end) == "READY", "LATE_REFERENCE")
        _check_value(value, self.binary)
        if value is None:
            return None, "MISSING_CURRENT"
        if self.reason:
            return None, self.reason
        return _score(value, self.binary, self.center, self.bounds, self.scale), None


def seasonal_fit(target, points, *, sessions, fit_at, series_ref, binary):
    """Fit the history of a scheduled slot without a price, readiness or value."""
    result = _normalize(target, points, sessions=sessions, fit_at=fit_at, series_ref=series_ref,
                        binary=binary, fitting=True)
    return _Fit(series_ref, binary, result["reason"], result["center"], result["bounds"],
                result["scale"])


def normalize_seasonal(current, points, *, sessions, fit_at, series_ref, binary):
    """Normalize one closed slot. See milestones/M6/live-clock.md for the active weights."""
    return _normalize(current, points, sessions=sessions, fit_at=fit_at, series_ref=series_ref,
                      binary=binary, fitting=False)


def _normalize(current, points, *, sessions, fit_at, series_ref, binary, fitting):
    check(type(binary) is bool and type(series_ref) is str and series_ref.strip(), "REFERENCE")
    live = live_settings()
    rule = live["R02"]
    window = rule["sessions"]
    weights = _weights(rule)
    sessions = tuple(sessions)
    dates = trading_days(sessions, fit_at)
    calendar = {s["session_date"]: s for s in sessions}
    target = calendar[dates[-1]]
    opening, close = instant(target["open_at"]), instant(target["close_at"])
    frozen = instant(fit_at)
    check(frozen <= opening, "FUTURE_FIT")
    width = current["slot_minutes"]

    def read(row, day, historical):
        check(row["session_date"] == day and row["series_ref"] == series_ref
              and type(row["slot_minutes"]) is int and row["slot_minutes"] == width,
              "HISTORY_SCOPE")
        end, ready = instant(row["slot_end"]), instant(row["available_at"])
        session = calendar[day]
        pos = _slot_position(instant(session["open_at"]), end,
                             instant(session["close_at"]), width)
        check(end <= ready and (not historical or ready <= frozen)
              and latency_status(ready - end) == "READY", "LATE_REFERENCE")
        value = row["value"]
        _check_value(value, binary)
        return pos, value

    result = dict(method_version=live["version"], value=None, center=None, scale=None, bounds=None,
                  fit_at=fit_at, series_ref=series_ref, position=None, buckets=(), observations=0,
                  missing_by_bucket={}, phase_df=None)
    check(current["session_date"] == dates[-1], "TARGET_SESSION")
    if instant(current["slot_end"]) > close:
        return dict(result, reason="AFTER_CLOSE")
    if fitting:
        bucket, offset = _slot_position(opening, instant(current["slot_end"]), close, width)
    else:
        (bucket, offset), value = read(current, dates[-1], False)
    result["position"] = (bucket, offset)
    count, partial = divmod(close - opening, rule["bucket_minutes"] * MINUTE)
    if partial:
        return dict(result, reason="PARTIAL_BUCKET")
    required = window if binary else rule["winsor_sessions"]
    days = tuple(d for d in dates[:-1] if instant(calendar[d]["close_at"])
                 - instant(calendar[d]["open_at"]) == close - opening)[-required:]
    allowed = set(days)
    panel = {}
    for row in points:
        day = row["session_date"]
        check(day in allowed and instant(calendar[day]["close_at"]) <= frozen, "HISTORY_SCOPE")
        (i, slot), v = read(row, day, True)
        check(slot == offset, "WRONG_POSITION")
        check((day, i) not in panel, "DUPLICATE_SLOT")
        panel[day, i] = v

    samples, bounds = {}, {}
    for i in range(count):
        history = [panel.get((d, i)) for d in days]
        if i == bucket:
            result["observations"] = len(history) - history.count(None)
        if len(history) < required or None in history:
            result["missing_by_bucket"][i] = required - len(history) + history.count(None)
            continue
        if binary:
            samples[i] = history
        else:
            ordered = sorted(history)
            lo, hi = (_quantile(ordered, p, "linear") for p in (1, 99))
            bounds[i] = lo, hi
            samples[i] = [min(hi, max(lo, v)) for v in history[-window:]]
    result["buckets"] = tuple(samples)
    if not fitting and value is None:
        return dict(result, reason="MISSING_CURRENT")
    if bucket not in samples:
        return dict(result, reason="MISSING_OR_WARMUP")
    sample = samples[bucket]
    if binary:
        center = _average(sample, weights)
        score = None if fitting else _score(value, binary, center, None, None)
        return dict(result, reason=None, value=score, center=center)
    result["phase_df"] = len(samples) - 3
    if len(samples) < 3:
        return dict(result, reason="INSUFFICIENT_PHASES")
    center = _fourier({i: _average(v, weights) for i, v in samples.items()}, count, bucket)
    lo, hi = bounds[bucket]
    result.update(center=center, bounds=(lo, hi))
    scale = hypot(*((x - center) * w ** .5 for w, x in zip(weights, sample)))
    check(_finite(center) and _finite(scale), "INVALID_FIT")
    if min(sample) == max(sample) or scale == 0:
        return dict(result, reason="ZERO_SCALE")
    score = None if fitting else _score(value, binary, center, (lo, hi), scale)
    return dict(result, value=score, scale=scale, reason=None)
