"""Independent arrival clocks for optional microstructure evidence."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.core import canonical, digest, instant
from trading_system.runtime.book import Book, selection
from trading_system.runtime.inputs import Feed
from trading_system.runtime.signal_factors import features
from trading_system.slots import MINUTE
from test_signal import calendar, minutes, prior
from test_signal_review import example


class Supplements(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.b = Book(Path(tmp.name) / "fixture", "fixture")
        self.addCleanup(self.b.close)
        self.day = "2026-12-21"
        self.session = next(r for r in calendar() if r["session_date"] == self.day)
        self.open = instant(self.session["open_at"])
        self.feed = Feed(self.b)
        self.settings = selection("TEST", "MKT", "SEC")
        self.raw = minutes(self.session, 4)
        with self.b.transaction():
            for rows in self.raw.values():
                for i, r in enumerate(rows):
                    r.update(day=self.day, kind="minute", fixture=True, bar_hash=digest(canonical(r)))
                    self.feed.put(r)
        self.stock = self.raw["TEST"]

    def calculate(self, length, lag=8):
        end = self.open + length * MINUTE
        at = (end + timedelta(seconds=lag)).isoformat()
        panel = self.feed.minutes(self.settings, at, self.day, end.isoformat())
        return features(
            settings=self.settings,
            session=self.session,
            at=at,
            minutes=panel,
            card=prior(self.day, 390, 2),
        )

    def submit(self, kind, length, record, lag, anchor=None):
        bar = self.stock[length - 1]
        seen = instant(bar["end"]) + timedelta(seconds=lag)
        self.feed.put(
            dict(
                kind=kind,
                fixture=True,
                minute_ref=anchor or bar["bar_hash"],
                available_at=seen.isoformat(),
                record=record,
            )
        )

    def quotes(self):
        values = []
        for i in (1, 2):
            t = (self.open + i * MINUTE).isoformat()
            values.append(
                canonical(
                    dict(
                        kind="best_quotes",
                        instrument_id="TEST",
                        venue_scope="unit",
                        source_ref="anon",
                        exchange_at=t,
                        sequence=i,
                        available_at=t,
                        bid_price=2.0,
                        ask_price=3.0,
                        bid_size=100 + 5 * i,
                        ask_size=200,
                    )
                )
            )
        return dict(
            verified_ref="unit",
            instrument_id="TEST",
            slot_end=self.stock[3]["end"],
            available_at=(self.open + 4 * MINUTE + timedelta(seconds=4)).isoformat(),
            manifests={"best_quotes": ["unit", "anon", list(map(digest, values))]},
            quotes=[r.decode() for r in values],
        )

    def test_qa19_flow_manifest_and_raw_event_provenance_are_checked_before_commit(self):
        from trading_system.core import decode
        from trading_system.runtime.integrity import require_environment

        raw = self.quotes()
        t = raw["available_at"]
        original = dict(self.stock[3], source="equity", fixture=False)
        original.pop("bar_hash")
        path = self.b.root.parent / "delivery.jsonl"
        for mode in ("local", "replay"):
            b = Book(self.b.root.parent / mode, mode)
            self.addCleanup(b.close)
            feed = Feed(b)
            for kind, name in (("best_quotes", "quotes"), ("trade", "trades")):
                for field in ("venue", "source", "venue_scope", "source_ref", "flag", "both"):
                    with self.subTest(mode=mode, kind=kind, field=field):
                        venue = "venue-test" if field == "venue" else "venue"
                        source = "fixture" if field in ("source", "both") else "provider"
                        events = []
                        for text in raw["quotes"]:
                            row = dict(
                                decode(text.encode()),
                                kind=kind,
                                source_ref="fixture" if field in ("source_ref", "both") else "provider",
                                venue_scope="模拟" if field == "venue_scope" else "venue",
                            )
                            if field == "flag":
                                row["is_synthetic"] = True
                            events.append(canonical(row))
                        tape = dict(
                            verified_ref="archive",
                            instrument_id=raw["instrument_id"],
                            slot_end=raw["slot_end"],
                            available_at=t,
                            manifests={kind: [venue, source, list(map(digest, events))]},
                            **{name: [r.decode() for r in events]}
                        )
                        supplement = dict(
                            kind="flow_evidence",
                            available_at=t,
                            record=tape,
                            minute_ref=digest(canonical(original)),
                        )
                        for row in (supplement, dict(original, flow_evidence=tape)):
                            path.write_bytes(canonical(original) + b"\n" + canonical(row) + b"\n")
                            with self.assertRaisesRegex(ValueError, "MIXED_DATA"):
                                feed.load(path, received=t)
                            self.assertEqual(b.verify()["inputs"], 0)
                            self.assertEqual(b.verify()["imports"], 0)
            require_environment(dict(flow_evidence=raw), mode)
            require_environment(dict(title="Test", quotes=["text in a news article"]), mode)
            with self.assertRaisesRegex(ValueError, "INVALID_JSON"):
                require_environment(dict(flow_evidence=dict(raw, quotes=["{"])), mode)
        require_environment(dict(fixture=True, record=tape), "fixture")

    def test_same_slot_tape_arrives_after_base_bar(self):
        q = self.quotes()
        self.submit("flow_evidence", 4, q, 7)
        self.assertEqual(self.calculate(4, 6)["ofi_mode"], "MISSING")
        done = self.calculate(4)
        self.assertEqual(done["ofi_mode"], "TRUE_OFI")
        self.assertEqual(done["raw"]["ofi"], 5.0)
        self.assertNotIn(
            "flow_evidence",
            self.feed.price("TEST", self.day, done["available_at"], end=self.stock[-1]["end"]),
        )
        self.assertTrue(self.b.verify()["inputs"])

    def test_late_and_wrong_anchor_cannot_supply_ofi(self):
        q = self.quotes()
        self.submit("flow_evidence", 4, q, 5, anchor=self.stock[2]["bar_hash"])
        self.submit("flow_evidence", 4, q, 7.01)
        self.assertEqual(self.calculate(4)["ofi_mode"], "MISSING")
        with self.assertRaisesRegex(ValueError, "SUPPLEMENT"):
            self.submit("flow_evidence", 4, q, 3)

    def test_costs_require_timely_nonconflicting_evidence(self):
        sample = example(self.day, self.session, 1)["row"]["execution"]
        end = self.open + 2 * MINUTE
        p = dict(
            verified_ref="fixture",
            source="unit",
            instrument_id="TEST",
            slot=0,
            slot_end=end.isoformat(),
            effective_at=end.isoformat(),
            valid_until=(end + MINUTE).isoformat(),
            available_at=(end + timedelta(seconds=1)).isoformat(),
            costs=sample["costs"],
            samples=sample["samples"],
        )
        self.submit("cost_evidence", 2, p, 5)
        self.assertIsNone(self.calculate(2, 4)["cost_bps"])
        self.assertEqual(self.calculate(2, 6)["cost_bps"], 0.3)
        self.submit("cost_evidence", 2, dict(p, verified_ref="other"), 7)
        result = self.calculate(2)
        self.assertIsNone(result["cost_bps"])
        self.assertEqual(result["quality"]["supplement_conflicts"], ["cost_evidence"])
        self.assertEqual(self.calculate(2, 6)["cost_bps"], 0.3)
