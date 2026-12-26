"""The review time of a stale item cannot mask another first-known event."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase

from trading_system.core import instant
from trading_system.realtime import _new_event
from trading_system.runtime.book import Book
from trading_system.runtime.inputs import Feed
from trading_system.runtime.feature_producer import _updates

if __package__:
    from .test_research_runtime import CAL, SETTINGS, article, checked, clock, company, event, ref
else:
    from test_research_runtime import CAL, SETTINGS, article, checked, clock, company, event, ref


def at(n):
    return clock(f"12:{n:02d}")


def source(key, known):
    return article(
        article_id=key,
        title=key,
        source_url="https://example.invalid/" + key,
        locator="locator-" + key,
        body_sha256=ref("body-" + key),
        published_at=at(known - 3),
        first_seen_at=at(known - 2),
        body_seen_at=at(known - 1),
        first_knowable_at=at(known),
        available_at=at(known + 1),
    )


class Overlap(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        b = Book(Path(temp.name).resolve() / "fixture", "fixture")
        self.addCleanup(b.close)
        self.engine = SimpleNamespace(calendar=CAL, feed=Feed(b))
        first = source("company", 4)
        self.record(first)
        self.record(company([first], available_at=at(9), quarters=[]))

    def record(self, item):
        for row in checked(item):
            self.engine.feed.put(
                dict(fixture=True, kind="news", record=row, available_at=row["available_at"])
            )

    def major(self, key, known, approved):
        a = source(key, known)
        self.record(a)
        material = event(
            [a],
            document_id="doc-" + key,
            window_ref="window-" + key,
            major=True,
            available_at=at(approved),
        )
        for r in material["ballots"]:
            r.update(
                intensity=0.8, at=at(approved - 1), isolation=key + r["isolation"], judge=key + r["judge"]
            )
        self.record(material)

    def check_slot(self, n, expected):
        start, end = instant(clock("09:30")), instant(at(n))
        flags, refs = _updates(self.engine, SETTINGS, start, end)
        self.assertEqual(sorted(x[1] for x in refs.values()), [at(t) for t in expected])
        self.assertEqual(len(flags), len(expected))
        self.assertEqual(
            _new_event(flags, refs, opening=start, end=end, minutes=2, threshold=0.8), bool(expected)
        )

    def test_first_known_window_survives_late_review(self):
        self.major("new", 12, 16)
        self.major("older", 5, 18)
        self.check_slot(16, [])
        self.check_slot(18, [12])
        self.check_slot(20, [12])
        self.check_slot(22, [])

    def test_multiple_valid_events_and_expiry(self):
        self.major("one", 12, 16)
        self.major("two", 15, 19)
        self.check_slot(18, [12])
        self.check_slot(20, [12, 15])
        self.check_slot(22, [15])
        self.check_slot(26, [])
