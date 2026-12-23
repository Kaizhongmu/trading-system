"""Part 2 offline split and test arithmetic. No fitting, new factors or publication.

The caller authenticates the point-in-time calendar, complete sample/exclusion
ledger and preregistered family. Diagnostic outputs are not release receipts.
"""
from __future__ import annotations

from datetime import timedelta
from fractions import Fraction
from math import inf, nextafter, sqrt
from sys import float_info

from .baseline import _number, _references
from .calibration import log_score
from .core import canonical, check, digest, instant, validate
from .monitoring import adjusted_q
from .sessions import trading_days


def _partition(groups, dates, split, fit_at, test_start, test_end, embargo):
    """Half-open support intervals. Purge overlaps before applying the gap."""
    train, purged, deferred, gap = [], [], [], []
    for index, day in enumerate(dates[:split]):
        for key, start, end, ready in groups[day]:
            if start < test_end and test_start < end:
                purged.append(key)
            elif index >= split - embargo:
                gap.append(key)
            elif ready > fit_at:
                deferred.append(key)
            else:
                train.append(key)
    return dict(train=tuple(train), purged=tuple(purged),
                immature=tuple(deferred), embargoed=tuple(gap))


def _check_fit(fit, start):
    check(fit < start - timedelta(minutes=30), "RESERVED_PREOPEN")


def walk_forward(samples, *, sessions, as_of, fit_times, train_days=252, test_days=10,
                 embargo=1):
    """S31–33. Produce disjoint test folds and the original row keys per split.

    samples maps each open session to verified (key, slot_end, matured_at)
    tuples. An empty session remains in the calendar. Each fit is frozen
    before the first test open. The caller separately fences validation and
    unused final holdouts and fits all transforms only on the returned train.
    """
    check(all(type(n) is int for n in (train_days, test_days, embargo)) and
          60 <= train_days <= 756 and 5 <= test_days <= 60 and 0 <= embargo <= 5,
          "SPLIT_WINDOW")
    sessions = tuple(sessions)
    cutoff = instant(as_of)
    calendar = {s["session_date"]: s for s in sessions}
    days = trading_days(sessions, as_of)
    check(set(samples) == set(days), "SPLIT_CALENDAR")
    groups, seen = {}, set()
    for day in days:
        opening, close = (instant(calendar[day][field]) for field in ("open_at", "close_at"))
        groups[day] = []
        for key, slot_end, matured_at in samples[day]:
            _references(key)
            start, ready = instant(slot_end), instant(matured_at)
            end = start + timedelta(minutes=6)
            check(key not in seen and opening < start and end <= close and end <= ready,
                  "SPLIT_LABEL")
            seen.add(key)
            groups[day].append((key, start, end, ready))
    width = train_days + embargo
    folds = []
    starts = range(width, len(days) - test_days + 1, test_days)
    check(starts and set(fit_times) == {days[i] for i in starts}, "SPLIT_CUTOFFS")
    for i in starts:
        dates = days[i-width:i+test_days]
        fit = instant(fit_times[days[i]])
        start = instant(calendar[days[i]]["open_at"])
        end = instant(calendar[dates[-1]]["close_at"])
        _check_fit(fit, start)
        check(end <= cutoff and
              all(instant(calendar[d]["available_at"]) <= fit for d in dates), "FOLD_TIME")
        fold = _partition(groups, dates, width, fit, start, end, embargo)
        tests, pending = [], []
        for day in dates[width:]:
            for key, _, _, ready in groups[day]:
                (tests if ready <= cutoff else pending).append(key)
        folds.append(dict(fold, fit_at=fit_times[days[i]], train_dates=dates[:train_days],
                          embargo_dates=dates[train_days:width], test_dates=dates[width:],
                          test=tuple(tests), pending=tuple(pending)))
    return dict(folds=tuple(folds), incomplete_dates=days[width+len(folds)*test_days:])


def score_deltas(actual_bps, forecast, controls, *, ofi_mode):
    """Distributions for one authenticated observation (mean, sigma) in log bps."""
    required = {"zero_prediction", "market_beta", "ofi_only", "g_equal_one"}
    check(set(controls) in (required, required | {"without_factor"}) and
          controls["zero_prediction"][0] == 0, "CONTROL_SET")
    check(ofi_mode in ("TRUE_OFI", "MISSING", "SIGNED_VOLUME_PROXY"), "FLOW_MODE")
    check(ofi_mode == "TRUE_OFI" or controls["ofi_only"] is None, "PROXY_AS_OFI")
    score = log_score(actual_bps, *forecast)
    return {key: None if dist is None else _number(score - log_score(actual_bps, *dist))
            for key, dist in controls.items()}


