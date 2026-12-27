"""Purged post-close training. Only immutable, matured history enters fits."""
from __future__ import annotations

from collections import Counter, defaultdict
from math import fsum, sqrt

from .. import conditional_gate, training
from ..core import check, instant
from ..history_fit import _solve
from ..slots import HORIZON, MINUTE, latency_status
from ..observations import volume_ratio
from .signal_factors import (
    REGIMES,
    RULE,
    EVENING_RULE,
    evening_ratio,
    bounds,
    normalize,
    number,
    pin,
    scope,
    table,
)
from .candle_signal import component
from .signal_kernel import branch, check_transform, drift, major_event, probabilities, verified, window
from .signal_plan import complete_day, first_slot, planned, verify_issue

# S31-S35, R12 and Q34. A study fit has no effect on these gates.
TRAIN, TEST, EMBARGO, OOS, RETEST, SHADOW = 252, 10, 1, 60, 5, 10
SEED = ("c2_doji_body_ratio", "c2_upper_long", "c2_lower_long")
DEFAULTS = dict(
    ridge=0.1, other_penalty=2.0, gate_pseudocount=10.0, evening_ratio=EVENING_RULE["default"]
)
GATE_RANGES = conditional_gate.RANGES


def parameters(settings):
    options = settings.get("signal", {})
    check(type(options) is dict and options.keys() <= DEFAULTS.keys(), "SIGNAL_OPTIONS")
    out = dict(DEFAULTS, **options)
    evening_ratio(settings)
    check(
        all(number(x) for x in out.values())
        and 0.01 <= out["ridge"] <= 1
        and 1 <= out["other_penalty"] <= 5
        and 1 <= out["gate_pseudocount"] <= 60,
        "SIGNAL_PARAMETERS",
    )
    return out


def schedule(calendar, at):
    """Calendar holes occupy a date and block credit, even on a short week."""
    now = instant(at)
    closed, target = {}, None
    for row in calendar or ():
        if not row.get("open_at"):
            continue
        opening, close = bounds(row)
        check(instant(row["available_at"]) <= now, "FUTURE_CALENDAR")
        check(not (opening <= now < close), "NO_INTRADAY_FIT")
        if close <= now:
            if closed:
                last = next(reversed(closed))
                check(
                    row["previous_session"] == last
                    and closed[last]["next_session"] == row["session_date"],
                    "CALENDAR_HOLE",
                )
            closed[row["session_date"]] = row
        elif target is None:
            target = row["session_date"]
    if target is None and closed:
        target = closed[next(reversed(closed))]["next_session"]
    return closed, target


def _check_feature(f, session, settings, now, *, closed=True):
    """The shared quote-quality gate is independent of whether a forecast was issued."""
    slot = f["slot"]
    width = settings["minutes"]
    opening, close = bounds(session)
    check(type(slot) is int and slot >= 0, "SLOT_ID")
    end = opening + (slot + 1) * width * MINUTE
    available = instant(f["available_at"])
    check(
        f["gaps"] == []
        and verified(f)
        and f["day"] == session["session_date"]
        and f["scope"] == scope(settings)
        and f["slot_end"] == end.isoformat()
        and f["duration"] == (close - opening) // MINUTE
        and latency_status(available - end) == "READY"
        and end + HORIZON <= close
        and (not closed or close <= now)
        and available <= now
        and isinstance(f["card_digest"], str)
        and f["card_digest"]
        and number(f["raw"]["volume"])
        and f["raw"]["volume"] >= 0
        and not f["quality"].get("global_stop")
        and not {"actual_bps", "prediction", "matured_at"}.intersection(f),
        "SAMPLE_BINDING",
    )
    if closed:
        check(not f["quality"]["restart_minute"], "INTERRUPTION")
    if f.get("ofi_mode") == "TRUE_OFI":
        receipt = f["quality"].get("flow_receipt")
        check(
            receipt and all(receipt[k].strip() for k in ("reference", "venue", "source", "version")),
            "MISSING_OFI_EVIDENCE",
        )
    else:
        check(f["raw"].get("ofi") is None, "PROXY_AS_OFI")
    return opening, end, available


