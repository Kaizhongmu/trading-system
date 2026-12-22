"""Independent interval worker. Only the checked report may reach the daily process."""
from __future__ import annotations

from collections import deque
from datetime import date
from fractions import Fraction

from .calibration import _contains, _interval, _real, next_error_rate, rank
from .core import canonical, check, digest, instant
from .observations import checked_bar, log_bps
from .run_policy import decision_ref, overlay
from .trading_clock import calendar_rows, check_batch_clock, version_plan

TARGETS = ("overnight", "close_to_close")


def centers(update):
    on, intra = update["mu_on_bps"], update["mu_id_bps"]
    check(_real(on) and _real(intra) and _real(on + intra), "MU_UNITS")
    return dict(overnight=on, close_to_close=on + intra)


class _State:
    """One target and one independently reviewed rule. A seed has no interval hit."""

    def __init__(self):
        p = overlay()
        self.window = p["S22"]["window_sessions"]
        self.gamma = p["T14"]["aci_gamma"]
        self.widen = p["T09"]["iv_off_width"]
        self.errors = deque(maxlen=self.window)
        self.rates = {t: Fraction(100-t, 100) for t in (80, 90)}
        self.hits = deque(maxlen=self.window)
        self.clips = dict.fromkeys(self.rates, 0)
        self.seeds = 0

    def apply(self, prediction, outcome, intervals, mode):
        check(_real(prediction) and _real(outcome) and _real(outcome-prediction)
              and mode in ("ON", "OFF"), "BAND_POINT")
        self.errors.append(abs(outcome - prediction))
        if intervals is None:
            self.seeds += 1
            return
        hits = {}
        for t, rate in self.rates.items():
            row = intervals[f"coverage_{t}"]
            hit = _contains((row["lower_bps"], row["upper_bps"]), outcome)
            hits[t] = hit
            self.rates[t], clipped = next_error_rate(rate, target=t, missed=not hit,
                                                      gamma=self.gamma, window=self.window)
            self.clips[t] += int(clipped)
        self.hits.append((mode, hits))

    def report(self, prediction, reference, mode):
        check(mode in ("ON", "OFF") and _real(reference) and reference > 0
              and _real(prediction), "BAND_INPUT")

        def coverage(selected):
            rows = [h for m, h in self.hits if not selected or selected == m]
            return dict(count=len(rows), empirical={
                t: sum(h[t] for h in rows)/len(rows) if rows else None for t in self.rates})

        result = dict(observed=len(self.errors), main_target=90, clipped=dict(self.clips),
                      seed_count=self.seeds, by_iv={m: coverage(m) for m in ("ON", "OFF")},
                      **coverage(None))
        if len(self.errors) < self.window:
            return dict(result, intervals=None, reason="INSUFFICIENT_HISTORY")
        ordered = sorted(self.errors)
        widths = {t: ordered[rank(self.window, r) - 1] for t, r in self.rates.items()}
        widths[90] = max(widths.values())
        scale = self.widen if mode == "OFF" else 1
        intervals = {f"coverage_{t}": _interval(reference, prediction, r * scale)
                     for t, r in widths.items()}
        return dict(result, intervals=intervals, reason=None)


def _bands(reports):
    return None if any(r["intervals"] is None for r in reports.values()) else [
        dict(target=k, **reports[k]["intervals"]) for k in TARGETS]


def _origin(issue, *, day, previous, calendar, instrument_id, basis, approved_refs):
    cutoff, issued = instant(issue["cutoff_at"]), instant(issue["issued_at"])
    point = version_plan(date.fromisoformat(day["session_date"]),
                         [r for r in calendar if previous["session_date"] <= r["session_date"]
                          <= day["session_date"]], as_of=issue["cutoff_at"])[-1]
    check(point.target_session == issue["target_session"] and
          instant(point.cutoff_at) == cutoff <= instant(issue["frozen_at"]) <= issued <
          instant(day["open_at"]) and point == check_batch_clock(
              issue["cutoff_at"], previous["session_date"], day["session_date"],
              issue["frozen_at"]),
          "BAND_ORIGIN")
    check(issue["instrument_id"] == instrument_id and issue["rv_basis"] == basis
          and issue["iv_mode"] in ("ON", "OFF") and issue["version"] == decision_ref("S22")
          and issue["is_backfill"] is False and issue["is_shadow"] is True
          and issue["issue_ref"].strip() and issue["issue_ref"] in approved_refs,
          "BAND_SCOPE")


