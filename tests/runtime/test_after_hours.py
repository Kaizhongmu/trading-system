"""After-hours prices use the original session and the actual transport clock."""
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, digest, instant
from trading_system.observations import checked_bar
from trading_system.runtime import desk, result as results, service, workspace
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from test_application import FIRST, LAST, SETTINGS, fill


def when(t, day=FIRST):
    return et(day, t).isoformat()


def packet(close, *, day=FIRST, end="17:00", issued="17:01", received="17:02", **changes):
    bar = dict(
        instrument_id="AAA",
        kind="equity",
        session_date=day,
        session="after_hours",
        bar_start=when("13:00", day),
        bar_end=when(end, day),
        received_at=when(end, day),
        available_at=when(issued, day),
        source_ref="fixture",
        venue_scope="all",
        currency="USD",
        open=close - 0.02,
        high=close + 0.05,
        low=close - 0.04,
        close=close,
        volume=450,
        price_basis="adjusted",
        adjustment_version="fixture-1",
        corporate_action_as_of=when("12:59", day),
        halt_status="trading",
        vwap=None,
        spread_bps=None,
        missing_fields=["vwap", "spread_bps"],
    )
    bar.update(changes)
    return dict(
        fixture=True,
        kind="post",
        symbol="AAA",
        source="fixture",
        day=day,
        available_at=when(received, day),
        record=bar,
    )


def prepare(home):
    b = Book(home / "fixture", "fixture")
    b.select(when("00:00"), **SETTINGS)
    engine = Engine(b, FIRST, LAST)
    original = engine.feed.put

    def put(row):
        if row["kind"] == "daily":
            row.update(venue_scope="all", currency="USD", instrument_kind="equity")
        return original(row)

    with patch.object(engine.feed, "put", side_effect=put):
        fill(engine, n=0)
    return b, engine


