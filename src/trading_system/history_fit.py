"""Local historical six-minute regression experiment. No business route or release."""
from __future__ import annotations

from datetime import timedelta
from math import fsum, isfinite, sqrt
from operator import itemgetter, mul
from pathlib import Path
import sys

from . import training
from .core import ET, SafeParser, canonical, check, digest, instant
from .historical_factors import historical_features, historical_labels
from .history_calendar import evaluation_sessions
from .history_sample import load_sample
from .shadow_exchange import private_dir, timestamp
from .slots import HORIZON, MINUTE, slot_schedule

_NAMES = ("bar_2_bps", "momentum_5_bps", "momentum_15_bps", "momentum_30_bps")
_RIDGE = 0.1
_TRAIN, _GAP, _MIN_DAYS = 100, 1, 60


def _mean(xs):
    return fsum(xs) / len(xs)


def _solve(matrix, rhs):
    """Fixed positive ridge makes the centered normal matrix positive definite."""
    rows = [list(row) + [val] for row, val in zip(matrix, rhs)]
    for i, row in enumerate(rows):
        pivot = row[i]
        check(isfinite(pivot) and pivot > 0, "FIT_PIVOT")
        row[:] = [v/pivot for v in row]
        for j, other in enumerate(rows):
            if i != j:
                other[:] = [a - other[i]*b for a, b in zip(other, row)]
    return [row[-1] for row in rows]


def _predict(model, x):
    return model["intercept_bps"] + fsum(b*(v-m)/s for v, m, s, b in zip(
        x, model["means"], model["scales"], model["weights_bps"]))


def _sigma(model, rows, points):
    """Avoid per-row generators for the two common widths. Keep multiply before divide."""
    center = model["intercept_bps"]
    b, m, s = model["weights_bps"], model["means"], model["scales"]
    pairs = zip(rows, points)
    if len(b) == 4:
        b0, b1, b2, b3 = b
        m0, m1, m2, m3 = m
        s0, s1, s2, s3 = s
        residuals = (r[4] - (center + fsum((
            b0*(x[0]-m0)/s0, b1*(x[1]-m1)/s1,
            b2*(x[2]-m2)/s2, b3*(x[3]-m3)/s3))) for r, x in pairs)
    elif len(b) == 5:
        b0, b1, b2, b3, b4 = b
        m0, m1, m2, m3, m4 = m
        s0, s1, s2, s3, s4 = s
        residuals = (r[4] - (center + fsum((
            b0*(x[0]-m0)/s0, b1*(x[1]-m1)/s1,
            b2*(x[2]-m2)/s2, b3*(x[3]-m3)/s3,
            b4*(x[4]-m4)/s4))) for r, x in pairs)
    else:
        residuals = (r[4] - _predict(model, x) for r, x in pairs)
    return sqrt(fsum(e**2 for e in residuals)/len(rows))


def _normal(columns, target):
    """One window only. Mirror the normal matrix, never reorder rows or fuse products."""
    n = len(target)
    gram = []
    for i, col in enumerate(columns):
        row = [previous[i] for previous in gram]
        for j in range(i, len(columns)):
            row.append(fsum(map(mul, col, columns[j]))/n + (_RIDGE if i == j else 0))
        gram.append(row)
    return gram, [fsum(map(mul, col, target))/n for col in columns]


def _fit(rows):
    return _fit_terms(rows)[0]


def _fit_terms(rows):
    """One local fit. Retain its arithmetic only for an immediate paired extension."""
    check(len({r[0] for r in rows}) >= _MIN_DAYS, "INSUFFICIENT_TRAINING_DAYS")
    columns = list(zip(*map(itemgetter(3), rows)))
    check(len(columns) == len(_NAMES), "FIT_WIDTH")
    means, scales, features = [], [], []
    for c in columns:
        mean = _mean(c)
        scale = sqrt(fsum((v-mean)**2 for v in c) / len(c))
        check(isfinite(scale) and scale > 0, "FIT_SCALE")
        means.append(mean)
        scales.append(scale)
        features.append([(v-mean)/scale for v in c])
    y = [r[4] for r in rows]
    center = _mean(y)
    target = [v-center for v in y]
    gram, rhs = _normal(features, target)
    model = dict(features=list(_NAMES), means=means, scales=scales, ridge=_RIDGE,
                 intercept_bps=center, weights_bps=_solve(gram, rhs))
    model["sigma_bps"] = _sigma(model, rows, map(itemgetter(3), rows))
    model["zero_sigma_bps"] = sqrt(fsum(map(mul, y, y))/len(y))
    check(min(model["sigma_bps"], model["zero_sigma_bps"]) > 0, "FIT_SIGMA")
    canonical(model)
    return model, (rows, model, features, target, gram, rhs)


