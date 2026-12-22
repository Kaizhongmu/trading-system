"""Offline candidate handoff. An audit result cannot be used as a prior card."""
from __future__ import annotations

from datetime import timedelta
from fractions import Fraction
from math import exp, fsum, isfinite, ulp

from .core import canonical, check, decode, digest, instant, validate
from .observations import checked_bar
from .prior import daily_update


def _number(value):
    return type(value) in (float, int) and isfinite(value)


def _scores(vectors):
    branches = {"priority": 2, "news": 2, "trend": 0, "range": 1, "uniform": None}
    check(type(vectors) is dict and set(vectors) == set(branches), "T30_REQUIRED")
    for branch, index in branches.items():
        row = vectors[branch]
        check(type(row) in (list, tuple) and len(row) == 3
              and all(_number(v) and 0 <= v <= 1 for v in row)
              and fsum(row) == 1, "REGIME_VECTOR")
        if index is None:
            check(len(set(row)) == 1, "NOT_UNIFORM")
        elif branch == "priority":
            check(row[index] >= 0.8, "PRIORITY_FLOOR")
        else:
            check(0.6 <= row[index] <= 0.8, "REGIME_DOMINANCE")


def regime(*, flags, intensity, pre_bps, sigma_on_bps, q_sigma, t10, t11, t12, vectors):
    """D128 and T30. The caller supplies vetted flags, cutoffs and all branch scores.

    Each vector is ordered (trend, range_bound, event). A major macro flag is
    explicit. An ordinary macro flag alone cannot imply a priority event.
    """
    check(all(map(_number, (t10, t11, t12))) and 0.5 <= t10 <= 1
          and 0.7 <= t11 <= 0.99 and 0.5 <= t12 <= 3, "REGIME_THRESHOLDS")
    _scores(vectors)
    check(type(flags) in (list, tuple) and all(type(f) is str and f.strip() for f in flags)
          and len(set(flags)) == len(flags), "EVENT_FLAGS")
    if {"earnings", "major_macro"}.intersection(flags):
        branch = "priority"
    else:
        if flags:
            check(_number(intensity) and 0 <= intensity <= 1, "NEWS_INTENSITY")
        if flags and intensity >= t10:
            branch = "news"
        else:
            check(all(map(_number, (pre_bps, sigma_on_bps, q_sigma)))
                  and 0 <= q_sigma <= 1 and sigma_on_bps > 0, "REGIME_INPUT")
            ratio = Fraction(str(abs(pre_bps))) / Fraction(str(sigma_on_bps))
            if q_sigma >= t11:
                branch = "uniform"
            elif ratio >= Fraction(str(t12)):
                branch = "trend"
            else:
                branch = "range"
    return dict(zip(("trend", "range_bound", "event"), vectors[branch]))


def _buckets(rows, start, end):
    cursor, close = instant(start), instant(end)
    for row in rows:
        right = min(cursor + timedelta(minutes=30), close)
        check(cursor < close and instant(row["bucket_start"]) == cursor
              and instant(row["bucket_end"]) == right, "BUCKET_ALIGNMENT")
        cursor = right
    # Normalization divides each bucket separately. Allow only machine roundoff.
    check(cursor == close and abs(fsum(row["share"] for row in rows) - 1) <= ulp(1.0),
          "BUCKET_TOTAL")


def _calibration(intervals, reports, reference):
    targets = [row["target"] for row in intervals]
    check(len(set(targets)) == len(targets) and set(targets) == set(reports),
          "ACI_TARGETS")
    for row in intervals:
        report = reports[row["target"]]
        check(report["reason"] is None and report["intervals"] and report["main_target"] == 90
              and type(report["observed"]) is int and 40 <= report["observed"] <= 504,
              "ACI_NOT_READY")
        narrow, wide = row["coverage_80"], row["coverage_90"]
        check(wide["lower_bps"] <= narrow["lower_bps"] <= narrow["upper_bps"]
              <= wide["upper_bps"], "ACI_ORDER")
        for level in (80, 90):
            key = f"coverage_{level}"
            hit, clipped = report["empirical"][level], report["clipped"][level]
            check(_number(hit) and 0 <= hit <= 1 and type(clipped) is int and clipped >= 0
                  and report["intervals"][key] == row[key], "ACI_REPORT")
            for side in ("lower", "upper"):
                check(row[key][side + "_price"] == reference * exp(row[key][side + "_bps"] / 10000),
                      "ACI_REFERENCE")


def _references(card, inputs_ref, close_ref, verified_refs):
    required = {card[key] for key in ("baseline_id", "agent3_review_ref",
                "structure_snapshot_ref", "events_snapshot_ref", "method_report_ref",
                "premarket_snapshot_ref")}
    required.update(card["response_refs"])
    required.update((inputs_ref, close_ref, card["calibration"]["version"]))
    check(isinstance(verified_refs, (set, frozenset)) and required <= verified_refs,
          "MISSING_PRIOR_REFERENCE")


def inspect_prior(card, *, daily_args, close_bar, rule, reports, verified_refs,
                  verified_digest, as_of):
    """Recompute daily diagnostics and reconcile a reviewed local candidate.

    The caller independently authenticates the reviewed manifest. Its digest
    binds the complete card (including every resolved reference, event flag,
    cold-start status and version), update, close bar, rule and per-target
    calibrate() reports. verified_refs is the separately resolved set of IDs
    valid for this manifest. Signer identity and approval scope are external.
    """
    validate("predictions.prior", card)
    check(verified_digest, "MISSING_PRIOR_REVIEW")
    update = daily_update(**daily_args)
    _references(card, update["inputs_ref"], close_bar["source_ref"], verified_refs)
    check(all(card[name] == value and value is not None for name, value in update.items()
              if name in card), "DAILY_MISMATCH")
    source = decode(daily_args["inputs"].raw)
    days = {r["session_date"]: r for r in source["sessions"]}
    target = days[card["target_session"]]
    previous = days[target["previous_session"]]
    check(instant(card["flag_available_at"]) <= instant(card["cutoff_at"])
          <= instant(daily_args["run_at"]) <= instant(as_of) < instant(target["open_at"]),
          "PRIOR_CLOCK")
    checked_bar(close_bar, previous, card["cutoff_at"])
    check(close_bar["source_ref"].strip() and close_bar["instrument_id"] == card["instrument_id"]
          and close_bar["close"] == card["previous_close"], "PREVIOUS_CLOSE")
    _buckets(card["variance_shares"], target["open_at"], target["close_at"])
    expected = regime(flags=card["event_flags"], q_sigma=card["q_sigma"],
                      pre_bps=source["premarket"]["instrument_bps"],
                      sigma_on_bps=source["baseline"]["sigma_on_bps"]["estimate"], **rule)
    check(card["regime"] == expected, "REGIME_MISMATCH")
    _calibration(card["calibration"]["intervals"], reports, card["previous_close"])
    check(verified_digest == digest(canonical([card, update, close_bar, rule, reports])),
          "UNVERIFIED_PRIOR")
    return dict(blockers=update["blockers"], prior_card=None, delivered=False)