def _bar_pair(entry, *, day, previous, issue, as_of, refs):
    left, right = entry["previous"], entry["outcome"]
    checked_bar(left, previous, issue["cutoff_at"])
    checked_bar(right, day, as_of)
    check(left["close"] == issue["previous_close"]
          and left["instrument_id"] == right["instrument_id"] == issue["instrument_id"]
          and all(left[k] == right[k] for k in ("adjustment_version", "venue_scope", "currency"))
          and all(b["source_ref"].strip() and b["source_ref"] in refs for b in (left, right)),
          "BAND_PRICE_BASIS")
    ready = instant(entry["matured_at"])
    check(instant(right["available_at"]) <= ready <= instant(as_of), "BAND_MATURITY")
    return ready, dict(overnight=log_bps(left["close"], right["open"]),
                       close_to_close=log_bps(left["close"], right["close"]))


def interval_report(update, *, reference, history, sessions, history_digest, verified_refs):
    """Replay the entire authorized ledger including explicit gaps in exchange order.

    Before first calibration only independently frozen, pre-open point errors
    enter the rank window. They cannot count as coverage, ACI updates or M6 days.
    With delayed outcomes apply the oldest unresolved day first, strictly as of
    each forecast cutoff. A newly arrived outcome never changes a past interval.
    """
    check(history_digest == digest(canonical([history, sessions])), "BAND_HISTORY_BINDING")
    as_of = update["cutoff_at"]
    target = update["target_session"]
    check(sessions and sessions[-1]["session_date"] == target and sessions[-1]["open_at"]
          and sessions == calendar_rows(date.fromisoformat(sessions[0]["session_date"]),
                                        date.fromisoformat(target), exchange=sessions[0]["exchange"],
                                        available_at=sessions[0]["available_at"]),
          "BAND_CALENDAR")
    days = [s for s in sessions if s["open_at"]]
    check(len(days) >= 2 and instant(sessions[0]["available_at"]) <= instant(as_of)
          and instant(version_plan(date.fromisoformat(target), sessions, as_of=as_of)[-1].cutoff_at)
          == instant(as_of)
          and history["instrument_id"] == update["instrument_id"]
          and history["rv_basis"] == update["rv_basis"] in ("RV_5MIN", "RANGE_PROXY")
          and history["version"] == decision_ref("S22"), "BAND_SERIES")
    entries = history["entries"]
    check([e["session"] for e in entries] == [d["session_date"] for d in days[1:-1]],
          "BAND_LEDGER")
    states = {k: _State() for k in TARGETS}
    pending, seen, gaps = deque(), set(), 0

    def advance(now):
        while pending and pending[0][0] <= now:
            _, means, actual, bands, mode = pending.popleft()
            for key, state in states.items():
                state.apply(means[key], actual[key], bands[key]["intervals"], mode)

    def calculate(row, price):
        mu = centers(row)
        return {k: states[k].report(mu[k], price, row["iv_mode"]) for k in TARGETS}

    for prev, day, entry in zip(days, days[1:], entries):
        if "gap_ref" in entry:
            check(set(entry) == {"session", "gap_ref"} and entry["gap_ref"].strip()
                  and entry["gap_ref"] in verified_refs, "BAND_GAP")
            gaps += 1
            continue
        check(set(entry) == {"session", "issue", "previous", "outcome", "matured_at"},
              "BAND_ENTRY")
        issue = entry["issue"]
        _origin(issue, day=day, previous=prev, calendar=sessions,
                instrument_id=update["instrument_id"], basis=history["rv_basis"],
                approved_refs=verified_refs)
        check(issue["issue_ref"] not in seen, "BAND_DUPLICATE")
        seen.add(issue["issue_ref"])
        ready, actual = _bar_pair(entry, day=day, previous=prev, issue=issue,
                                  as_of=as_of, refs=verified_refs)
        advance(instant(issue["cutoff_at"]))
        old = calculate(issue, issue["previous_close"])
        check(canonical(issue["intervals"]) == canonical(_bands(old)), "BAND_ISSUED")
        pending.append((ready, centers(issue), actual, old, issue["iv_mode"]))
    advance(instant(as_of))
    check(not pending, "BAND_UNAVAILABLE")
    reports = calculate(update, reference)
    return dict(version=decision_ref("S22"), instrument_id=update["instrument_id"],
                target_session=target, cutoff_at=as_of, rv_basis=update["rv_basis"],
                iv_mode=update["iv_mode"], centers=centers(update), reference=reference,
                history_digest=history_digest, gap_count=gaps, reports=reports,
                intervals=_bands(reports), published=False)
