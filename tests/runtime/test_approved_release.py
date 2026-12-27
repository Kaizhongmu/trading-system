"""Clock perturbations injected at the two delivery boundaries, never on real receipts."""
from dataclasses import replace
from datetime import timedelta
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import instant, ET, canonical, decode
from trading_system.runtime import (
    approved_source as src,
    approved_view,
    approved_shadow,
    approved_settlement,
)
from trading_system.runtime.book import Book

if __package__:
    from .approved_slot_fixture import DAY, et, Sample, original, witnessed, stocks
    from .test_approved_cost import costs
    from .test_research_runtime import article, company, checked
else:
    from approved_slot_fixture import DAY, et, Sample, original, witnessed, stocks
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

    def test_current_view_reopens_bound_minute_files_without_rewriting_history(self):
        s = self.s
        s.deliver(0)
        rec = s.slot(0)
        at = self.now.isoformat()

        def view():
            return approved_view.current(self.book, at, enabled=True)

        self.assertEqual(view()["live"]["forecast"], rec["forecast"])
        unchanged = self.book.verify()
        path = next(s.root.glob("*.receipt"))
        original = path.read_bytes()
        path.write_bytes(b" " + original[1:])
        self.assertEqual(view()["gaps"], ["MARKET_MINUTE_EVIDENCE"])
        self.assertNotIn("live", view())
        history = approved_view.project(self.book, at, symbol="AA", day=DAY, slot=0)
        self.assertEqual(history["issue"]["forecast"], rec["forecast"])
        path.write_bytes(original)
        self.assertEqual(view()["live"]["forecast"], rec["forecast"])
        self.assertEqual(self.book.verify(), unchanged)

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

    def _final_delay(self, extra):
        self.s.deliver(0)
        original = approved_shadow.restrictions.interruption_since
        t = self.now

        def late(*args, **kwargs):
            result = original(*args, **kwargs)
            if self.now > t:
                self.now += timedelta(microseconds=extra)
            return result

        with self.shift(src, "confirm_slot", 1999.9), patch.object(
            approved_shadow.restrictions, "interruption_since", side_effect=late
        ):
            return self.s.slot(0)

    def test_inclusive_ten_second_limit_includes_the_post_receipt_check(self):
        rec = self._final_delay(100)
        self.assertTrue(approved_settlement.checked(self.day, rec))
        self.assertEqual(rec["forecast"]["latency_ms"], 10000)
        self.assertEqual(instant(rec["at"]), self.now)

    def test_late_post_receipt_check_stops_instead_of_backdating(self):
        rec = self._final_delay(300)
        self.assertEqual(rec["forecast"]["reason_codes"], ["LATE_COMPUTE"])
        self.assertFalse(approved_settlement.checked(self.day, rec))
        self.assertEqual(instant(rec["at"]), self.now)

    def _notice_while_checking(self, delay):
        self.s.deliver(0)
        self.s.deliver(3)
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
                available_at=(self.now + timedelta(microseconds=delay)).isoformat(),
                halt_status="halted",
            )
        )
        original = approved_shadow.restrictions.interruption_since
        base = self.now

        def veto(*args, **kwargs):
            result = original(*args, **kwargs)
            if self.now > base:
                self.now += timedelta(milliseconds=2)
            return result

        with self.shift(src, "confirm_slot", 1), patch.object(
            approved_shadow.restrictions, "interruption_since", side_effect=veto
        ):
            return self.s.slot(0)

    def test_halt_during_last_check_is_not_issued_or_scored(self):
        r = self._notice_while_checking(2000)
        self.assertFalse(approved_settlement.checked(self.day, r))
        self.assertEqual(r["forecast"]["reason_codes"], ["ISSUE_INTERRUPTION"])
        self.s.e.clock = None
        at = self.s.slot(3)["at"]
        read = approved_view.project(self.book, at, symbol="AA", day=DAY, slot=0)
        self.assertEqual(read["status"], "stopped")
        self.assertIsNone(read.get("label"))
        self.s.e.execute(self.s.jobs["review", ""])
        self.assertEqual(self.book.read("approved_review", DAY)["issued"], 0)
        self.book.verify()

    def test_later_notice_cannot_be_used_before_first_sight(self):
        r = self._notice_while_checking(3001)
        self.assertTrue(approved_settlement.checked(self.day, r))
        self.assertEqual(instant(r["at"]), self.now)
        self.assertIn("live", approved_view.current(self.book, r["at"], enabled=True))
        after = (self.now + timedelta(microseconds=1)).isoformat()
        self.assertNotIn("live", approved_view.current(self.book, after, enabled=True))
        self.s.e.clock = None
        mature = self.s.slot(3)["at"]
        read = approved_view.project(self.book, mature, day=DAY, symbol="AA", slot=0)
        self.assertEqual(read["settlement_gaps"], ["SHADOW_ANCHOR_INTERRUPTED"])
        self.assertIsNone(read["label"])
        self.s.e.execute(self.s.jobs["review", ""])
        review = self.book.read("approved_review", DAY)
        self.assertEqual((review["issued"], review["metrics"]["n"]), (1, 0))
        self.assertIsNone(review["panel"])
        self.assertEqual(self.book.read("approved_forecast", DAY + "/0"), r)
        self.book.verify()

    def test_rollback_in_post_receipt_veto(self):
        rec = self._final_delay(-200)
        self.assertEqual(rec["forecast"]["reason_codes"], ["SHADOW_CLOCK"])
        self.assertFalse(approved_settlement.checked(self.day, rec))

    def test_minute_plan_expires_during_final_verification(self):
        # Only the independently pinned approval has this shorter deadline.
        expiry = (self.now + timedelta(milliseconds=100)).isoformat()
        store = stocks.store_new

        def limited(path, raw):
            if path.name == "approval.json":
                raw = canonical(dict(decode(raw), valid_until=expiry))
            return store(path, raw)

        with TemporaryDirectory() as folder:
            b = Book(Path(folder).resolve() / "fixture", "fixture")
            try:
                with patch.object(stocks, "store_new", side_effect=limited):
                    self.s = Sample(b)
                day = self.s.activate()
                self.s.deliver(0)
                with self.shift(src, "confirm_slot", 200):
                    rec = self.s.slot(0)
                self.assertEqual(rec["forecast"]["reason_codes"], ["SHADOW_EXPIRED"])
                self.assertFalse(approved_settlement.checked(day, rec))
                self.assertNotIn("live", approved_view.current(b, rec["at"], enabled=True))
                b.verify()
            finally:
                b.close()

    def _limit_sector(self):
        expiry = (self.now + timedelta(milliseconds=150)).isoformat()
        original = stocks._wrap

        def limited(item, plan, pin, session, symbol, end):
            name, payload, data = original(item, plan, pin, session, symbol, end)
            if symbol == self.day["settings"]["sector"] and end == self.now - timedelta(seconds=8):
                data = canonical(dict(decode(data), valid_until=expiry))
            return name, payload, data

        with patch.object(stocks, "_wrap", side_effect=limited):
            self.s.deliver(0)
        return expiry

    def test_earliest_minute_expiry_withdraws_only_current_view(self):
        expiry = self._limit_sector()
        rec = self.s.slot(0)
        self.assertTrue(approved_settlement.checked(self.day, rec))
        self.assertEqual(instant(rec["expires_at"]), instant(expiry))
        self.assertEqual(rec["validity"]["anchors"]["sector"], expiry)
        self.assertIn("live", approved_view.current(self.book, rec["at"], enabled=True))
        self.assertNotIn("live", approved_view.current(self.book, expiry, enabled=True))
        old = approved_view.project(self.book, expiry, symbol="AA", day=DAY, slot=0)
        self.assertEqual(old["issue"]["forecast"], rec["forecast"])
        stale = dict(rec, expires_at=(self.now + timedelta(milliseconds=149)).isoformat())
        stale["envelope"] = approved_shadow._message(self.day, stale, code=rec["code"])
        with self.assertRaisesRegex(ValueError, "SHADOW_SNAPSHOT"):
            approved_settlement.checked(self.day, stale)

    def test_last_minute_deadline_is_exclusive_for_release(self):
        self._limit_sector()
        with self.shift(src, "confirm_slot", 150):
            rec = self.s.slot(0)
        self.assertEqual(rec["forecast"]["reason_codes"], ["SHADOW_EXPIRED"])
        self.assertFalse(approved_settlement.checked(self.day, rec))

    def test_read_legacy_receipt_with_three_deadlines(self):
        self.s.deliver(0)
        rec = self.s.slot(0)
        short = dict(rec)
        del short["validity"]
        with self.assertRaisesRegex(ValueError, "SHADOW_BINDING"):
            approved_settlement.checked(self.day, short)
        short["envelope"] = approved_shadow._message(self.day, short, code=rec["code"])
        self.assertTrue(approved_settlement.checked(self.day, short))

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