def _check_sample(row, session, settings, now):
    day, slot = row["day"], row["slot"]
    f, card = row["features"], row["card"]
    width = settings["minutes"]
    opening, end, available = _check_feature(f, session, settings, now)
    check(
        type(slot) is int and slot == f["slot"] and f["card_digest"] == pin(card),
        "SAMPLE_BINDING",
    )
    check(
        row["cost_bps"] == f["cost_bps"] and (row["cost_bps"] is None or number(row["cost_bps"])),
        "COST_BINDING",
    )
    # Without a label clock, even a past value cannot establish availability.
    check(row.get("matured_at"), "MISSING_LABEL_CLOCK")
    ready = instant(row["matured_at"])
    check(end + HORIZON <= ready <= now, "IMMATURE_LABEL")
    pred = row.get("prediction")
    check(pred is not None, "PREDICTION_NOT_SEALED")
    if f["cost_bps"] is not None:
        check(f["quality"].get("cost_receipt"), "MISSING_COST_RECEIPT")
    check(
        verified(pred)
        and pred.get("status")
        in ("RESEARCH_DRIFT", "RESEARCH_CANDLE", "RESEARCH_FIT", "VALIDATED_RESEARCH")
        and number(pred.get("mean_bps"))
        and pred["cost_bps"] == row["cost_bps"]
        and pred["features_digest"] == f["digest"]
        and pred["card_version"] == card["version"]
        and pred["day"] == day
        and type(pred["slot"]) is int
        and pred["slot"] == slot
        and instant(pred["slot_end"]) == end
        and instant(pred["horizon_end"]) == end + HORIZON
        and available <= instant(pred["issued_at"]) < ready
        and latency_status(instant(pred["issued_at"]) - end) == "READY",
        "PREDICTION_NOT_SEALED",
    )
    issued = instant(pred["issued_at"])
    # A model can have been frozen well before the target session. Older
    # ledgers lack that field, so fall back to their prior freeze or open.
    frozen = pred.get("transform_at", f.get("transform_at"))
    transform_at = instant(frozen or card.get("at") or session["open_at"])
    check(
        f.get("transform_at", frozen) == frozen
        and (frozen is None or (frozen and transform_at < opening))
        and ("state_digest" not in pred or isinstance(pred["state_digest"], str))
        and instant(session["available_at"]) <= transform_at <= opening,
        "TRANSFORM_CLOCK",
    )
    if pred.get("comparison_plan"):
        check(
            instant(row["input_cutoff"]) == instant(pred["input_cutoff"]) == available, "FEATURE_CUTOFF"
        )
        check_transform(pred, f, row.get("transform"))
    major = major_event(pred.get("event"), end)
    check(number(row["actual_bps"]), "NO_LABEL")
    probs = probabilities(card)
    win = window(card, slot, end, f["duration"], width)
    baseline = drift(win, card["mu_id"], f["r_sofar_bps"])
    plan = verify_issue(pred, f, width, baseline)
    return dict(
        day=day,
        slot=slot,
        end=end,
        ready=ready,
        transform_at=transform_at,
        card_digest=f["card_digest"],
        state_digest=pred.get("state_digest"),
        plan_digest=plan,
        comparison_mode=f["ofi_mode"],
        comparison_ref=(f["quality"]["flow_receipt"]["version"] if f["ofi_mode"] == "TRUE_OFI" else None),
        issued=issued,
        card=card,
        win=win,
        realized=f["r_sofar_bps"],
        y=row["actual_bps"],
        # The archive stays read-only. standardize builds detached working
        # values, using only the selected fields when observations are given.
        raw=f["raw"],
        drift=baseline,
        candle=component(f, win.sigma_bps),
        cost=f["cost_bps"],
        market=card["beta_market"] * f["raw"]["market_bps"],
        probs=probs,
        key=branch(card, probs, major),
        major=major,
        row=row,
    )