def _extend_normal(rows, model, terms, column):
    """Complete the final column without recomputing any of the old dot products."""
    source, base, columns, target, gram, rhs = terms
    n = len(target)
    check(source is rows and base is model and len(rows) == n == len(column), "FIT_PAIR")
    cross = [fsum(map(mul, c, column))/n for c in columns]
    expanded = [row + [v] for row, v in zip(gram, cross)]
    expanded.append(cross + [fsum(map(mul, column, column))/n + _RIDGE])
    return expanded, rhs + [fsum(map(mul, column, target))/n]


def _metrics(model, rows):
    check(rows, "NO_VALIDATION_ROWS")
    controls = dict(zero_prediction=(0, model["zero_sigma_bps"]), market_beta=None,
                    ofi_only=None, g_equal_one=None)
    errors, actual, daily = [], [], {}
    for day, _, _, x, y in rows:
        mu = _predict(model, x)
        delta = training.score_deltas(y, (mu, model["sigma_bps"]), controls,
                                      ofi_mode="MISSING")["zero_prediction"]
        daily.setdefault(day, []).append(delta)
        errors.append(y-mu)
        actual.append(y)
    def measures(values):
        return dict(mae_bps=fsum(map(abs, values))/len(values),
                    rmse_bps=sqrt(fsum(x*x for x in values)/len(values)))
    deltas = [_mean(scores) for scores in daily.values()]
    return dict(model=measures(errors), zero=measures(actual),
                mean_daily_log_gain_nats=_mean(deltas), positive_days=sum(d > 0 for d in deltas),
                evaluated_days=len(deltas), validation_shortfall=max(0, _MIN_DAYS-len(deltas)))


def _examples(bars, session, grid, index):
    day = session["session_date"]
    args = dict(day=day, close=instant(session["close_at"]).astimezone(ET).strftime("%H:%M"))
    features = historical_features(bars, **args)
    check(tuple(features) == grid, "FEATURE_GAP")
    frozen = []
    for t, f in features.items():
        if instant(t) < instant(session["open_at"]) + 30*MINUTE:
            continue
        period = f["periods"]["2"]
        check(period["end_at"] == t and f["normalization"] is None, "FEATURE_CLOCK")
        x = (period["return_bps"], *(f["momentum_bps"][w] for w in ("5", "15", "30")))
        check(all(type(v) in (int, float) and isfinite(v) for v in x), "MISSING_FEATURE")
        frozen.append((t, x))
    labels = historical_labels(bars, **args)
    check(tuple(labels) == grid, "LABEL_GAP")
    rows = []
    for t, x in frozen:
        outcome = labels[t]
        check(instant(outcome["horizon_end"]) == instant(t) + HORIZON <= instant(session["close_at"])
              and isfinite(outcome["return_bps"]), "HORIZON")
        rows.append((day, t, index, x, outcome["return_bps"]))
    return rows