def _p_value(t, df):
    """One-sided Student survival probability. Imported only for offline inference."""
    from mpmath import mp

    ctx = mp.clone()
    ctx.prec = 2 * float_info.mant_dig
    x = ctx.mpf(df) / (df + ctx.mpf(t) ** 2)
    tail = ctx.betainc(ctx.mpf(df) / 2, 0.5, 0, x, regularized=True) / 2
    return _number(float(tail if t >= 0 else 1 - tail))


def _daily_number(value):
    """Carry exact paired differences through both the t and S39 amplitude checks."""
    if type(value) is Fraction:
        return value
    return Fraction(str(_number(value)))


def _moments(daily):
    """Exact first and second sums, grouped only inside the current test."""
    # Decimal observations often share denominators. Add their integer numerators
    # before doing rational reductions. No retained state across dates or calls.
    groups = {}
    for x in daily:
        p, q = x.numerator, x.denominator
        total, squares = groups.get(q, (0, 0))
        groups[q] = total + p, squares + p*p
    return (sum(Fraction(total, q) for q, (total, _) in groups.items()),
            sum(Fraction(squares, q*q) for q, (_, squares) in groups.items()))


def day_test(clusters, *, aggregation, alternative):
    """Paired test of independent daily aggregates, never count slots as days.

    Each caller-verified trading-day key maps to paired differences for that
    day. An incomplete pair excludes its day, recorded separately. The
    aggregation and target must be fixed before looking at test outcomes.
    """
    check(aggregation in ("mean", "sum") and alternative in ("greater", "less"),
          "TEST_POLICY")
    daily, missing = [], []
    for day, values in clusters.items():
        values = tuple(values)
        if not values or None in values:
            missing.append(day)
            continue
        if len(values) == 1:
            daily.append(_daily_number(values[0]))
            continue
        total = sum(_daily_number(v) for v in values)
        daily.append(total / len(values) if aggregation == "mean" else total)
    n = len(daily)
    summed, squares = _moments(daily)
    mean = _number(float(summed / n)) if n else None
    report = dict(paired_sessions=n, mean=mean, excluded_sessions=tuple(missing),
                  alternative=alternative, aggregation=aggregation)
    if n < 2 or all(x == daily[0] for x in daily):
        return dict(report, status="UNAVAILABLE", reason="NO_STANDARD_ERROR")
    # S34/S39 use strict boundaries. Keep daily decimal sums exact through
    # t squared, including which side of 2 and 3 survives float conversion.
    square = summed * summed
    t2 = (n - 1) * square / (n * squares - square)
    magnitude = _number(sqrt(t2))
    if magnitude in (2, 3) and t2 != magnitude * magnitude:
        magnitude = nextafter(magnitude, inf if t2 > magnitude * magnitude else 0)
    t = -magnitude if summed < 0 else magnitude
    p_value = _p_value(t if alternative == "greater" else -t, n - 1)
    check(0 <= p_value <= 1, "P_VALUE")
    return dict(report, status="MEASURED", t=t, p_raw=p_value)


def shadow_deterioration(daily_deltas):
    """S37–39. Ordered reviewed (session, candidate minus control nats/day).

    Omitted evidence is never zero. None denotes a missing day in the ledger.
    This only reports a diagnostic for shadow review, without changing state.
    """
    observed, previous, missing = [], None, []
    for day, delta in daily_deltas:
        check(day is not None and (previous is None or previous < day), "SHADOW_ORDER")
        previous = day
        if delta is None:
            missing.append(day)
        else:
            observed.append((day, _daily_number(delta)))
    window = observed[-10:]
    test = day_test({d: (value,) for d, value in window}, aggregation="sum",
                    alternative="less")
    eligible = len(window) == 10 and test["status"] == "MEASURED"
    # Exact comparison of decimal inputs at the strict 0.005 nats/day boundary.
    total = sum(value for _, value in window)
    alarm = eligible and test["t"] < -2 and total < -10 * Fraction("0.005")
    return dict(test=test, window=tuple(d for d, _ in window), missing=tuple(missing),
                eligible=eligible, shadow_alert=alarm, production_changed=False)


def family_tests(hypotheses, reports):
    """R12. Keep failed screens. Only mathematically testable items have p and q."""
    check(type(hypotheses) in (tuple, list), "FAMILY_REGISTRY")
    names = tuple(hypotheses)
    _references(*names)
    check(names and set(names) == set(reports) and len(names) == len(reports),
          "INCOMPLETE_FAMILY")
    p_values, missing = {}, {}
    for key in names:
        row = reports[key]
        check(row["alternative"] == "greater", "TEST_DIRECTION")
        if row["status"] == "UNAVAILABLE":
            _references(row["reason"])
            missing[key] = row["reason"]
            continue
        check(row["status"] == "MEASURED" and type(row["paired_sessions"]) is int
              and row["paired_sessions"] >= 2, "FAMILY_TEST")
        check(row["p_raw"] == _p_value(_number(row["t"]), row["paired_sessions"] - 1)
              and (_number(row["mean"]) > 0) == (row["t"] > 0)
              and (row["mean"] < 0) == (row["t"] < 0), "TEST_STATISTICS")
        p_values[key] = row["p_raw"]
    q = adjusted_q(tuple(p_values), p_values, method="BY") if p_values else {}
    return dict(adjustment="BY", registered=len(names), test_count=len(p_values),
                unavailable=missing, q_adjusted=q)