def _group(records, days, settings, at, read_point):
    """A complete day contains every planned slot, once, in issuance order."""
    now, width = instant(at), settings["minutes"]
    groups, errors, invalid = defaultdict(dict), Counter(), set()
    last = None
    for row in records:
        day = row.get("day") if type(row) is dict else None
        if not isinstance(day, str) or day not in days:
            errors["NO_CLOSED_SESSION"] += 1
            continue
        try:
            point = read_point(row, days[day], settings, now)
            key = day, point["slot"]
            check(last is None or key > last, "DUPLICATE_OR_UNORDERED")
            last = key
            groups[day][point["slot"]] = point
        except (KeyError, ValueError, AttributeError, TypeError, OverflowError) as exc:
            invalid.add(day)
            errors[str(exc) if type(exc) is ValueError else "INVALID_SAMPLE"] += 1
    usable = {}
    for day, session in days.items():
        opening, close = bounds(session)
        duration = (close - opening) // MINUTE
        group = groups[day]
        if (
            day in invalid
            or len(group) != (duration - 6) // width
            or len({r["card_digest"] for r in group.values()}) != 1
            or len({r["transform_at"] for r in group.values()}) != 1
            or len({r.get("state_digest") for r in group.values()}) != 1
            or len({r.get("plan_digest") for r in group.values()}) != 1
        ):
            if group:
                errors["INCOMPLETE_OR_MIXED_DAY"] += 1
            group = {}
        usable[day] = group
    return usable, dict(errors)


def collect(samples, calendar, settings, at):
    days, target = schedule(calendar, at)
    usable, errors = _group(samples, days, settings, at, _check_sample)
    return days, target, usable, errors


def observed_history(observed, days, settings, at, names):
    """Retain only the frozen operands needed by the requested seasonal tables."""
    fields = sorted({"volume", "c2_body_ratio"} | {k for name in names for k in name.split("_x_")})

    def read(f, session, settings, now):
        opening, _, available = _check_feature(f, session, settings, now)
        frozen = instant(f.get("transform_at", session["open_at"]))
        check(
            instant(session["available_at"]) <= frozen <= opening
            and ("transform_at" not in f or frozen < opening),
            "TRANSFORM_CLOCK",
        )
        raw = {key: f["raw"].get(key) for key in fields}
        check(all(x is None or type(x) is bool or number(x) for x in raw.values()), "INVALID_FACTOR")
        return dict(
            slot=f["slot"],
            ready=available,
            transform_at=frozen,
            card_digest=f["card_digest"],
            digest=f["digest"],
            raw=raw,
        )

    return _group(observed, days, settings, at, read)


def match_observations(rows, history, failures):
    """Never attach a forecast label to a different observation of that slot."""
    for day, group in rows.items():
        if group and any(
            history[day].get(slot, {}).get("digest") != p["row"]["features"]["digest"]
            for slot, p in group.items()
        ):
            rows[day] = {}
            reason = "MISSING_OR_DIFFERENT_OBSERVATION"
            failures[reason] = failures.get(reason, 0) + 1


def _ready(points):
    """Intake is atomic by day. A late sibling defers the entire day."""
    return max((p["ready"] for p in points), default=None)


