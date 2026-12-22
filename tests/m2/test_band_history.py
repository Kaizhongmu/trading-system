"""Dimensionless arithmetic vectors to exercise independent review. No real outcomes."""
from datetime import date
from math import exp
from pathlib import Path
import ast
import unittest

from trading_system.band_history import _State, interval_report
from trading_system.calibration import _interval
from trading_system.core import canonical, decode, digest
from trading_system.run_policy import decision_ref, overlay
from trading_system.shadow_prior import _bands, _rules, event_effects
from trading_system.trading_clock import calendar_rows, version_plan


def _bar(day):
    return dict(instrument_id="i", kind="equity", session_date=day["session_date"],
                session="regular", bar_start=day["open_at"], bar_end=day["close_at"],
                available_at=day["close_at"], received_at=day["close_at"], source_ref="test",
                open=1, low=1, close=1, high=1, volume=1, spread_bps=None, vwap=None,
                missing_fields=["vwap", "spread_bps"], price_basis="adjusted",
                adjustment_version="v", venue_scope="one", currency="unit", halt_status="trading",
                corporate_action_as_of=day["close_at"])


def _fixture(n):
    sessions = calendar_rows(date(2026, 1, 2), date(2026, 8, 1),
                             available_at="2025-12-31T00:00:00Z")
    days = [s for s in sessions if s["open_at"]]
    target = days[n+1]["session_date"]
    sessions = [s for s in sessions if s["session_date"] <= target]
    history = dict(instrument_id="i", version=decision_ref("S22"), rv_basis="RV_5MIN", entries=[])
    refs = {"test"}
    for i in range(1, n+2):
        prev, day = days[i-1], days[i]
        subset = [s for s in sessions if prev["session_date"] <= s["session_date"]
                  <= day["session_date"]]
        point = version_plan(date.fromisoformat(day["session_date"]), subset,
                             as_of=day["open_at"])[-1]
        update = dict(instrument_id="i", target_session=day["session_date"],
                      rv_basis="RV_5MIN", iv_mode="ON", mu_on_bps=1, mu_id_bps=2,
                      cutoff_at=point.cutoff_at)
        if i > n:
            break
        intervals = None
        if i > 120:
            intervals = [dict(target=k, coverage_80=_interval(1, c, c),
                              coverage_90=_interval(1, c, c))
                         for k, c in (("overnight", 1.), ("close_to_close", 3.))]
        ref = str(i)
        refs.add(ref)
        issue = dict(update, version=history["version"], issued_at=point.cutoff_at,
                     frozen_at=point.cutoff_at, previous_close=1, issue_ref=ref, is_shadow=True,
                     is_backfill=False, intervals=intervals)
        history["entries"].append(dict(issue=issue, session=day["session_date"],
                                       previous=_bar(prev), outcome=_bar(day),
                                       matured_at=day["close_at"]))
    return dict(update=update, reference=1, history=history, sessions=sessions, verified_refs=refs)


def _report(a):
    return interval_report(**a, history_digest=digest(canonical([a["history"], a["sessions"]])))


