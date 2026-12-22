"""Test delivery boundaries with primitive keys, never a fabricated daily batch."""
from dataclasses import replace
from unittest import TestCase

from trading_system.core import digest
from trading_system.delivery import Batch, Snapshot, _clock, _counts, _membership, preflight


class DeliveryChecks(TestCase):
    def test_exact_bytes_and_same_scope(self):
        scope = Batch("b", "v", "d", "t")
        raw = b'{ "k": 1 }\n'
        snap = Snapshot("ref", raw)
        pins = {(scope, "kind", "ref"): digest(raw)}
        self.assertEqual(snap.open(scope, "kind", pins), {"k": 1})
        for name in ("run_id", "as_of", "target_session", "list_version"):
            with self.assertRaises(ValueError):
                snap.open(replace(scope, **{name: "x"}), "kind", pins)
        for other in (replace(snap, ref="r"), replace(snap, raw=raw.strip())):
            with self.assertRaises(ValueError):
                other.open(scope, "kind", pins)
        with self.assertRaises(ValueError):
            snap.open(scope, "other", pins)

    def test_current_preview_and_eligible_evidence_differ(self):
        from trading_system.delivery import _news_scope
        preview, evidence = {"p", "e"}, {"e"}
        scope = dict(instrument="a", membership="regular", changes={"v": ("a", "regular", ("e",))})
        _news_scope(preview, evidence, [("p", None, None), ("e", "v", None)], ["e"], **scope)
        for changes in ({}, {"v": ("b", "regular", ("e",))}, {"v": ("a", "start", ("e",))},
                        {"v": ("a", "regular", ("other",))}):
            with self.assertRaises(ValueError):
                _news_scope(preview, evidence, [("e", "v", None)], [], instrument="a",
                            membership="regular", changes=changes)
        for ref, event, structural in (("old", None, []), ("p", "v", []),
                                       ("p", None, ["p"]), ("p", None, ["e"])):
            with self.assertRaises(ValueError):
                _news_scope(preview, evidence, [(ref, event, None)], structural, **scope)

    def test_revision_key_and_empty_gate(self):
        self.assertEqual(_counts([], True), (0, 0))
        for flag in (False, None, 1):
            with self.assertRaises(ValueError):
                _counts([], flag)
        keys = [("e", "a", 1), ("e", "a", 2), ("e", "b", 1)]
        self.assertEqual(_counts(keys, False), (2, 1))
        with self.assertRaises(ValueError):
            _counts(keys, True)
        for other in [keys[1], ("e", "a", True), ("", "a", 1), ("e", "a", 0)]:
            with self.assertRaises(ValueError):
                _counts([*keys, other], False)

    def test_one_row_per_identity(self):
        # Identity partition only. No company, security or score records.
        with self.assertRaises(ValueError):
            _membership({}, [])
        with self.assertRaises(ValueError):
            _membership({"a": "regular"}, [("a", "start")])
        with self.assertRaises(ValueError):
            _membership({"a": "regular"}, [("a", "regular")] * 2)

    def test_cutoff_and_unresolved_schedules(self):
        t = "2000-01-03T23:59:00-05:00"
        _clock(t, "2000-01-03", "2000-01-04", "2000-01-04T05:02:00Z")
        with self.assertRaisesRegex(ValueError, "BATCH_CLOCK"):
            _clock("2000-01-04T04:59:00.000001Z", "2000-01-03", "2000-01-04",
                   "2000-01-04T05:02:00Z")
        for left, right in [("1999-12-31", "2000-01-03"), ("2000-01-02", "2000-01-03"),
                            ("2000-01-03", "2000-01-05")]:
            with self.assertRaisesRegex(ValueError, "R05_UNRESOLVED"):
                _clock(t, left, right, t)
        with self.assertRaises(ValueError):
            _clock(t, "2000-01-03", "2000-01-04", "2000-01-03T23:58:59-05:00")

    def test_company_pins_before_reconciliation_require_the_full_exact_roster(self):
        from trading_system.delivery import _company_roster
        b = Batch("b", "v", "d", "2024-04-01T00:00:00Z")
        item = Snapshot("r", b"{}")
        for snapshots, reviews in ((None, {}), ({}, {}), ({"x": item}, {"other": {}}),
                                   ({"y": item}, {}), ({"x": item, "y": item}, {})):
            with self.assertRaisesRegex(ValueError, "COMPANY_ROSTER"):
                _company_roster(b, {"x": "regular"}, snapshots, reviews, {}, ())
        for name, codes in ((("r",), "SHARED_REFERENCE"), ((), "SNAPSHOT_BINDING")):
            with self.assertRaisesRegex(ValueError, codes):
                _company_roster(b, {"x": "regular"}, {"x": item}, {}, {}, name)

    def test_missing_and_aliases_never_deliver(self):
        ref = Snapshot("r", b"{}")
        inputs = dict(batch=Batch("a", "b", "c", "d"), review_request_id="q",
                      page2=ref, events=ref, calendar=ref, quality=ref, frozen_at=None,
                      windows=(), pins={}, members={}, verified_counts={}, coverage=None)
        for item in ({}, inputs, dict(inputs, page2=replace(ref, ref="y"),
                                     calendar=replace(ref, ref="z"), quality=replace(ref, ref="x"))):
            result = preflight(**item)
            self.assertFalse(result["delivered"])
            self.assertTrue(result["blockers"])
            self.assertIsNone(result["candidate"])
        self.assertEqual(preflight(**inputs)["blockers"], ("SHARED_REFERENCE",))