def standardize(days, rows, width, names, *, fit, history=None):
    """Each past slot gets the transform available before its own open."""
    # Old ledgers have no independent observations. For those only, the
    # later label clock is the first provable time of a complete day.
    if history is None:
        history = rows
    histories = defaultdict(list)
    panel = {}
    for day, session in days.items():
        opening, close = bounds(session)
        minutes = (close - opening) // MINUTE
        previous = histories[minutes]
        source = history[day]
        current = {slot: dict(p["raw"], volume_ratio=None) for slot, p in source.items()}
        today = {slot: dict(p, raw=current[slot], z={}) for slot, p in rows[day].items()}
        if current and len(previous) >= RULE["sessions"]:
            cutoff = next(iter(source.values()))["transform_at"]
            # Keep the exact calendar observed by that fit. An unclosed day
            # isn't in it, a closed day with missing observations is a hole.
            prefix = [
                records if ready is not None and ready <= cutoff else {}
                for closed, ready, records in previous
                if closed <= cutoff
            ][-TRAIN:]
            volume = prefix[-RULE["sessions"] :]
            for slot, raw in current.items():
                flat = [x.get(slot, {}).get("volume") for x in volume]
                raw["volume_ratio"] = volume_ratio(raw["volume"], flat)
            if fit and today:
                prof = table(prefix, minutes, width, names)
                for slot, p in today.items():
                    p["z"] = normalize(
                        prof, slot, p["raw"], [k for k in names if slot >= first_slot(k, width)]
                    )
        panel[day] = list(today.values())
        previous.append((close, _ready(source.values()), current))
    profiles = {
        str(length): table([records for _, _, records in hist[-TRAIN:]], length, width, names)
        for length, hist in histories.items()
    }
    return panel, profiles


def _weights(row):
    probs = row["probs"]
    return probs["trend"], probs["range_bound"], probs["event"]


def _weighted_fit(rows, names, weights, params):
    """Ridge WLS with a common zero prior and day-clustered sandwich errors."""
    total = fsum(weights)
    if not total:
        return dict.fromkeys(names, 0.0), dict.fromkeys(names, None)
    weight = [w / total for w in weights]
    columns = [[p["z"][k] for p in rows] for k in names]
    y = [p["y"] - p["drift"] - (p.get("candle") or 0.0) for p in rows]
    gram = []
    for j, (name, x) in enumerate(zip(names, columns)):
        penalty = params["ridge"] * (1 if name.startswith("c") else params["other_penalty"])
        gram.append(
            [
                fsum(w * a * b for a, b, w in zip(x, col, weight)) + (penalty if i == j else 0.0)
                for i, col in enumerate(columns)
            ]
        )
    beta = _solve(gram, [fsum(w * a * b for a, b, w in zip(x, y, weight)) for x in columns])
    scores = defaultdict(lambda: [0.0] * len(names))
    for row, target, w in zip(rows, y, weight):
        x = row["z"]
        error = target - fsum(b * x[k] for b, k in zip(beta, names))
        score = scores[row["day"]]
        for j, k in enumerate(names):
            score[j] += w * error * x[k]
    n = len(scores)
    effects = [_solve(gram, v) for v in scores.values()]
    se = (
        [sqrt(fsum(x * x for x in col) * n / (n - 1)) for col in zip(*effects)]
        if n > 1
        else [None] * len(names)
    )
    return dict(zip(names, beta)), dict(zip(names, se))


def verified_flow(point):
    """Independent comparator values must not come from a proxy or the main model."""
    return (
        point.get("comparison_mode") == "TRUE_OFI"
        and bool(point.get("comparison_ref"))
        and number(point.get("z", {}).get("ofi"))
    )


def complete_flow_batches(panel, dates, first, as_of, *, names=(), keys=None):
    """All or none, including the full ledger before the fixed comparison window."""
    batches = []
    for day in dates:
        points = panel[day]
        expected = [p for p in points if p["slot"] >= first]
        if not expected or not complete_day(points) or any(p["ready"] > as_of for p in points):
            continue
        eligible_day = [
            p
            for p in eligible(panel, [day], names, as_of=as_of)
            if p["slot"] >= first and (keys is None or (p["day"], p["slot"]) in keys)
        ]
        if len(eligible_day) == len(expected) and all(verified_flow(p) for p in eligible_day):
            batches.append(eligible_day)
    return batches