def _collect(sample, sessions, *, embargo=False):
    rows, groups = [], {}
    complete = absent = incomplete = missing = warmup = all_present = usable = 0
    for s in sessions:
        day = s["session_date"]
        groups[day] = []
        opening = instant(s["open_at"])
        close = instant(s["close_at"]).astimezone(ET).strftime("%H:%M")
        grid = slot_schedule(s, slot_minutes=2, as_of=s["available_at"])
        todays, present = [], 0
        for i, symbol in enumerate(sample.symbols):
            tape = sample.minutes(symbol, day, close=close)
            if not tape["complete"]:
                if tape["bars"]:
                    incomplete += 1
                    missing += len(tape["missing"])
                else:
                    absent += 1
                continue
            check(not tape["missing"] and len(tape["bars"]) ==
                  (instant(s["close_at"])-opening)//MINUTE, "SHORT_TAPE")
            complete += 1
            present += 1
            if embargo:
                # Calendar support only. No feature, label or scaler reads this day's prices.
                groups[day].append(((day, i), opening, instant(s["close_at"]), instant(s["close_at"])))
                continue
            part = _examples(tape["bars"], s, grid, i)
            warmup += len(grid)-len(part)
            todays.extend(part)
        all_present += present == len(sample.symbols)
        usable += present > 0
        for row in sorted(todays):
            end = instant(row[1]) + HORIZON
            # Use full morning prefix as conservative support. End is a replay index only.
            groups[day].append((row[:3], opening, end, end))
            rows.append(row)
    return rows, groups, dict(first_day=sessions[0]["session_date"], last_day=sessions[-1]["session_date"],
                              calendar_days=len(sessions), any_complete_days=usable,
                              joint_complete_days=all_present, complete_symbol_days=complete,
                              absent_symbol_days=absent, incomplete_symbol_days=incomplete,
                              missing_minutes_on_present_days=missing, warmup_slots=warmup,
                              observations=len(rows))


def _experiment(sample, sessions):
    days = [s["session_date"] for s in sessions]
    check(len(days) == 127 and days == sorted(set(days)) and len(sample.symbols) == 4
          and all({d["date"] for d in sample.daily(symbol)} <= set(days)
                  for symbol in sample.symbols), "HISTORY_SCOPE")
    split = _TRAIN + _GAP
    train, groups, left = _collect(sample, sessions[:_TRAIN])
    _, blocked, gap = _collect(sample, sessions[_TRAIN:split], embargo=True)
    groups.update(blocked)
    fit_boundary = instant(sessions[_TRAIN-1]["close_at"])
    test_start = instant(sessions[split]["open_at"])
    training._check_fit(fit_boundary, test_start)
    partition = training._partition(groups, days, split, fit_boundary, test_start,
                                    instant(sessions[-1]["close_at"]), _GAP)
    check(len(partition["embargoed"]) == gap["complete_symbol_days"], "HISTORY_EMBARGO")
    keep = set(partition["train"])
    fit = [r for r in train if r[:3] in keep]
    check(len(fit) == len(keep), "TRAIN_KEYS")
    model = _fit(fit)
    pin = digest(canonical(model))
    validation, _, right = _collect(sample, sessions[split:])
    metrics = _metrics(model, validation)
    check(digest(canonical(model)) == pin, "MODEL_CHANGED")
    return dict(train=left, embargo=gap, validation=right, metrics=metrics, model=model,
                model_sha256=pin, fit_rows=len(fit), purged=len(partition["purged"]),
                immature=len(partition["immature"]), min_days=_MIN_DAYS)


def evaluate(path: Path, pin: str):
    """Only the private, four-member, unadjusted 2022 H2 archive is supported."""
    private_dir(path.parent)
    sample = load_sample(path, pin)
    calendar = evaluation_sessions(available_at=timestamp())
    sessions = [s for s in calendar if s["open_at"]]
    report = _experiment(sample, sessions)
    return dict(report, schema="HISTORY-FIT-1", archive_pin=pin,
                calendar_version=calendar[0]["calendar_version"], target="return_6min_bps",
                slot_minutes=2, scope="SAMPLE_ONLY", point_in_time=False, eligible=False,
                production_changed=False, released=False, effective_sessions=0, day_credit=0,
                limits=["NO_RECEIPT_TIMES", "NO_VERIFIED_HALTS", "NO_DEPTH", "NO_TRUE_OFI",
                        "NO_MARKET_BETA_CONTROL", "NO_G_CONTROL", "NO_FILLS", "NO_PRIOR",
                        "NO_VERIFIED_20D_252D_REFERENCE", "NO_NEWS", "NO_FINAL_HOLDOUT"])


def main():
    parser = SafeParser(description=__doc__)
    parser.add_argument("sample", type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    try:
        archive_pin = sys.stdin.readline(67).strip()
        expected = sys.stdin.readline(67).strip() if args.verify else None
        output = canonical(evaluate(args.sample, archive_pin)) + b"\n"
        if args.verify:
            check(expected == digest(output), "FIT_VERIFICATION")
            print("VERIFIED SAMPLE_ONLY NO_CREDIT")
        else:
            sys.stdout.buffer.write(output)
        return 0
    except (ValueError, AttributeError, KeyError, IndexError, OSError, ArithmeticError, TypeError):
        print("HISTORY_FIT_BLOCKED", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