def factor_screen(n, t, q):
    """Separate first screen, t and BY paths. No joint FDR guarantee claimed."""
    check(type(n) is int and n >= 0 and 0 <= _number(q) <= 1, "SCREEN_ARGUMENTS")
    if n < 60 or _number(t) <= 2:
        return False
    return t >= 3 or q < 0.10


def _comparison(result, effective_sessions, *, factor=False):
    if result["status"] == "UNAVAILABLE":
        return False
    n = result["paired_sessions"]
    check(type(n) is int and 2 <= n <= effective_sessions, "PAIRED_SESSIONS")
    if factor:
        return factor_screen(n, result["t"], result["q_adjusted"])
    return n >= 60 and _number(result["t"]) > 2


def _net_gate(net, t22):
    if t22 is None:
        return False
    check(0.01 <= _number(t22) <= 0.10, "T22_LEVEL")
    if net["status"] != "MEASURED":
        return False
    p = _number(net["p_negative"])
    check(0 <= p <= 1 and ((_number(net["net_bps_per_day"]) >= 0 and p >= 0.5)
                           or (net["net_bps_per_day"] < 0 and p <= 0.5)), "NEGATIVE_TEST")
    return p >= t22


def inspect_candidate(training, evaluation, *, family, verified_digest, t22):
    """Recheck a reviewed pair of frozen messages. Never release or fit a model.

    The independent verifier binds the two messages, predeclared hypothesis
    IDs, complete reports and mapping from comparisons to test IDs, verifies
    version/split/OFI/cost evidence and single use of the holdout. Unavailable
    comparisons are retained separately. T22 must be externally authorized.
    """
    validate("predictions.training", training)
    validate("predictions.evaluation", evaluation)
    check(digest(canonical([training, evaluation, family, t22])) == verified_digest,
          "TRAINING_BINDING")
    n = evaluation["effective_sessions"]
    controls, task = evaluation["controls"], training["task"]
    check(evaluation["model_version"] == training["candidate_model_version"]
          and evaluation["evaluation_id"] == training["evaluation_id"]
          and evaluation["family_id"] == family["family_id"]
          and evaluation["window_start"] <= evaluation["window_end"]
          and type(n) is int and n <= evaluation["observations"]
          and training["training_sessions"] <= training["training_observations"]
          and controls["part"] == "PART2", "TRAINING_SCOPE")
    tested = family_tests(family["hypotheses"], family["reports"])
    check(evaluation["test_count"] == tested["test_count"], "FAMILY_COUNT")
    ofi = controls["ofi_only"]
    rows = {k: controls[k] for k in ("market_beta", "zero_prediction", "g_equal_one")}
    rows["ofi_only"] = ofi["result"] if ofi.get("mode") == "TRUE_OFI" else ofi
    candidate = evaluation["new_factor"]
    forward = task["kind"] == "FORWARD_TEST"
    check(forward == (candidate["status"] == "CANDIDATE"), "FORWARD_TASK")
    if forward:
        rows["without_factor"] = pair = candidate["comparison_without_factor"]
        base = task["without_candidate_model_version"]
        check(candidate["candidate_id"] == task["candidate_id"]
              and base != evaluation["model_version"]
              and (pair["status"] == "UNAVAILABLE" or pair["baseline_version"] == base),
              "ABLATION_SCOPE")
    links = family["comparison_ids"]
    check(set(links) == set(rows) and len(set(links.values())) == len(rows)
          and set(links.values()) <= set(family["reports"]), "TEST_IDS")
    passed = {}
    for name, result in rows.items():
        key = links[name]
        report = family["reports"][key]
        check(result["status"] == report["status"], "COMPARISON_STATUS")
        if result["status"] == "MEASURED":
            check(result["q_adjusted"] == tested["q_adjusted"][key]
                  and result["mean_log_score_delta_nats_day"] == report["mean"]
                  and all(result[k] == report[k] for k in ("t", "p_raw", "paired_sessions")),
                  "COMPARISON_MISMATCH")
        passed[name] = _comparison(result, n, factor=name == "without_factor")
    cost_ok = _net_gate(evaluation["net_return"], t22)
    blocked = [name for name, ok in passed.items()
               if not ok and (name != "g_equal_one" or training["g"]["mode"] == "LOOKUP")]
    if not cost_ok:
        blocked.append("net_return")
    return dict(comparisons=passed, blockers=tuple(blocked), cost_ok=cost_ok,
                require_g_fallback=not passed["g_equal_one"], family=tested,
                production_changed=False, released=False)
