"""Q21 offline diagnostics. No p-value estimation, weight change or recovery."""
from __future__ import annotations

from math import fsum, sqrt

from .baseline import _number, _references, monitor_status
from .core import ET, canonical, check, digest, instant
from .sessions import trading_days


CHANNELS = ("residual", "error")


def _pearson(pairs):
    """Daily complete pairs. Report the count even when a column is constant."""
    if len(pairs) < 20:
        return None
    x, y = zip(*pairs)
    centered = []
    for column in (x, y):
        if min(column) == max(column):
            return None
        mean = fsum(column) / len(column)
        deviations = [v - mean for v in column]
        norm = sqrt(_number(fsum(v * v for v in deviations)))
        if not norm:
            return None
        centered.append([v / norm for v in deviations])
    correlation = fsum(a * b for a, b in zip(*centered))
    return min(1.0, max(-1.0, correlation))


def _daily(points):
    seen, excluded = set(), 0
    pairs = {k: [] for k in CHANNELS}
    for point in points:
        company = point["company_id"]
        _references(company)
        check(company not in seen and point["membership"] == "regular", "COMPANY_SCOPE")
        seen.add(company)
        state = point["score_state"]
        if state in ("PROVISIONAL", "MISSING", "PREVIEW"):
            excluded += 1
            continue
        check(state == "EFFECTIVE" and 1 <= _number(point["score"]) <= 5, "SCORE_STATE")
        for k in CHANNELS:
            value = point[k + "_bps"]
            if value is not None:
                pairs[k].append((point["score"], _number(value)))
    return {k: (len(v), _pearson(v)) for k, v in pairs.items()}, excluded


def _rolling(samples, weights):
    check(len(samples) == len(weights) and all(_number(w) > 0 for w in weights),
          "DAY_WEIGHT")
    counts = tuple(n if r is not None or n < 20 else None for n, r in samples)
    status = monitor_status(counts, correlation=None, fdr_q=None)
    valid = [(r, w) for (_, r), w in zip(samples, weights) if r is not None]
    if len(samples) == 60 and status["valid_days"] >= 45:
        mean = fsum(r * w for r, w in valid) / fsum(w for _, w in valid)
        status["correlation"] = min(1.0, max(-1.0, _number(mean)))
    status["pair_counts"] = tuple(n for n, _ in samples)
    status["daily_correlations"] = tuple(r for _, r in samples)
    return status


def monitor_window(days, *, sessions, as_of, basis_ref, approved):
    """Use close-ended targets on completed trading sessions, preserving every gap.

    The independently reviewed manifest maps each date to (document hash or
    None for a gap, positive aggregation weight). It binds the company set,
    score eligibility, target definitions and daily Pearson aggregation.
    Day timestamps bound all included companies, including late corrections.
    """
    _references(basis_ref)
    cutoff = instant(as_of)
    sessions = tuple(sessions)
    calendar = {s["session_date"]: s for s in sessions}
    dates = tuple(d for d in trading_days(sessions, as_of)
                  if instant(calendar[d]["close_at"]) <= cutoff)[-60:]
    check(dates and set(dates) == set(approved), "MONITOR_CALENDAR")
    following = calendar[dates[-1]]["next_session"]
    check(following > cutoff.astimezone(ET).date().isoformat()
          or following in calendar and calendar[following]["session_type"] != "closed",
          "STALE_CALENDAR")
    check(set(days) == {d for d, (sha, _) in approved.items() if sha is not None},
          "MONITOR_MANIFEST")
    daily, excluded, weights = [], [], []
    for d in dates:
        sha, weight = approved[d]
        weights.append(weight)
        if sha is None:
            daily.append({k: (0, None) for k in CHANNELS})
            excluded.append(None)
            continue
        day = days[d]
        check(digest(canonical(day)) == sha and day["session_date"] == d
              and day["basis_ref"] == basis_ref, "DAY_BINDING")
        check(instant(day["score_known_at"]) <= instant(day["prediction_at"])
              <= instant(day["target_start_at"]) < instant(day["target_end_at"])
              == instant(calendar[d]["close_at"]) <= instant(day["matured_at"])
              <= instant(day["available_at"]) <= cutoff, "MONITOR_CLOCK")
        result, missing = _daily(day["points"])
        daily.append(result)
        excluded.append(missing)
    return dict(as_of=as_of, dates=dates, basis_ref=basis_ref,
                manifest_hash=digest(canonical(approved)), excluded_scores=tuple(excluded),
                **{k: _rolling([day[k] for day in daily], weights) for k in CHANNELS})


def adjusted_q(hypotheses, p_values, *, method):
    """Step-up correction of a complete, predeclared family. No implicit method."""
    check(isinstance(hypotheses, (list, tuple)) and isinstance(p_values, dict), "FDR_FAMILY")
    names = tuple(hypotheses)
    _references(*names)
    m = len(names)
    check(m and len(set(names)) == m and set(names) == set(p_values), "FDR_FAMILY")
    check(method in ("BH", "BY"), "FDR_METHOD")
    check(all(0 <= _number(p_values[k]) <= 1 for k in names), "P_VALUE")
    scale = fsum(1 / j for j in range(1, m + 1)) if method == "BY" else 1
    ordered = sorted(names, key=p_values.get)
    q, bound = {}, 1.0
    for i in range(m, 0, -1):
        key = ordered[i - 1]
        bound = min(bound, p_values[key] * m * scale / i)
        q[key] = bound
    return q


def assess(report, *, family, approved_family_hash, as_of):
    """Attach audited p and q to measured channels. No significance threshold assumed."""
    check(digest(canonical(family)) == approved_family_hash
          and digest(canonical(report)) == family["report_hash"], "TEST_BINDING")
    check(instant(report["as_of"]) <= instant(family["available_at"]) <= instant(as_of),
          "TEST_CLOCK")
    tests = family["channel_ids"]
    check(set(tests) == {k for k in CHANNELS if report[k]["correlation"] is not None}
          and len(set(tests.values())) == len(tests), "CHANNEL_BINDING")
    p = family["p_values"]
    q = adjusted_q(family["hypotheses"], p, method=family["method"])
    check(set(tests.values()) <= set(q), "MISSING_TEST")
    result = dict(report, method=family["method"], family_size=len(q),
                  family_hash=approved_family_hash, assessed_at=as_of)
    for k, key in tests.items():
        channel = report[k]
        status = monitor_status(channel["company_counts"],
                                correlation=channel["correlation"], fdr_q=q[key])
        result[k] = dict(channel, **status, p_value=p[key], hypothesis=key)
    return result