def ofi_fit(rows, params):
    valid = [
        (p["z"]["ofi"], p["y"])
        for p in rows
        if "ofi" in p.get("z", {})
        and p.get("comparison_mode", p["row"]["features"]["ofi_mode"]) == "TRUE_OFI"
    ]
    if not valid:
        return None
    return fsum(x * y for x, y in valid) / (fsum(x * x for x, _ in valid) + params["ridge"] * len(valid))


def _gate(rows, coefs, names, params):
    numerator, denominator = defaultdict(float), defaultdict(float)
    for p in rows:
        key = p["key"]
        if key not in GATE_RANGES:
            continue
        signal = fsum(w * coefs[r][k] * p["z"][k] for r, w in zip(REGIMES, _weights(p)) for k in names)
        x = (signal + (p.get("candle") or 0.0)) / p["win"].sigma_bps
        numerator[key] += x * (p["y"] - p["drift"]) / p["win"].sigma_bps
        denominator[key] += x * x
    table_ = dict.fromkeys(conditional_gate.UNIT, 1.0)
    for key, (lo, hi) in GATE_RANGES.items():
        if denominator[key]:
            a = params["gate_pseudocount"]
            table_[key] = min(hi, max(lo, (numerator[key] + a) / (denominator[key] + a)))
        else:
            table_[key] = 1.0
        if key != "event":
            table_["extreme_" + key] = max(0.5, 0.8 * table_[key]) if denominator[key] else 1.0
    return table_


def fit_model(rows, names, params, *, gated=False):
    """Caller fixes a common row set before any ablation."""
    if not names:
        return {}
    check(rows and len(set(names)) == len(names), "NO_TRAINING_ROWS")
    by_day = Counter(p["day"] for p in rows)
    coefs, errors = {}, {}
    for index, key in enumerate(REGIMES):
        weights = [_weights(p)[index] / by_day[p["day"]] for p in rows]
        coefs[key], errors[key] = _weighted_fit(rows, names, weights, params)
    return dict(
        regimes=coefs,
        standard_errors=errors,
        factors=list(names),
        sessions=len(by_day),
        observations=len(rows),
        first_day=rows[0]["day"],
        last_day=rows[-1]["day"],
        gate=_gate(rows, coefs, names, params) if gated else {},
    )


def eligible(panel, dates, names, *, as_of=None):
    """Keep the same rows for both sides. Day completeness was checked on intake."""
    return [
        p
        for day in dates
        if complete_day(panel[day])
        if as_of is None or all(p["ready"] <= as_of for p in panel[day])
        for p in panel[day]
        if planned(p, names)
        and p.get("row", {}).get("prediction", {}).get("model_used") != "WARMUP_DRIFT"
        and all(k in p.get("z", {}) for k in names)
    ]


def folds(panel, days):
    """Disjoint ten-day tests. The embargo uses the exchange calendar, not rows."""
    ordered = list(days)
    for i in range(TRAIN + EMBARGO, len(ordered) - TEST + 1, TEST):
        support = ordered[i - TRAIN - EMBARGO : i + TEST]
        first = instant(days[ordered[i]]["open_at"])
        fit_at = instant(days[ordered[i - 1]]["close_at"])
        training._check_fit(fit_at, first)
        end = instant(days[support[-1]]["close_at"])
        # Every support interval ends six minutes after its original slot end.
        groups = {}
        for d in support[: TRAIN + EMBARGO]:
            ready = _ready(panel[d])
            groups[d] = [((d, p["slot"]), p["end"], p["end"] + HORIZON, ready) for p in panel[d]]
        part = training._partition(groups, support, TRAIN + EMBARGO, fit_at, first, end, EMBARGO)
        yield dict(
            train_dates=support[:TRAIN],
            test_dates=support[-TEST:],
            fit_at=fit_at,
            purged=len(part["purged"]),
            deferred=len(part["immature"]),
            embargoed=len(part["embargoed"]),
            train_keys=set(part["train"]),
        )
