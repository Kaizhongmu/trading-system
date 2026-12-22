"""纯字段和存储约束。使用契约字节探测版本链，不构造新闻、证券、票据或评分记录。"""

import json
from pathlib import Path
import sqlite3
import unittest

from trading_system.core import digest, instant
from trading_system.events import (
    EventKey, EventLedger, _sources, direction_group, disagreements, probe_cases,
)


class Rules(unittest.TestCase):
    def test_neutral_inclusive(self):
        for direction in (-0.05, 0, 0.05):
            self.assertEqual(direction_group(direction), "neutral")
        self.assertEqual(direction_group(-0.05001), "negative")
        self.assertEqual(direction_group(0.05001), "positive")
        for value in (-1.001, 1.001, float("nan"), None, False):
            with self.assertRaises(ValueError):
                direction_group(value)

    def test_spread_boundary(self):
        self.assertEqual(disagreements(0.6, 0.3, False), ((), ("direction", "intensity")))
        self.assertEqual(disagreements(0, 0, True), (("same_tier_conflict",), ()))
        self.assertEqual(disagreements(0.60001, 0.3, False), (("direction",), ("intensity",)))
        self.assertEqual(disagreements(0.6, 0.30001, False), (("intensity",), ("direction",)))
        self.assertEqual(disagreements(2, 1, False), (("direction", "intensity"), ()))

    def test_invalid_spreads(self):
        for width in (-1, True, None, "", float("nan"), float("inf"), 2.01):
            with self.assertRaises(ValueError):
                disagreements(width, 0, False)
            with self.assertRaises(ValueError):
                disagreements(0, width, False)
        with self.assertRaises(ValueError):
            disagreements(0, 0, None)

    def test_incomplete_identity(self):
        for blank in (None, "", " "):
            with self.assertRaises(ValueError):
                EventKey("company_id", "earnings", blank, "source_document_id").ids()
        with self.assertRaises(ValueError):
            probe_cases("", "")

    def test_reject_unverified_sources(self):
        with self.assertRaises(ValueError):
            _sources({}, {}, None)

    def test_identity_axes(self):
        schema = ("company_id", "earnings", "first_public_window_ref", "source_document_id")
        base = EventKey(*schema).ids()
        self.assertEqual(EventKey(*schema).ids(), base)
        for index, change in enumerate(("company", "guidance", "window", "document")):
            fields = list(schema)
            fields[index] = change
            parent, child = EventKey(*fields).ids()
            self.assertEqual(parent == base[0], index == 1)
            self.assertNotEqual(child, base[1])


class RevisionStorage(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        self.book = EventLedger(db)
        contracts = Path(__file__).resolve().parents[2] / "contracts" / "news"
        self.old = (contracts / "event.schema.json").read_bytes()
        self.new = (contracts / "article.schema.json").read_bytes()
        self.key = (digest(self.old), digest(self.new))
        # 时钟仅用于校验排序，跨越 ET 回拨的两个绝对时点。
        self.early = instant("2025-11-02T01:30:00-04:00").isoformat()
        self.late = instant("2025-11-02T01:30:00-05:00").isoformat()
        self.one = (1, None, self.old, self.early, self.old)
        self.two = (2, digest(self.old), self.old, self.late, self.new)

    def test_order_and_visibility(self):
        with self.assertRaises(ValueError):
            self.book._append(*self.key, *self.two)
        self.assertTrue(self.book._append(*self.key, *self.one))
        self.assertFalse(self.book._append(*self.key, *self.one))
        self.assertTrue(self.book._append(*self.key, *self.two))
        self.assertIsNone(self.book.at(*self.key, "2025-11-02T05:29:59Z"))
        self.assertEqual(self.book.at(*self.key, self.early), json.loads(self.old))
        self.assertEqual(self.book.at(*self.key, self.late), json.loads(self.new))
        self.assertIsNone(self.book.at(*reversed(self.key), self.late))
        with self.assertRaises(ValueError):
            self.book._append(*self.key, *self.one)

    def test_reject_without_rewriting(self):
        self.book._append(*self.key, *self.one)
        for index, change in ((0, 3), (1, digest(self.new)), (2, self.new), (3, self.early), (3, None)):
            altered = list(self.two)
            altered[index] = change
            with self.assertRaises(ValueError):
                self.book._append(*self.key, *altered)
        with self.assertRaises(ValueError):
            self.book._append(*self.key, *self.one[:-1], self.new)
        self.assertEqual(self.book.at(*self.key, self.late), json.loads(self.old))

    def test_no_clock_no_replay(self):
        self.book._append(*self.key, 1, None, self.old, None, self.old)
        self.assertIsNone(self.book.at(*self.key, self.late))

    def test_separate_chains(self):
        first, second = self.key, (self.key[0], digest(self.old + self.new))
        self.book._append(*first, *self.one)
        self.book._append(*second, *self.one)
        self.book._append(*first, *self.two)
        self.assertEqual(self.book.at(*first, self.late), json.loads(self.new))
        self.assertEqual(self.book.at(*second, self.late), json.loads(self.old))

    def test_reject_non_event(self):
        with self.assertRaises(ValueError):
            self.book.append(None, json.loads(self.old), articles={}, ballots={}, session={}, as_of=self.early)
        self.assertEqual(self.book.db.execute("SELECT count(*) FROM event_revisions").fetchone()[0], 0)