class BandTests(unittest.TestCase):
    def test_seed_ranks_are_separate_from_coverage_and_aci(self):
        state = _State()
        for i in range(1, 120):
            state.apply(0, i, None, "OFF")
        self.assertIsNone(state.report(0, 1, "OFF")["intervals"])
        state.apply(0, 120, None, "OFF")
        joined = state.report(0, 1, "OFF")
        for t, v in [(80, 97), (90, 109)]:
            interval = joined["intervals"][f"coverage_{t}"]
            self.assertEqual(interval["upper_bps"], 1.1*v)
            self.assertIsNone(joined["empirical"][t])
            self.assertEqual(joined["clipped"][t], 0)
        state.apply(0, 200, joined["intervals"], "OFF")
        hit = state.report(0, 1, "ON")
        self.assertEqual(hit["count"], 1)
        self.assertEqual(hit["by_iv"]["OFF"]["empirical"][90], 0)
        self.assertIsNone(hit["by_iv"]["ON"]["empirical"][90])
        self.assertAlmostEqual(float(state.rates[90]), .0955)

    def test_real_exchange_clock_and_frozen_point_math(self):
        a = _fixture(121)
        a["update"]["iv_mode"] = "OFF"
        result = _report(a)
        # Reopen bytes. Level keys in JSON are strings.
        stored = decode(canonical(result))
        joined = _bands(a["update"], 1, stored, digest(canonical(stored)))
        self.assertEqual(result["reports"]["overnight"]["count"], 1)
        self.assertEqual(result["reports"]["close_to_close"]["empirical"][80], 1)
        self.assertEqual(joined["intervals"][0]["coverage_90"]["upper_bps"], 2.1)
        close = joined["intervals"][1]["coverage_90"]
        self.assertAlmostEqual(close["upper_price"], exp(6.3/10000))
        a["history"]["entries"][-1]["issue"]["intervals"][1]["coverage_90"]["lower_bps"] -= 1
        with self.assertRaisesRegex(ValueError, "BAND_ISSUED"):
            _report(a)

    def test_cold_and_explicit_gap(self):
        a = _fixture(2)
        a["history"]["entries"][0] = dict(session=a["history"]["entries"][0]["session"],
                                          gap_ref="reason")
        with self.assertRaisesRegex(ValueError, "BAND_GAP"):
            _report(a)
        a["verified_refs"].add("reason")
        r = _report(a)
        self.assertEqual((r["gap_count"], r["reports"]["overnight"]["observed"]), (1, 1))
        self.assertIsNone(_bands(a["update"], 1, r, digest(canonical(r))))
        a["history"]["entries"].pop(0)
        with self.assertRaisesRegex(ValueError, "BAND_LEDGER"):
            _report(a)

    def test_invalid_sources_and_lookahead(self):
        for branch, changes in (("issue", dict(is_backfill=True)), ("issue", dict(is_shadow=False)),
                                ("outcome", dict(adjustment_version="other")),
                                ("previous", dict(close=.5)), ("outcome", dict(source_ref="other")),
                                ("issue", dict(issued_at="2026-01-05T14:30:00Z")),
                                ("issue", dict(cutoff_at="2026-01-05T09:00:00-05:00")),
                                ("issue", dict(intervals=[]))):
            a = _fixture(1)
            a["history"]["entries"][0][branch].update(changes)
            with self.assertRaises(ValueError):
                _report(a)

    def test_optional_revision_does_not_erase_v1_error(self):
        args = _fixture(1)
        issue = args["history"]["entries"][0]["issue"]
        cutoff = "2026-01-04T23:59:00-05:00"
        issue.update(cutoff_at=cutoff, issued_at=cutoff, frozen_at=cutoff)
        self.assertEqual(_report(args)["reports"]["overnight"]["seed_count"], 1)
        empty = _fixture(0)
        empty["update"]["cutoff_at"] = cutoff
        self.assertIsNone(_report(empty)["intervals"])

    def test_maturity_before_next_cutoff_only(self):
        a = _fixture(2)
        a["history"]["entries"][0]["matured_at"] = a["history"]["entries"][1]["outcome"]["bar_end"]
        r = _report(a)
        self.assertEqual(r["reports"]["overnight"]["seed_count"], 2)
        with self.assertRaisesRegex(ValueError, "BAND_HISTORY_BINDING"):
            interval_report(**a, history_digest="arbitrary")

    def test_directions_and_targets_cannot_be_swapped(self):
        a = _fixture(0)
        r = _report(a)
        with self.assertRaisesRegex(ValueError, "DAILY_BANDS"):
            _bands(a["update"], 1, r, "review")
        r["reports"]["intraday"] = r["reports"].pop("overnight")
        with self.assertRaisesRegex(ValueError, "BAND_TARGETS"):
            _bands(a["update"], 1, r, digest(canonical(r)))

    def test_event_caps_and_priority(self):
        flags = ["macro", "major_macro", "earnings", "expiry"]
        self.assertEqual(event_effects(flags), [1.8, 1.3, 1.15])
        with self.assertRaisesRegex(ValueError, "DAILY_FLAGS"):
            event_effects(["macro", "macro"])
        x = _fixture(0)["update"]
        evidence = dict(event_flags=flags, flag_available_at=x["cutoff_at"], intensity=.3,
                        intensity_source_ref="audit")
        source = dict(phi=.15, premarket=dict(instrument_bps=1),
                      credibility=overlay()["credibility"], baseline=dict(sigma_on_bps=dict(estimate=1)),
                      volatility=dict(cap=2.5, event_multipliers=event_effects(flags)))
        self.assertEqual(_rules(source, dict(x, q_sigma=1), evidence)["event"], .8)
        with self.assertRaisesRegex(ValueError, "DAILY_PARAMETERS"):
            _rules(dict(source, phi=.4), x, evidence)

    def test_daily_imports_cannot_open_labels_or_settlements(self):
        root = Path(__file__).resolve().parents[2] / "src/trading_system"
        pending, seen = ["shadow_prior"], set()
        while pending:
            name = pending.pop()
            if name in seen:
                continue
            seen.add(name)
            for node in ast.walk(ast.parse((root / (name + ".py")).read_bytes())):
                if isinstance(node, ast.ImportFrom) and node.level and node.module:
                    pending.append(node.module)
        self.assertFalse(seen & {"labels", "response", "event_curve", "reviewed_fit",
                                 "band_history", "monitoring", "training"})
