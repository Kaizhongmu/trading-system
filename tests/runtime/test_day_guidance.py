"""Isolated feature inputs, with no training, labels or score changes."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import test_accuracy as journal
from test_application import FIRST, SETTINGS
from test_recovery import stamp
from test_revenue_guidance import example
from trading_system.core import canonical
from trading_system.runtime import day_guidance as adapter, day_segments, result, revenue_guidance
from trading_system.runtime.book import Book
from trading_system.runtime.daily_data import pin
from trading_system.runtime.inputs import Feed

CUTOFF = stamp(t="00:01")


def packet(value="105.7"):
    p = example()
    for item in [p, *p["rows"]]:
        item["symbol"] = SETTINGS["symbol"]
    p["rows"][1]["value"] = value
    return p


def envelope(p, ready=CUTOFF):
    subject = dict(
        packet=p,
        comparison_ref=pin(revenue_guidance.compare(p)),
        by="writer",
        available_at=p["as_of"],
        target=FIRST,
        selection_ref=pin(SETTINGS),
    )
    review = dict(
        source_sha256=pin(subject),
        subject_kind=adapter.KIND,
        reviewer="checker",
        decision="approved",
        review_ref=pin(["review", subject]),
        available_at=ready,
    )
    return dict(
        kind=adapter.KIND, fixture=True, available_at=ready, record=dict(subject=subject, review=review)
    )


class RevenueInput(TestCase):
    def read(self, *rows, mode="fixture", cutoff=CUTOFF):
        with TemporaryDirectory() as tmp:
            b = Book(Path(tmp) / "isolated", mode)
            try:
                feed = Feed(b)
                for row in rows:
                    feed.put(row)
                return adapter.candidate_input(feed, SETTINGS, FIRST, cutoff)
            finally:
                b.close()

    def test_signed_ratio_and_closed_endpoints_do_not_reuse_distance(self):
        for value, expected in [("105.7", 0.032), ("102.5", 0), ("100", 0), ("97.5", 0), ("96", -0.015)]:
            with self.subTest(value=value):
                item = envelope(packet(value))
                self.assertAlmostEqual(self.read(item)["value"], expected)
        self.assertEqual(revenue_guidance.compare(packet("100"))["distance"], "2.5")
        for bounds in (["0", "0"], ["-2", "2"], ["99", "90"], ["NaN", "100"], None):
            self.assertIsNone(adapter._gap("100", bounds))

    def test_approval_version_clock_scope_and_conflicting_sources(self):
        self.assertIsNone(self.read())
        clean = envelope(packet())
        self.assertIsNone(self.read(clean, envelope(packet("100"))))
        later = stamp(t="00:02")
        for field, value in [
            ("reviewer", "WRITER"),
            ("decision", "rejected"),
            ("source_sha256", pin("old")),
            ("available_at", later),
        ]:
            item = envelope(packet())
            item["record"]["review"][field] = value
            self.assertIsNone(self.read(item))
        changed = envelope(packet())
        changed["record"]["subject"]["packet"]["rows"][1]["value"] = "103"
        self.assertIsNone(self.read(changed))
        p = packet()
        p["rows"].append(dict(p["rows"][0], midpoint="101", source_ref=pin("conflict")))
        self.assertIsNone(self.read(envelope(p)))
        self.assertIsNone(self.read(dict(clean, available_at=later)))
        self.assertIsNone(self.read(envelope(packet()), cutoff=stamp(t="00:00")))
        other = packet()
        for r in [other, *other["rows"]]:
            r["symbol"] = "OTHER"
        self.assertIsNone(self.read(envelope(other)))
        item = dict(clean, fixture=False)
        self.assertEqual(self.read(item, mode="replay")["value"], 0.032)
        with self.assertRaisesRegex(ValueError, "ISOLATED_DAILY_ONLY"):
            self.read(item, mode="local")

    def test_complete_comparison_later_than_actual_cannot_enter_earlier_card(self):
        p = packet()
        late = stamp(t="00:02")
        p["as_of"] = late
        p["rows"].append(
            dict(
                p["rows"][1],
                source_ref=pin("copy"),
                source_kind="exhibit",
                received_at=CUTOFF,
                available_at=late,
            )
        )
        comparison = revenue_guidance.compare(p)
        self.assertLess(comparison["first_actual_available_at"], CUTOFF)
        self.assertEqual(comparison["available_at"], late)
        self.assertIsNone(self.read(envelope(p)))
        self.assertIsNone(self.read(envelope(p, late)))
        self.assertEqual(self.read(envelope(p, late), cutoff=late)["value"], 0.032)

    def test_daily_activation_preserves_existing_estimate_and_seals_the_input(self):
        def activate(item):
            book, engine = journal.Accuracy.fixture(self)
            if item:
                path = book.root / "data.jsonl"
                path.write_bytes(canonical(item) + b"\n")
                engine.feed.load(path)
            at = stamp(t="09:00")
            engine.run(through=at)
            book.verify()
            row = book.read("daily", FIRST)
            saved = day_segments.recorded(book.mode, row)
            with closing(Book(book.root, book.mode, readonly=True)) as reader:
                view = result.project(reader, at, symbol=row["symbol"], day=FIRST)["residual_comparison"][
                    "alternative"
                ]
            self.assertEqual(view.get("candidate_inputs"), saved.get("candidate_inputs"))
            return row, saved

        base, no_input = activate(None)
        late, held = activate(envelope(packet(), stamp(t="00:02")))
        self.assertNotIn("candidate_inputs", held)
        self.assertEqual(no_input, held)
        self.assertEqual(base["card"], late["card"])
        row, trial = activate(envelope(packet()))
        self.assertEqual(row["card"], base["card"])
        inp = trial["candidate_inputs"]["revenue_gap"]
        self.assertEqual((inp["value"], inp["cutoff"]), (0.032, CUTOFF))
        for k in ("mu_close", "mu_on", "mu_id", "p_up", "sigma_close"):
            self.assertEqual(trial[k], no_input[k])
