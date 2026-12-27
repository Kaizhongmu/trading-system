"""Anonymous research lead lookup. No live sources or service."""
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest import TestCase
from unittest.mock import patch

from test_briefs import readings, report, write
from test_research_runtime import clock, SETTINGS
from trading_system.core import instant
from trading_system.runtime import brief_build, brief_material, briefs
from trading_system.runtime.book import Book
from trading_system.runtime.inputs import Feed
from trading_system.runtime.research_evidence import ref
from trading_system.runtime.research_sources import _lead


def lead(n):
    return _lead(
        "Origin " + str(n),
        "Sample " + str(n),
        f"https://example{n}.org/news",
        "Issuer IR",
        clock("13:01"),
        clock("13:02"),
    )


def put(book, row, when="13:03"):
    Feed(book).put(dict(kind="news", fixture=True, record=row, available_at=clock(when)))


class BriefLookup(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.book = Book(self.root / "fixture", "fixture")
        self.addCleanup(self.book.close)
        self.a, self.b = lead(1), lead(2)
        self.ka, self.kb = ref(self.a), ref(self.b)
        put(self.book, self.a)
        put(self.book, self.b, "13:04")
        put(self.book, self.a, "13:05")

    def test_one_read_first_transport_and_input_order(self):
        before = self.book.verify()
        calls = []
        self.book.conn.set_trace_callback(calls.append)
        try:
            got = brief_material.sources(self.book, iter([self.kb, self.ka, self.kb]), clock("13:05"))
        finally:
            self.book.conn.set_trace_callback(None)
        self.assertEqual(len([cmd for cmd in calls if "FROM inputs" in cmd]), 1)
        self.assertEqual(list(got), [self.kb, self.ka])
        self.assertEqual(got[self.ka][0], self.a)
        self.assertEqual(instant(got[self.ka][1]), instant(clock("13:03")))
        self.assertEqual(instant(got[self.kb][1]), instant(clock("13:04")))
        self.assertEqual(got[self.ka], brief_material.source(self.book, self.ka, clock("13:05")))
        self.assertEqual(before, self.book.verify())

    def test_future_missing_and_untrusted_origin_fail_the_batch(self):
        for key, when, error in [
            (self.kb, "13:03", "SOURCE_NOT_VISIBLE"),
            ("0" * 64, "13:05", "SOURCE_NOT_VISIBLE"),
            ("BAD", "13:05", "SOURCE_REF"),
            (None, "13:05", "SOURCE_REF"),
        ]:
            with self.assertRaisesRegex(ValueError, error):
                brief_material.sources(self.book, [self.ka, key], clock(when))
        for change in [
            dict(archive_only=True),
            dict(is_backfill=True),
            dict(kind="event"),
            dict(channel="other"),
        ]:
            bad = dict(self.b, **change)
            put(self.book, bad)
            with self.assertRaisesRegex(ValueError, "SOURCE_ORIGIN"):
                brief_material.sources(self.book, [self.ka, ref(bad)], clock("13:05"))
        self.assertEqual(brief_material.sources(self.book, [], clock("13:03")), {})

    def test_no_shared_state_across_reads_and_books(self):
        first = brief_material.sources(self.book, [self.ka], clock("13:05"))
        first[self.ka][0]["title"] = "untrusted"
        self.assertEqual(brief_material.source(self.book, self.ka, clock("13:03"))[0], self.a)
        empty = Book(self.root / "empty", "fixture")
        self.addCleanup(empty.close)
        with self.assertRaisesRegex(ValueError, "SOURCE_NOT_VISIBLE"):
            brief_material.sources(empty, [self.ka], clock("13:05"))
        put(empty, self.a, "13:04")
        self.assertEqual(
            instant(brief_material.source(empty, self.ka, clock("13:05"))[1]), instant(clock("13:04"))
        )

    def test_snapshot_preserves_caller_transaction_and_closes_owned_transaction_on_error(self):
        new = lead(3)
        with self.book.transaction():
            put(self.book, new)
            self.assertEqual(brief_material.source(self.book, ref(new), clock("13:03"))[0], new)
            with self.assertRaisesRegex(ValueError, "SOURCE_NOT_VISIBLE"):
                brief_material.sources(self.book, [self.kb], clock("13:03"))
            self.assertTrue(self.book.conn.in_transaction)
        self.assertEqual(brief_material.source(self.book, ref(new), clock("13:03"))[0], new)
        with patch.object(Feed, "envelopes", side_effect=ValueError("BAD_RECEIPT")):
            with self.assertRaisesRegex(ValueError, "BAD_RECEIPT"):
                brief_material.sources(self.book, [self.ka], clock("13:05"))
        self.assertFalse(self.book.conn.in_transaction)


def benchmark():
    """One fixture Agent 1 packet. Fresh reader for cold, repeated call for warm."""
    with TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        path = root / "fixture"
        book = Book(path, "fixture")
        try:
            book.select(clock("13:00"), **SETTINGS)
            keys = []
            with book.transaction():
                for n in range(1000):
                    row = lead(n)
                    put(book, row)
                    if n >= 988:
                        keys.append(ref(row))
            body = report("agent1")
            body["readings"] = readings(len(keys))
            body["trend"][0]["sources"] = list(range(len(keys)))
            packet = dict(
                mode="fixture",
                symbol="UNIT",
                role="agent1",
                research=body,
                lead_refs=keys,
                findings=["synthetic"] * len(keys),
            )
            file = write(root / "brief.json", packet)
            sent = briefs.submit(book, "agent1", file, clock=lambda: clock("13:04"))
            draft = book.read("research_draft", sent["drafts"][0])
            for i, key in enumerate(keys):
                raw = f"<html><body>Sample original {i}</body></html>".encode()
                brief_material.acquire(
                    book,
                    key,
                    path=write(root / "source.htm", raw),
                    clock=lambda: clock("13:05"),
                    published_at=clock("13:01"),
                )
        finally:
            book.close()
        cold, warm, packets = [], [], set()
        for _ in range(5):
            book = Book(path, "fixture", readonly=True)
            try:
                for times in (cold, warm):
                    start = perf_counter()
                    got = brief_build.assemble(book, draft, clock("13:07"))
                    times.append((perf_counter() - start) * 1000)
                    packets.add(ref(got))
            finally:
                book.close()
        assert len(packets) == 1 and len(got["materials"]) == len(keys)
        print("assemble ms", median(cold), median(warm), "packet", packets.pop())


if __name__ == "__main__":
    benchmark()
