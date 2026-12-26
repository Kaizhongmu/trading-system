"""The anonymous reviewer can accept a model while costs still fail S36."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.core import instant
from trading_system.runtime import approved_view as view
from trading_system.runtime.book import Book

if __package__:
    from .approved_slot_fixture import Sample, DAY, et, original, witnessed, qa
else:
    from approved_slot_fixture import Sample, DAY, et, original, witnessed, qa


def costs(s, i, *, spread=3, submitted=None, bucket=None, proof=True, life=50, bad_stress=False):
    m, sig, ev = (
        original(i, False) if spread == 3 else qa._slot_inputs(s.daily, i, rising=True, spread=spread)
    )
    args, refs, packet = cost_packet(i, sig, ev, spread, submitted, bucket, life, bad_stress)
    s.deliver(
        i,
        source=(m, sig, args),
        witness=dict(receipt=witnessed(m, vars(sig), args, refs), approved_refs=refs),
    )
    if proof:
        s.e.feed.put(packet)
    return s.slot(i)


def cost_packet(i, sig, ev, spread, submitted=None, bucket=None, life=50, bad_stress=False):
    ref = "verified-" + str(i)
    bucket = str(i) if bucket is None else bucket
    candidate = spread if submitted is None else submitted
    end = instant(sig.slot_end)
    past = (end - timedelta(days=1)).isoformat()
    sample = dict(
        id="test",
        instrument_id="AA",
        time_bucket=bucket,
        available_at=past,
        entry_slippage_bps=0.01,
        exit_slippage_bps=0.01,
    )
    basic = dict(
        instrument_id="AA",
        time_bucket=bucket,
        spread_bps=candidate,
        as_of=past,
        entry_slippage_bps=0.01,
        exit_slippage_bps=0.01,
        sample_count=1,
        sample_ref="x",
        cost_version="t",
        round_trip_bps=round(candidate + 0.02, 4),
        missing_reason=None,
        method="historical_median",
    )
    stress = dict(basic, method="stress_p75")
    if bad_stress:
        stress.update(exit_slippage_bps=0.02, round_trip_bps=round(candidate + 0.03, 4))
    receipt = dict(
        verified_ref=ref,
        source="unit",
        instrument_id="AA",
        slot=i,
        slot_end=sig.slot_end,
        effective_at=sig.slot_end,
        valid_until=(end + timedelta(seconds=life)).isoformat(),
        available_at=sig.slot_end,
        costs=[basic, stress],
        samples=[sample],
    )
    args = dict(ev, cost=basic, cost_ref=ref, bucket=bucket)
    refs = sorted(set(ev["approved_refs"]) | {ref})
    packet = dict(
        kind="cost_evidence",
        fixture=True,
        available_at=sig.slot_end,
        record=receipt,
        minute_ref=ev["delivery"]["minutes"]["equity"][-1]["sha256"],
    )
    return args, refs, packet


class Cost(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.b = Book(Path(tmp.name).resolve() / "fixture", "fixture")
        self.addCleanup(self.b.close)
        self.s = Sample(self.b)
        self.assertTrue(self.s.activate()["slot_ready"])

    def test_unknown_if_wrong_bucket_missing_or_late_evidence_wrong_spread_or_stress(self):
        cases = (
            dict(submitted=0.01, bucket="191", proof=False),
            dict(proof=False),
            dict(life=8),
            dict(submitted=0.01),
            dict(bad_stress=True),
        )
        for i, kw in enumerate(cases):
            with self.subTest(case=kw):
                r = costs(self.s, i, **kw)
                f = r["forecast"]
                self.assertEqual(f["kind"], "PREDICTION", f)
                self.assertNotIn("cost_proof", r)
                self.assertEqual(
                    f["cost"], dict(outcome="UNKNOWN", direction="NONE", reason="UNVERIFIED_COST")
                )
                read = view.project(self.b, r["at"], day=DAY, symbol="AA", slot=i)
                self.assertEqual(read["issue"]["forecast"], f)
        self.assertEqual(self.b.verify()["labels"], 2)

    def test_cost_conflict_at_issue_withdraws_only_the_direction(self):
        from unittest.mock import patch
        from trading_system.runtime import restrictions

        s = self.s
        when = s.jobs["slot", "1"].when
        later = when + timedelta(milliseconds=500)
        now = [when]
        original_check = restrictions.next_veto_clock

        def slow(*a, **kw):
            result = original_check(*a, **kw)
            now[0] = later
            return result

        m, sig, ev = qa._slot_inputs(s.daily, 1, rising=True, spread=0.01)
        args, refs, packet = cost_packet(1, sig, ev, 0.01)
        s.deliver(
            1,
            source=(m, sig, args),
            witness=dict(receipt=witnessed(m, vars(sig), args, refs), approved_refs=refs),
        )
        s.e.feed.put(packet)
        s.e.feed.put(
            dict(
                packet,
                available_at=later.isoformat(),
                record=dict(packet["record"], verified_ref="other"),
            )
        )
        s.e.clock = lambda: now[0]
        with patch.object(restrictions, "next_veto_clock", side_effect=slow):
            r = s.slot(1)
        self.assertEqual(r["forecast"]["kind"], "PREDICTION", r)
        self.assertEqual(instant(r["at"]), later)
        self.assertNotIn("cost_proof", r)
        self.assertEqual(
            r["forecast"]["cost"], dict(outcome="UNKNOWN", direction="NONE", reason="UNVERIFIED_COST")
        )
        self.assertEqual(view.current(self.b, r["at"], enabled=True)["live"]["forecast"], r["forecast"])
        self.b.verify()

    def test_actual_same_minute_below_cost(self):
        r = costs(self.s, 0)
        self.assertEqual(r["forecast"]["cost"]["outcome"], "BELOW_COST")
        self.assertEqual(r["forecast"]["cost"]["direction"], "NONE")
        self.assertEqual(r["cost_proof"]["pressure_bps"], 3.02)
        self.assertEqual(view.current(self.b, r["at"], enabled=True)["live"]["forecast"], r["forecast"])

    def test_covered_still_withdrawn_at_cost_expiry_history_keeps_issue(self):
        r = costs(self.s, 0, spread=0.01)
        f = r["forecast"]
        self.assertEqual(f["kind"], "PREDICTION", f)
        self.assertEqual(f["cost"]["outcome"], "COVERED", f)
        self.assertEqual(f["cost"]["direction"], "DOWN")
        self.assertEqual(f["cost"]["round_trip_cost_bps"], 0.03)
        before = et(DAY, "09:32:49").isoformat()
        end = et(DAY, "09:32:50").isoformat()
        self.assertEqual(view.current(self.b, before, enabled=True)["live"]["forecast"], f)
        closed = view.current(self.b, end, enabled=True)["live"]
        self.assertEqual(closed["cost_withdrawn"], "SHADOW_COST_EXPIRED")
        self.assertEqual(closed["forecast"]["cost"]["direction"], "NONE")
        self.assertEqual(closed["forecast"]["r_hat_bps"], f["r_hat_bps"])
        self.assertEqual(view.project(self.b, end, day=DAY, symbol="AA", slot=0)["issue"]["forecast"], f)
