"""RUN-01 local research estimators. No data fetching or issuance of messages."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, time
from math import fsum, sqrt
from statistics import mean, variance

from .baseline import _number, precision_update, recent_third, sample_budget
from .cohort import _moments
from .core import ET, check, instant
from .estimation import cohort_betas
from .observations import log_bps
from .response import inspect_history


def _completed(dates, as_of, close_times):
    cutoff = instant(as_of).astimezone(ET)
    check(dates == tuple(sorted(set(dates))), "SESSION_SEQUENCE")
    for day in dates:
        d = date.fromisoformat(day)
        check(day == d.isoformat(), "SESSION_DATE")
        end = datetime.combine(d, time(16), ET)
        if close_times is not None and day in close_times:
            end = instant(close_times[day]).astimezone(ET)
            check(end.date() == d and time(9, 30) < end.time() <= time(16), "SESSION_CLOSE")
        check(end <= cutoff, "FUTURE_CLOSE")


def _pool(peer_returns, recent):
    # Plug-in uncertainty of the common mean plus nonnegative excess dispersion
    # of individual peer means. A single peer cannot identify the latter.
    group = tuple(map(mean, zip(*peer_returns)))
    means = tuple(map(mean, peer_returns))
    n = len(group)
    noise = mean(map(variance, peer_returns)) / n
    between = max(0., variance(means) - noise) if len(means) > 1 else None
    prior_var = variance(group) / n + (between or 0.)
    data_var = variance(recent) / len(recent)
    if min(prior_var, data_var) <= 0:
        return None
    prior, local = mean(group), mean(recent)
    posterior = precision_update(prior, 1 / prior_var, local, 1 / data_var, multiplier=1)
    return dict(mean_bps=posterior["estimate"], posterior_variance_bps2=posterior["posterior_variance"],
                sigma_bps=sqrt(variance(recent)), weight=prior_var / (prior_var + data_var),
                local_mean_bps=local, shrinkage_bps=posterior["estimate"] - local,
                common=dict(mean_bps=prior, prior_variance_bps2=prior_var,
                            between_variance_bps2=between, effective_sessions=n))


def fit_daily(closes, *, instrument_id, peers, market, sector, as_of, dates, close_times=None,
              adjusted=False):
    """Caller pins close-price basis, membership, availability and full exchange calendar.

    dates includes every completed session, even if a price is absent. Ignore prices
    outside the selected window. The result describes close-to-close log returns only.
    """
    peers, dates = tuple(peers), tuple(dates)
    ids = (instrument_id, market, sector, *peers)
    check(all(isinstance(i, str) and i.strip() for i in ids) and len(set(ids)) == len(ids),
          "DAILY_MEMBERS")
    _completed(dates, as_of, close_times)
    days = dates[-22:]
    check(type(adjusted) is bool, "PRICE_BASIS")
    warnings = []
    if len(peers) == 1:
        warnings.append("SINGLE_PEER")
    if not adjusted:
        warnings.append("RAW_CLOSE")
    result = dict(status="degraded", warnings=warnings, adjusted=adjusted, segment="close_to_close", effective_sessions=0,
                  peer_count=len(peers), mean_bps=None, sigma_bps=None, beta_market=None,
                  beta_sector=None, weight=None, common=None)
    if not peers:
        return dict(result, reason="NO_PEERS")
    if len(days) < 22:
        return dict(result, reason="SHORT_HISTORY")
    if any(closes.get(i, {}).get(d) is None for i in ids for d in days):
        return dict(result, reason="MISSING_CLOSE")
    returns = {i: tuple(log_bps(closes[i][a], closes[i][b]) for a, b in zip(days, days[1:]))
               for i in ids}
    panel = tuple(returns[i] for i in peers)
    joint = tuple(zip(map(mean, zip(*panel)), returns[market], returns[sector]))
    moments = _moments(joint, variance_ddof=1)
    gram = moments["centered_bps2"]
    factor_product = gram[1][1] * gram[2][2]
    if factor_product - gram[1][2] ** 2 <= 1e-10 * factor_product:
        return dict(result, reason="SINGULAR_FACTORS")
    try:
        betas = cohort_betas(dict(moments, included_dates=days[1:], observed_sessions=21),
                             method="joint_centered_moments", daily_free_parameters=2)
    except ValueError as exc:
        if str(exc) != "INVALID_RESPONSE_MOMENTS":
            raise
        return dict(result, reason="UNSTABLE_MOMENTS")
    window = recent_third(days[1:])
    budget = sample_budget(window, window, observed_bars=0, effective_bars=0,
                           daily_free_parameters=0, intraday_free_parameters=0)
    pooled = _pool(panel, returns[instrument_id][-len(window):])
    if pooled is None:
        return dict(result, reason="ZERO_VARIANCE")
    result.update(pooled)
    result["common"].update(betas)
    return dict(result, effective_sessions=budget["effective_sessions"], budget=budget,
                beta_market=betas["beta_market"], beta_sector=betas["beta_sector"],
                status="degraded" if warnings else "ok",
                reason=warnings[0] if warnings else None)


def response_scale(n, raw=None):
    """One multiplier for the entire curve. Apply only via prior.daily_increment."""
    check(type(n) is int and n >= 0, "EVENT_COUNT")
    if n < 30:
        return dict(scale=1., weight=0.)
    w = n / (n + 30)
    return dict(scale=min(1.3, max(.7, 1 + w * (_number(raw) - 1))), weight=w)


def _point(events, weights, instrument_id, sign):
    # Average within parent announcement before weighting across parents.
    total = fsum(weights[a] for a in events)
    values = {a: sign * mean(by_id.values()) for a, by_id in events.items()}
    estimate = fsum(weights[a] * values[a] for a in events) / total
    obs = {a: sign * by_id[instrument_id] for a, by_id in events.items()
           if instrument_id in by_id}
    count = len(events)
    error = fsum((weights[a] * (values[a] - estimate) / total) ** 2 for a in events)
    return _number(estimate), obs, _number(count / (count - 1) * error)


def fit_response(rows, *, as_of, sessions, approved, group, instrument_id, direction_sign,
                 previous_announcements=(), t07=252):
    """Offline full curve for one reviewed six-part group. No labels leave this call.

    previous_announcements must be the prior fit's independent IDs in this scope.
    direction_sign is the reviewed group's polarity, removed here and applied by
    daily_increment downstream. Missing points never become zero.
    """
    check(type(group) is tuple and len(group) == 6 and
          all(isinstance(s, str) and s.strip() for s in (*group, instrument_id)), "SCOPE")
    check(type(direction_sign) is int and direction_sign in (-1, 1), "POLARITY")
    rows = tuple(rows)
    audit = inspect_history(rows, as_of=as_of, sessions=sessions, approved=approved, t07=t07)
    check(t07 is not None, "HALF_LIFE_REQUIRED")
    points = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        i, k = row["instrument_id"], row["k"]
        _, scope, parent, _ = approved[row["event_id"], i, k]
        if scope != group:
            continue
        for side in ("overnight", "intraday"):
            if row[side]["state"] == "observed":
                dest = points[side, k][parent]
                check(i not in dest, "UNRESOLVED_REVISION")
                dest[i] = (row["trading_date"], row[side]["residual_bps"])
    return _curve(points, audit, instrument_id, direction_sign, set(previous_announcements))


def _curve(points, audit, instrument_id, sign, previous):
    parents = {a for events in points.values() for a in events}
    result = dict(status="degraded", group_events=len(parents), mature_sessions=audit["mature_sessions"],
                  new_events=len(parents - previous), scale=None, weight=None,
                  instrument_events=0, h_on=[], h_id=[])
    if audit["overlapping_segments"]:
        return dict(result, reason="JOINT_FIT_REQUIRED")
    if not parents - previous:
        return dict(result, reason="NO_NEW_SAMPLE")
    if audit["mature_sessions"] < 10:
        return dict(result, reason="SHORT_LIBRARY")
    if len(parents) < 15:
        return dict(result, reason="SHORT_GROUP")
    pairs = defaultdict(list)
    usable = set()
    for side, key in (("overnight", "h_on"), ("intraday", "h_id")):
        for k in range(11):
            events = points.get((side, k), {})
            point = dict(eligible_events=len(events))
            result[key].append(point)
            if len(events) < 15:
                point["unavailable_reason"] = "SHORT_POINT"
                continue
            weights, values = {}, {}
            for parent, records in events.items():
                days = {day for day, _ in records.values()}
                check(len(days) == 1, "PARENT_DATE_CONFLICT")
                weights[parent] = audit["history_weights"][next(iter(days))]
                values[parent] = {i: v for i, (_, v) in records.items()}
            if min(weights.values()) <= 0:
                return dict(result, reason="WEIGHT_UNDERFLOW")
            estimate, observed, error = _point(values, weights, instrument_id, sign)
            point.update(increment_bps=estimate, variance_bps2=error)
            usable.update(events)
            for parent, value in observed.items():
                if estimate:
                    pairs[parent].append((weights[parent], estimate, value))
    if not usable:
        return dict(result, reason="SHORT_POINT")
    if not usable - previous:
        return dict(result, reason="NO_NEW_ELIGIBLE_SAMPLE", h_on=[], h_id=[])
    # Through-origin weighted slope. Normalize by observed points per parent
    # so long histories do not turn one announcement into many votes.
    n = result["instrument_events"] = len(pairs)
    raw = None
    if n >= 30:
        xy = fsum(w * x * y / len(p) for p in pairs.values() for w, x, y in p)
        xx = fsum(w * x * x / len(p) for p in pairs.values() for w, x, _ in p)
        if not xx:
            return dict(result, reason="NO_SCALE_SUPPORT")
        raw = xy / xx
    scaling = response_scale(n, raw)
    scale_variance = 0.
    if raw is not None:
        # Condition on the common curve. Sum scores within parent before
        # squaring, retaining the pre-clamp uncertainty after shrinkage.
        scores = (fsum(w * x * (y - raw * x) / len(p) for w, x, y in p)
                  for p in pairs.values())
        scale_variance = _number(n / (n - 1) * scaling["weight"] ** 2
                                 * fsum((s / xx) ** 2 for s in scores))
    return dict(result, **scaling, raw_scale=raw, scale_variance=scale_variance,
                status="ok", reason=None)
