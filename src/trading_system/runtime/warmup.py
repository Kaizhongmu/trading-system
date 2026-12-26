"""Calendar-only replay planning. No labels, live model, or shadow state."""
from __future__ import annotations

from collections import Counter
from datetime import date

from ..core import check
from ..observations import _VOLUME_DAYS
from ..slots import MINUTE
from ..trading_clock import calendar_rows
from .clock import et
from .research_policy import ResearchPolicy
from .signal_factors import RULE, bounds
from .signal_training import EMBARGO, OOS, TEST, TRAIN, folds, schedule

# The EWMA uses the tail of the same winsorization history. Volume ratios
# already need a preceding window of raw volume before they can be clipped.
_RAW = dict(
    binary=RULE["sessions"],
    continuous=max(RULE["sessions"], RULE["winsor_sessions"]),
)
_RAW["volume_ratio"] = _VOLUME_DAYS + _RAW["continuous"]
_SUPPORT = TRAIN + EMBARGO
_MIN_FOLDS = (OOS + TEST - 1) // TEST


def _iso(value):
    check(type(value) is str and date.fromisoformat(value).isoformat() == value, "WARMUP_DATE")
    return value


def _prefix(dates, first):
    """Stop at deployment. Do not compress a missing day or re-anchor a fold."""
    prefix = []
    for row in dates:
        if row["session_date"] == first:
            break
        check(row["session_date"] < first, "WARMUP_CALENDAR")
        prefix.append(row)
    else:
        raise ValueError("DEPLOYMENT_OUTSIDE_CALENDAR")
    if not prefix:
        return {}, first
    start = prefix[0]
    left = start["session_date"]
    check(
        prefix
        == calendar_rows(
            date.fromisoformat(left),
            date.fromisoformat(first),
            available_at=start["available_at"],
            exchange=start["exchange"],
        )[:-1],
        "WARMUP_CALENDAR",
    )
    days, _ = schedule(prefix, et(first, "00:00").isoformat())
    return days, left