class ExtendedMarket(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.book, self.engine = prepare(self.home)
        self.addCleanup(lambda: self.book.close())
        self.feed = self.engine.feed
        self.base = self.feed.price("AAA", FIRST, when("13:01"))["close"]

    def view(self, t):
        service.preview(self.engine, SETTINGS, when(t))
        data = desk.project(self.book, at=when(t))["research"]
        item = next(v for v in data["observations"] if v["symbol"] == "AAA")
        self.assertEqual(item["days"][-1]["day"], FIRST)
        return item["days"][-1], data["observation_inputs"]["AAA"][FIRST]

    def test_late_separate_input_reaches_observation_and_next_frozen_research(self):
        raw = packet(71.50)
        checked_bar(raw["record"], self.engine.dates[FIRST], raw["available_at"], after_hours=True)
        folder = workspace.private(self.home / "inbox")
        (folder / "after.jsonl").write_bytes(canonical(raw) + b"\n")
        with patch.object(workspace, "stamp", return_value=when("17:02")):
            (entry,) = workspace.inbox(self.feed, self.home)
            self.assertEqual(entry["status"], "received", entry)
            self.assertEqual(workspace.inbox(self.feed, self.home), [])
        self.assertIsNone(self.view("17:01:59")[0]["after_hours_bps"])
        result, inputs = self.view("17:02:00")
        expected = 10000 * log(71.5 / self.base)
        self.assertAlmostEqual(result["after_hours_bps"], expected, places=9)
        self.assertEqual(inputs["post"]["sha256"], digest(canonical(raw)))
        self.assertEqual(inputs["post"]["close"], 71.5)
        self.assertEqual(inputs["post"]["end"], when("17:00"))
        self.assertEqual(inputs["field_at"]["after_hours_bps"], raw["available_at"])
        self.assertNotIn("post_bps", self.feed.price("AAA", FIRST, when("17:04")))
        self.engine.run(through=when("23:59:01"))
        cp = self.book.latest("checkpoint", when("23:59:01"))
        frozen = self.book.read("research", cp["research"])
        self.assertAlmostEqual(
            frozen["observations"][0]["days"][-1]["after_hours_bps"], expected, places=9
        )
        self.book.close()
        self.book = Book(self.home / "fixture", "fixture")
        previous = results.project(self.book, when("17:01:59"), symbol="AAA", day=FIRST)
        self.assertNotIn("post_close", previous)
        now = results.project(self.book, when("17:02"), symbol="AAA", day=FIRST)
        self.assertAlmostEqual(now["post_close"]["bps"], expected, places=9)
        self.assertEqual(now["closing"], previous["closing"])
        self.assertEqual(now["points"], previous["points"])
        self.assertIsNone(now["closing"]["days"][-1]["after_hours_bps"])
        tomorrow = "2026-11-28"
        reread = desk.project(self.book, at=when("00:01", tomorrow), day=tomorrow)["research"]
        self.assertEqual(reread["version"], frozen["version"])
        self.assertEqual(reread["observation_inputs"]["AAA"][FIRST]["post"], inputs["post"])
        self.assertEqual(self.book.verify()["pending"], 0)

    def test_wrong_bar_and_future_clocks_never_enter_daily_receipts(self):
        for raw in (
            packet(70, bar_start=when("16:00")),
            packet(70, day=LAST),
            packet(70, end="20:01", issued="20:02", received="20:03"),
            packet(70, received_at=when("16:58")),
            packet(70, received="17:00"),
            packet(70, source_ref="other"),
            packet(70, instrument_id="BBB"),
            packet(70, halt_status="halted"),
            packet(70, price_basis="raw"),
            packet(70, corporate_action_as_of=when("17:03")),
            dict(packet(70), post_bps=10000),
            dict(packet(70), upstream_at=when("17:00")),
        ):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                self.feed.put(raw)
        self.assertEqual(
            self.book.conn.execute("SELECT count(*) FROM inputs WHERE kind='post'").fetchone()[0], 0
        )
        self.assertIsNone(self.view("20:04")[0]["after_hours_bps"])

    def test_mismatched_basis_cannot_evict_daily_or_a_valid_post_bar(self):
        self.feed.put(packet(74, adjustment_version="fixture-2"))
        self.feed.put(packet(73, venue_scope="other"))
        value, detail = self.view("17:03")
        self.assertIsNone(value["after_hours_bps"])
        self.assertEqual(detail["post_gap"], "POST_SCOPE")
        self.assertEqual(detail["close"], self.base)
        self.feed.put(packet(70, received="17:04"))
        self.feed.put(packet(72, end="18:30", issued="18:31", received="18:32", venue_scope="other"))
        value, detail = self.view("18:33")
        self.assertEqual(detail["post"]["close"], 70)
        self.assertAlmostEqual(value["after_hours_bps"], 10000 * log(70 / self.base))
        self.assertNotIn("post_gap", detail)

    def test_longest_closed_window_wins_upstream_revision_and_duplicates(self):
        a = packet(71)
        self.feed.put(a)
        self.feed.put(packet(72, end="19:00", issued="19:01", received="19:02"))
        self.feed.put(packet(69.5, end="18:00", issued="19:03", received="19:04"))
        self.feed.put(packet(69, end="19:00", issued="19:05", received="19:06"))
        duplicate = packet(72, end="19:00", issued="19:01", received="19:07")
        self.feed.put(duplicate)
        for t, p in (("17:03", 71), ("19:04", 72), ("19:06", 69), ("19:07", 69)):
            value, detail = self.view(t)
            self.assertEqual(detail["post"]["close"], p)
            self.assertAlmostEqual(value["after_hours_bps"], 10000 * log(p / self.base))
        self.assertEqual(instant(detail["post_at"]), instant(when("19:06")))

    def test_conflict_held_until_new_revision_does_not_change_frozen_research(self):
        self.feed.put(packet(71))
        self.feed.put(packet(72, received="17:04"))
        self.feed.put(packet(73, issued="17:05", received="17:06"))
        early, _ = self.view("17:03")
        now, detail = self.view("17:04")
        self.assertIsNone(now["after_hours_bps"])
        self.assertEqual(detail["post_gap"], "POST_CONFLICT")
        self.assertNotIn("post", detail)
        self.assertAlmostEqual(early["after_hours_bps"], 10000 * log(71 / self.base))
        self.assertEqual(self.view("17:06")[1]["post"]["close"], 73)
        historical = desk.project(self.book, at=when("17:03"))["research"]
        self.assertEqual(historical["observation_inputs"]["AAA"][FIRST]["post"]["close"], 71)

    def test_local_reception_controls_visibility_and_separate_closes(self):
        from trading_system.runtime.after_hours import after_close

        bar = self.feed.price("AAA", FIRST, when("17:02"))
        self.feed.put(dict(packet(70), upstream_at=when("17:02"), available_at=when("18:07")))
        self.assertEqual(after_close(self.feed, bar, when("18:06")), {})
        post = after_close(self.feed, bar, when("18:07"))["post_close"]
        self.assertEqual(post["available_at"], when("18:07"))
        self.assertEqual(post["evidence"]["upstream_at"], when("17:02"))
        self.assertEqual(post["evidence"]["transport_at"], when("18:07"))
        legacy = dict(bar, post_bps=7.0, post_at=when("18:08"))
        self.assertEqual(after_close(self.feed, legacy, when("18:07"))["post_close"], post)
        self.assertEqual(
            after_close(self.feed, legacy, when("18:08"))["post_close"]["reason"], "POST_CONFLICT"
        )
        with patch("trading_system.runtime.restrictions.window_interrupted", return_value=True):
            self.assertEqual(
                after_close(self.feed, bar, when("18:07"))["post_close"]["reason"], "POST_INTERRUPTED"
            )

    def test_batch_timestamp_preserves_distinct_originals_and_source_corrections(self):
        path = self.home / "slice.jsonl"
        a, b = packet(70), packet(71)
        path.write_bytes(b"".join(canonical(v) + b"\n" for v in (a, a, b)))
        self.feed.load(path, received=when("17:02"))
        self.assertEqual(self.feed.load(path, received=when("17:02")), 0)
        from trading_system.runtime.research_market import _checks

        def decision(t):
            observed, evidence = self.view(t)
            rule = dict(metric="after_hours_bps", unit="bps", op="gt", threshold=300)
            stock = dict(symbol="AAA", as_of=when("12:58"), detail=dict(invalidations=[rule]))
            (result,) = _checks(stock, [observed], [])
            return evidence, result

        gap, none = decision("17:02")
        self.assertEqual(gap["post_gap"], "POST_CONFLICT")
        self.assertEqual(none["state"], "unknown")
        self.assertFalse(none["request_reassessment"])
        fix1 = packet(72, issued="17:03", received="17:06")
        fix2 = packet(73, issued="17:04", received="17:06")
        path.write_bytes(b"".join(canonical(v) + b"\n" for v in (fix2, fix1)))
        self.feed.load(path, received=when("17:06"))
        self.assertEqual(decision("17:05:59")[1], none)
        inputs, triggered = decision("17:06")
        self.assertEqual(inputs["post"]["close"], 73)
        self.assertTrue(triggered["request_reassessment"])
        self.assertAlmostEqual(triggered["value"], 10000 * log(73 / self.base))
        self.assertEqual(instant(triggered["available_at"]), instant(when("17:06")))
        self.assertEqual(triggered["evidence_refs"], [inputs["snapshot_ref"]])
        self.assertEqual(
            self.book.conn.execute("SELECT COUNT(*) FROM inputs WHERE kind='post'").fetchone()[0], 4
        )
