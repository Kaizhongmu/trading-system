"""纯字段和存储约束。使用契约字节探测版本链，不构造新闻、证券、票据或评分记录。"""

import json
from pathlib import Path
import sqlite3
import unittest

from trading_system.core import canonical, digest, instant
from trading_system.events import (
    EventKey, EventLedger, _claim_time, _origin_clock, _point_receipt, _sources,
    direction_group, disagreements, point_subject, probe_cases, verify_point,
)
from trading_system.intake import EvidenceIndex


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


class PointEvidence(unittest.TestCase):
    """仅核字段、字节和时钟。以契约文件作不透明标识，不产生候选或审批。"""

    def setUp(self):
        contracts = Path(__file__).resolve().parents[2] / "contracts"
        env = digest((contracts / "communicate" / "envelope.schema.json").read_bytes())
        article = digest((contracts / "news" / "article.schema.json").read_bytes())
        self.pins = dict(envelope_hash=env, snapshot_hash=article)
        self.times = [f"2000-01-01T00:00:0{i}Z" for i in range(7)]
        t = self.times
        self.fields = dict(first_seen_at=t[1], available_at=t[4], facts=["x"],
                           attributed_opinions=[dict(speaker="s", opinion="y")])
        self.proof = dict(self.pins, observed_at=t[3], claim_hash=digest(canonical(["fact", "x"])))
        # 只对字段名的字典计算绑定摘要，无任何业务取值。
        schema = json.loads((contracts / "news" / "event.schema.json").read_bytes())
        self.keys = {key: key for key in schema["required"]}

    def test_distinguish_proposal_and_instrument(self):
        original = point_subject(self.keys)
        for key in ("event_id", "instrument_id", "revision", "prior_revision_ref", "article_refs",
                    "source_document_id", "first_known_at", "first_published_at", "event_type",
                    "list_version", "point_in_time_evidence_ref"):
            self.assertNotEqual(original, point_subject({**self.keys, key: "other"}))

    def test_exact_point_bytes_and_scope(self):
        doc = dict(point_in_time_evidence_ref="p", subject_digest=point_subject(self.keys),
                   sources={"a": self.proof}, verified_at=self.times[5])
        raw = canonical(doc)
        pins = {"p": (raw, digest(raw))}
        args = "p", doc["subject_digest"], ("a",)
        frozen = instant(self.times[5])
        self.assertEqual(_point_receipt(*args, pins, frozen), (doc["sources"], frozen))
        with self.assertRaisesRegex(ValueError, "POINT_FREEZE"):
            _point_receipt(*args, pins, instant(self.times[6]))
        title = dict(self.proof, observed_at=self.fields["first_seen_at"])
        changed = canonical(dict(doc, sources={"a": title}))
        for other in (None, {}, [], {"p": raw}, {"p": (raw + b" ", digest(raw))},
                      {"other": (raw, digest(raw))}, {"p": (changed, digest(raw))}):
            with self.assertRaisesRegex(ValueError, "POINT_RECEIPT"):
                _point_receipt(*args, other, frozen)
        for ref, subject, refs in (("q", args[1], ("a",)), ("p", "other", ("a",)),
                                   ("p", args[1], ("b",)), ("p", args[1], ("a", "b")),
                                   ("p", args[1], ("a", "a"))):
            with self.assertRaisesRegex(ValueError, "POINT_SUBJECT|POINT_SOURCES"):
                _point_receipt(ref, subject, refs, {ref: pins["p"]}, frozen)

    def test_exact_version_and_trigger(self):
        verified = instant(self.times[5])

        def observed(proof, fields):
            return _claim_time(proof, fields, self.pins, verified)

        for key in self.pins:
            with self.assertRaisesRegex(ValueError, "POINT_SOURCE"):
                observed({**self.proof, key: "other"}, self.fields)
        with self.assertRaisesRegex(ValueError, "POINT_CLAIM"):
            observed(self.proof, dict(self.fields, facts=[]))
        named = self.fields["attributed_opinions"][0]
        opinion = dict(self.proof, claim_hash=digest(canonical(["opinion", named])))
        self.assertEqual(observed(opinion, self.fields), instant(self.times[3]))
        for key in ("speaker", "opinion"):
            changed = dict(self.fields, attributed_opinions=[{**named, key: "other"}])
            with self.assertRaisesRegex(ValueError, "POINT_CLAIM"):
                observed(opinion, changed)

    def test_title_and_registration_times_do_not_prove_trigger(self):
        t = self.times
        observed = _claim_time(self.proof, self.fields, self.pins, instant(t[5]))
        self.assertEqual(observed, instant(t[3]))
        later = [instant(t[4]), observed]
        _origin_clock(t[3], None, later, instant(t[5]))
        for guessed in (t[1], t[4], t[5]):
            with self.assertRaisesRegex(ValueError, "首次可知"):
                _origin_clock(guessed, None, later, instant(t[5]))
        for observed_at, verified in ((t[0], t[5]), (t[5], t[5]), (t[3], t[3])):
            with self.assertRaisesRegex(ValueError, "POINT_CLOCK"):
                _claim_time(dict(self.proof, observed_at=observed_at), self.fields,
                            self.pins, instant(verified))

    def test_correction_does_not_restart_clock(self):
        t = self.times
        evidence = [instant(t[3])]
        _origin_clock(t[1], t[3], evidence, instant(t[5]))
        for known, revised in ((t[4], t[3]), (t[1], t[2]), (t[1], t[6])):
            with self.assertRaisesRegex(ValueError, "修订时刻"):
                _origin_clock(known, revised, evidence, instant(t[5]))

    def test_missing_independent_receipt_stops_consumer(self):
        at = self.times[5]
        index = EvidenceIndex([], cutoff=at, frozen_at=at, verified_bodies=(),
                              conflicts=(), authorized_sources=())
        keys = dict(self.keys, article_refs=["a"], primary_evidence_ref="a", first_published_at=at)
        for points in (None, {}):
            with self.assertRaisesRegex(ValueError, "POINT_RECEIPT"):
                verify_point(keys, articles=index, as_of=at, points=points)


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