def _window(lengths, partitions, policy):
    """Retain the raw prefix of the earliest train day of the latest OOS block.

    The training calendar mixes durations. A regular session can never supply
    an early-close seasonal slot. Reserve more whole folds if the test span
    includes short days, and retain available older short-day history too.
    """
    total = len(lengths)
    tail = max(0, total - _SUPPORT) % TEST
    regular_tests = blocks = 0
    for part in reversed(partitions):
        blocks += 1
        regular_tests += sum(lengths[d] == 390 for d in part["test_dates"])
        if regular_tests >= OOS:
            break
    blocks += (max(0, OOS - regular_tests) + TEST - 1) // TEST
    support = _SUPPORT + blocks * TEST + tail
    prefix = list(lengths.values())[: max(0, total - support)]
    count = max(_RAW.values())
    # A missing left edge contributes only the number of still-required
    # ordinary sessions. No dates or observations are manufactured for it.
    raw_span = count
    for minutes in {390, *prefix}:
        positions = [i for i, n in enumerate(reversed(prefix), 1) if n == minutes][:count]
        if minutes == 390 and len(positions) < count:
            raw_span = max(raw_span, len(prefix) + count - len(positions))
        elif positions:
            raw_span = max(raw_span, positions[-1])
    nominal = _SUPPORT + _MIN_FOLDS * TEST
    aligned = ((count + TEST - 1) // TEST) * TEST + nominal
    # A historical market match uses a preceding beta/volume window and its
    # following return. Missing prices or a different day type can cost more.
    market = policy.match_days + max(policy.beta_days, _VOLUME_DAYS) + 1
    return dict(
        ewma=RULE["sessions"],
        half_life=RULE["half_life_sessions"],
        winsor=RULE["winsor_sessions"],
        volume_history=_VOLUME_DAYS,
        same_duration_prefix=dict(_RAW),
        train=TRAIN,
        embargo=EMBARGO,
        test=TEST,
        oos=OOS,
        minimum_folds=_MIN_FOLDS,
        validation_span=nominal,
        full_window_lower_bound=nominal + count,
        first_aligned_full_window=aligned,
        reserved_folds=blocks,
        incomplete_tail=tail,
        retained_raw_span=raw_span,
        calendar_support=support + raw_span,
        market_match=policy.match_days,
        market_history=market,
    )


def _capacity(lengths, minute, partitions):
    """Upper bounds conditional on every possible minute and label succeeding."""
    seen = Counter()
    transformed = {name: set() for name in _RAW}
    for day, duration in lengths.items():
        if minute is None or day < minute:
            continue
        for name, required in _RAW.items():
            if seen[duration] >= required:
                transformed[name].add(day)
        seen[duration] += 1
    trials = {}
    for name, possible in transformed.items():
        windows = sessions = 0
        for part in partitions:
            # signal_checks.run_trial requires at least OOS distinct usable
            # train dates inside the TRAIN-wide window. Do not require all
            # 252 to be transformed, and never count a partial test fold.
            if len(possible.intersection(part["train_dates"])) < OOS:
                continue
            windows += 1
            sessions += len(possible.intersection(part["test_dates"]))
        # signal_review.advance checks the complete-day gate separately.
        if sum(seen.values()) < _SUPPORT + OOS:
            windows = sessions = 0
        trials[name] = dict(
            transformed_upper_bound=len(possible),
            folds_upper_bound=windows,
            oos_upper_bound=sessions,
            oos_shortfall_at_least=max(0, OOS - sessions),
        )
    return seen, trials


def plan(settings, dates, *, first, received_from, minute_from):
    """Compute a retention horizon and conservative capacity diagnostics only.

    Inputs are ET dates of the earliest visible receipts, not candle dates.
    A receipt can establish a left boundary but cannot prove a complete day.
    No diagnostic here is an admission gate for another model or feature.
    """
    days, left = _prefix(dates, _iso(first))
    policy = ResearchPolicy(**settings.get("research", {}))
    lengths = {}
    for day, row in days.items():
        opening, closing = bounds(row)
        lengths[day] = (closing - opening) // MINUTE
    # Use the real split generator, with empty rows so no historical price,
    # future label, or real-time state is needed to plan a window.
    partitions = list(folds({day: () for day in days}, days))
    breakdown = _window(lengths, partitions, policy)
    required = max(
        breakdown["first_aligned_full_window"], breakdown["calendar_support"], breakdown["market_history"]
    )
    floor = left if len(days) <= required else list(days)[-required]
    receipts = [d for d in (received_from, minute_from) if d is not None and _iso(d) < first]
    start = max(floor, min(receipts)) if receipts and floor < first else None
    minute = (
        max(floor, minute_from) if start and minute_from is not None and minute_from < first else None
    )
    visible = Counter(n for d, n in lengths.items() if start and d >= start)
    minutes, trials = _capacity(lengths, minute, partitions)
    total = Counter(lengths.values())
    upper = dict(
        calendar_sessions=len(days),
        retained_sessions=min(len(days), required),
        received_sessions=sum(visible.values()),
        minute_sessions=sum(minutes.values()),
    )
    shortfall = dict(
        calendar=max(0, required - len(days)),
        market=max(0, breakdown["market_history"] - upper["received_sessions"]),
        validation_days=max(0, _SUPPORT + OOS - upper["minute_sessions"]),
        full_minute_window=max(
            0,
            max(breakdown["first_aligned_full_window"], breakdown["calendar_support"])
            - upper["minute_sessions"],
        ),
    )
    gaps = []
    if len(days) < required:
        gaps.append("CALENDAR_PREFIX_SHORT")
    if receipts and min(receipts) < left:
        gaps.append("RECEIPTS_BEFORE_CALENDAR")
    if not start:
        gaps.append("NO_RECEIVED_PREFIX")
    if shortfall["market"]:
        gaps.append("MARKET_PREFIX_SHORT")
    if not minute:
        gaps.append("NO_MINUTE_PREFIX")
    if shortfall["validation_days"]:
        gaps.append("S31_S34_PREFIX_SHORT")
    if shortfall["full_minute_window"]:
        gaps.append("MINUTE_WINDOW_SHORT")
    by_duration = {}
    for duration in sorted({390, 210, *total}):
        lack = {name: max(0, need - minutes[duration]) for name, need in _RAW.items()}
        by_duration[str(duration)] = dict(
            calendar_sessions=total[duration],
            received_upper_bound=visible[duration],
            minute_upper_bound=minutes[duration],
            raw_shortfall_at_least=lack,
        )
        gaps.extend(f"{name.upper()}_{duration}_PREFIX_SHORT" for name, n in lack.items() if n)
    gaps.extend(f"S34_{name.upper()}_SHORT" for name, t in trials.items() if t["oos_shortfall_at_least"])
    return dict(
        floor=floor,
        first=start,
        minute_from=minute,
        through_exclusive=first,
        required_sessions=required,
        eligible_sessions=upper["received_sessions"],
        breakdown=breakdown,
        prefix_upper_bounds=upper,
        by_duration=by_duration,
        folds=dict(
            anchor=next(iter(days), None),
            complete=len(partitions),
            first_test=partitions[0]["test_dates"][0] if partitions else None,
            last_test=partitions[-1]["test_dates"][-1] if partitions else None,
            capacity=trials,
        ),
        shortfall_at_least=shortfall,
        gaps=gaps,
        trading_credit=0,
    )
