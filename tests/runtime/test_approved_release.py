"""Clock perturbations injected at the two delivery boundaries, never on real receipts."""
from dataclasses import replace
from datetime import timedelta
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import instant, ET
from trading_system.runtime import (
    approved_source as src,
    approved_view,
    approved_shadow,
    approved_settlement,
)
from trading_system.runtime.book import Book

if __package__:
    from .approved_slot_fixture import DAY, et, Sample, original, witnessed
    from .test_approved_cost import costs
    from .test_research_runtime import article, company, checked
else:
    from approved_slot_fixture import DAY, et, Sample, original, witnessed
    from test_approved_cost import costs
    from test_research_runtime import article, company, checked


class Release(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.book = Book(Path(tmp.name).resolve() / "fixture", "fixture")
        self.addCleanup(self.book.close)
        self.s = Sample(self.book)
        self.day = self.s.activate()
        self.now = self.s.jobs["slot", "0"].when

    def shift(self, obj, method, milliseconds):
        self.s.e.clock = lambda: self.now
        before = self.now
        fn = getattr(obj, method)

        def delayed(*args, **kwargs):
            v = fn(*args, **kwargs)
            if self.now == before:
                self.now += timedelta(milliseconds=milliseconds)
            return v

        return patch.object(obj, method, side_effect=delayed)

    def test_withdrawn_feature_proof_during_dispatch(self):
        self.s.deliver(0)
        old = approved_shadow._message
        path = self.s.verifier / "0.json"

        def transit(*args, **kwargs):
            data = old(*args, **kwargs)
            if path.exists():
                path.rename(self.s.verifier / "retired.snapshot")
                self.now += timedelta(milliseconds=2)
            return data

        self.s.e.clock = lambda: self.now
        with patch.object(approved_shadow, "_message", side_effect=transit):
            r = self.s.slot(0)
        self.assertEqual(r["forecast"]["reason_codes"], ["NO_SLOT_REVIEW"])
        self.assertFalse(approved_settlement.checked(self.day, r))

    def test_final_review_read_counts_against_the_delivery_deadline(self):
        self.s.deliver(0)
        with self.shift(src, "confirm_slot", 2001):
            rec = self.s.slot(0)
        self.assertEqual(rec["forecast"]["reason_codes"], ["LATE_COMPUTE"])
        self.assertFalse(approved_settlement.checked(self.day, rec))

    def test_rollback_during_last_quote_lookup(self):
        self.s.deliver(0)
        with self.shift(src, "market_from_feed", -2):
            rec = self.s.slot(0)
        self.assertEqual(rec["forecast"]["reason_codes"], ["SHADOW_CLOCK"])
        self.assertEqual(rec, self.book.read("approved_forecast", DAY + "/0"))
        self.assertFalse(approved_settlement.checked(self.day, rec))

    def test_qualification_expires_before_delivery_not_feature_cutoff(self):
        self.s.deliver(0)

        def stamp(m):
            return et(DAY, "09:" + str(m)).isoformat()

        doc = article(
            symbols=["AA"],
            domains=["g"],
            published_at=stamp(11),
            first_seen_at=stamp(12),
            body_seen_at=stamp(13),
            first_knowable_at=stamp(14),
            available_at=stamp(15),
        )
        row = company(
            [doc],
            symbol="AA",
            category="g",
            quarters=[],
            available_at=stamp(18),
            valid_until=(self.now + timedelta(milliseconds=1)).isoformat(),
        )
        for item in checked(doc) + checked(row):
            self.s.e.feed.put(
                dict(kind="news", fixture=True, record=item, available_at=item["available_at"])
            )
        with self.shift(src, "market_from_feed", 2):
            rec = self.s.slot(0)
        self.assertEqual(rec["forecast"]["reason_codes"], ["ISSUE_INTERRUPTION"])
        self.assertFalse(approved_settlement.checked(self.day, rec))
        self.assertNotIn("features", rec)

    def test_expired_cost_at_release_does_not_create_a_direction(self):
        with self.shift(approved_shadow, "_message", 1001):
            rec = costs(self.s, 0, spread=0.01, life=9)
        f = rec["forecast"]
        self.assertEqual(f["cost"]["direction"], "NONE")
        self.assertEqual(f["cost"]["outcome"], "UNKNOWN")
        self.assertNotIn("cost_proof", rec)
        self.assertAlmostEqual(f["latency_ms"], 9001)
        self.assertEqual(instant(rec["at"]), self.now)
        self.assertTrue(approved_settlement.checked(self.day, rec))

    def test_offset_equivalent_receipts_keep_exact_source_spelling(self):
        for i in range(3):
            m, signal, ev = original(i, False)
            end = instant(signal.slot_end)
            if i:
                text = (
                    end.astimezone(ET).isoformat() if i == 1 else end.isoformat().replace("+00:00", "Z")
                )
                signal = replace(signal, slot_end=text)
            self.s.deliver(
                i,
                source=(m, signal, ev),
                witness=dict(receipt=witnessed(m, vars(signal), ev, ev["approved_refs"])),
            )
            rec = self.s.slot(i)
            self.assertEqual(rec["forecast"]["kind"], "PREDICTION")
            self.assertEqual(rec["market_control"]["end"], signal.slot_end)
            out = approved_view.project(self.book, rec["at"], day=DAY, symbol="AA", slot=i)
            self.assertEqual(out["issue"]["forecast"], rec["forecast"])

    def test_final_interrupt_check_time_included(self):
        self.s.deliver(0)
        fn = approved_shadow.restrictions.interruption_since
        self.s.e.clock = lambda: self.now
        seen = []

        def complete(*args, **kwargs):
            result = fn(*args, **kwargs)
            seen.append(args[-1])
            if len(seen) == 2:
                self.now += timedelta(seconds=2, microseconds=1)
            return result

        with patch.object(approved_shadow.restrictions, "interruption_since", side_effect=complete):
            r = self.s.slot(0)
        self.assertEqual(r["forecast"]["reason_codes"], ["LATE_COMPUTE"])
        self.assertFalse(approved_settlement.checked(self.day, r))

    def test_newly_observed_halt_while_checks_finish(self):
        self.s.deliver(0)
        self.s.e.clock = lambda: self.now
        end = self.now - timedelta(seconds=8)
        self.s.e.feed.put(
            dict(
                fixture=True,
                kind="minute",
                symbol="AA",
                day=DAY,
                source="notice",
                start=(end - timedelta(minutes=1)).isoformat(),
                end=end.isoformat(),
                available_at=(self.now + timedelta(milliseconds=1)).isoformat(),
                halt_status="halted",
            )
        )
        fn = approved_shadow.restrictions.interruption_since
        seen = []

        def transit(*args, **kwargs):
            result = fn(*args, **kwargs)
            seen.append(args[-1])
            if len(seen) == 3:
                self.now += timedelta(milliseconds=2)
            return result

        with patch.object(approved_shadow.restrictions, "interruption_since", side_effect=transit):
            r = self.s.slot(0)
        self.assertEqual(r["forecast"]["reason_codes"], ["ISSUE_INTERRUPTION"])
        self.assertFalse(approved_settlement.checked(self.day, r))
