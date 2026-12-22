"""Opaque field, clock and identity boundaries. No article, event or approval fixtures."""
import unittest

from trading_system.archive_review import Scope, _originals, review_pass
from trading_system.core import digest
from trading_system.delivery import _invalidation_scope, _point_pins
from trading_system.intake import (EvidenceIndex, _registered_state, _revision, check_original,
                                   complete_article, invalidation_sources, usable_claims)
from trading_system.observations import _invalidation


class IntakeFields(unittest.TestCase):
    def setUp(self):
        self.t = [f"2000-01-01T12:00:0{i}Z" for i in range(8)]
        t = self.t
        self.fields = dict(article_id="k", revision=1, title="t", publisher="p",
                           source_record_ref="r", channel="c", published_at=t[0],
                           first_seen_at=t[1], available_at=t[2], summary=None,
                           facts=[], attributed_opinions=[], coverage="complete", missing_fields=[])
        self.envelope = dict(consumer="agent3", producer="skill1", message_type="news.article",
                        run_id="r", message_id="r/k@1", versions={"data": "k@1"},
                        payload_ref="records/k@1.json", snapshot_hash="x", status="READY",
                        is_backfill=False, is_shadow=False, approval_ref=None, review_ref=None,
                        missing_fields=[], as_of=t[3], ingested_at=t[2], generated_at=t[4],
                        available_at=t[5], effective_from=t[6], valid_until=t[7])
        self.args = dict(expected_ref=self.envelope["payload_ref"], route="agent3", cutoff=t[3],
                         frozen_at=t[6], snapshot_hash="x")

    def test_generated_after_cutoff_but_never_before_known_input(self):
        t = self.t
        check_original(self.envelope, self.fields, **self.args)
        check_original(dict(self.envelope, ingested_at=t[4]), self.fields, **self.args)
        for delta in (dict(generated_at=t[2]), dict(ingested_at=t[1]),
                      dict(ingested_at=t[5]), dict(as_of=t[4]), dict(available_at=t[3]),
                      dict(effective_from=t[5], valid_until=t[6]), dict(valid_until=t[6]),
                      dict(message_id="r/k@2"), dict(snapshot_hash="y"), dict(missing_fields=["m"])):
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                check_original(dict(self.envelope, **delta), self.fields, **self.args)
        with self.assertRaisesRegex(ValueError, "FUTURE_PUBLICATION"):
            check_original(self.envelope, dict(self.fields, published_at=t[2]), **self.args)

    def test_partial_retained_unchanged_but_cannot_underpin_direction(self):
        missing = ["x"]
        fields = dict(self.fields, coverage="partial", missing_fields=missing)
        partial = dict(self.envelope, status="PARTIAL", missing_fields=missing)
        check_original(partial, fields, **self.args)
        with self.assertRaisesRegex(ValueError, "INCOMPLETE_READY"):
            check_original(dict(partial, status="READY"), fields, **self.args)
        tokens = dict(time_precision="exact", published_at=self.t[0], evidence_level="body",
                      duplicate_of=None, admission="evidence")
        for env, row in ((partial, fields), (dict(self.envelope, status="PARTIAL"), self.fields),
                         (dict(self.envelope, status="REVIEW_REQUIRED"), self.fields),
                         (self.envelope, fields), (partial, self.fields)):
            complete = complete_article(env, row)
            self.assertFalse(complete)
            self.assertEqual(_registered_state(tokens, complete=complete, verified=True,
                                               conflict=False), "pending")
        self.assertEqual(tokens["admission"], "evidence")
        for verified, conflict in ((False, False), (True, True), (False, True)):
            self.assertEqual(_registered_state(tokens, complete=True, verified=verified,
                                               conflict=conflict), "pending")
        self.assertEqual(_registered_state(tokens, complete=True, verified=True,
                                           conflict=False), "evidence")
        tokens["evidence_level"] = "headline"
        self.assertEqual(_registered_state(tokens, complete=False, verified=True,
                                           conflict=False), "lead")

    def test_blank_claims_are_not_missing_values(self):
        self.assertTrue(usable_claims(self.fields))
        for delta in (dict(summary="  "), dict(facts=["k", "\t"]),
                      dict(attributed_opinions=[dict(speaker=" ", opinion="o")]),
                      dict(attributed_opinions=[dict(speaker="s", opinion="\n")])):
            with self.assertRaisesRegex(ValueError, "BLANK_CLAIM"):
                check_original(self.envelope, dict(self.fields, **delta), **self.args)

    def test_revision_keeps_first_sighting_even_with_equivalent_offsets(self):
        row = dict(self.fields, revision=2, first_seen_at="2000-01-01T07:00:01-05:00",
                   available_at=self.t[3])
        _revision(self.fields, None)
        _revision(row, self.fields)
        for delta in (dict(first_seen_at=self.t[0]), dict(first_seen_at=self.t[2]),
                      dict(available_at=self.t[2]), dict(publisher="q"), dict(revision=3)):
            with self.assertRaisesRegex(ValueError, "REVISION_CHAIN"):
                _revision(dict(row, **delta), self.fields)
        with self.assertRaisesRegex(ValueError, "PREDECESSOR_REQUIRED"):
            _revision(row, None)

    def test_immutable_history_and_freeze(self):
        def index(at):
            return EvidenceIndex((), cutoff=self.t[2], frozen_at=at, verified_bodies=(),
                                 conflicts=(), authorized_sources=())
        i = index(self.t[3])
        self.assertIsInstance(i.history(self.t[2]), frozenset)
        self.assertNotEqual(i.fingerprint(self.t[2]), index(self.t[4]).fingerprint(self.t[2]))
        for fn in (i.history, i.fingerprint):
            with self.assertRaisesRegex(ValueError, "INDEX_CUTOFF"):
                fn(self.t[3])
        for entries in (i._registrations, i._payloads):
            with self.assertRaises(TypeError):
                entries["k"] = None


class MixedReferences(unittest.TestCase):
    def setUp(self):
        self.end = "2000-01-01T00:00:00Z"
        self.later = "2000-01-01T00:00:01Z"
        self.external = {"@": self.end}
        self.history = {"old", "current", "lead"}
        self.args = dict(all_articles=self.history, snapshots={"snapshot"},
                         external=self.external, as_of=self.end)

    def test_resolve_by_category_not_spelling_or_presence_on_page(self):
        rows = [dict(evidence_refs=["@", "snapshot", "current"])]
        self.assertEqual(invalidation_sources(rows, **self.args), {"current"})
        self.assertEqual(invalidation_sources([], **self.args), set())
        for name, changes in (("unknown", {}), (" ", {}), ("old", {"snapshots": {"old"}}),
                              ("lead", {"external": {"lead": self.end}}),
                              ("snapshot", {"external": {"snapshot": self.end}}),
                              ("@", {"external": {"@": self.later}})):
            with self.assertRaisesRegex(ValueError, "INVALIDATION"):
                invalidation_sources([dict(evidence_refs=[name])], **{**self.args, **changes})

    def test_delivery_rejects_unlisted_lead_and_old_version_even_if_hidden(self):
        def verify(ref):
            row = dict(as_of=self.end, observations=[], instrument_id="i",
                       invalidation_checks=[dict(evidence_refs=[ref])])
            _invalidation_scope(row, history=self.history, eligible={"current"},
                                other_evidence={"i": self.external})
        verify("current")
        verify("@")
        for ref in ("lead", "old", "elsewhere"):
            with self.assertRaisesRegex(ValueError, "INVALIDATION"):
                verify(ref)

    def test_non_news_timing_and_absent_article_register(self):
        articles = EvidenceIndex([], cutoff=self.end, frozen_at=self.end, verified_bodies=(),
                                 conflicts=(), authorized_sources=())
        checks = [dict(evidence_refs=["@"])]
        args = dict(articles=articles, snapshots=set(), external=self.external,
                    as_of=self.end, frozen_at=self.end, evidence_ready=self.external)
        _invalidation(checks, **args)
        with self.assertRaisesRegex(ValueError, "ARTICLE_INDEX"):
            _invalidation(checks, **dict(args, articles=None))
        with self.assertRaisesRegex(ValueError, "EVIDENCE_CLOCK"):
            _invalidation(checks, **dict(args, evidence_ready={"@": self.later}))
        _invalidation([], **dict(args, articles=None))

    def test_independent_point_pins_are_checked_and_bound(self):
        raw = b"q"
        self.assertEqual(_point_pins({"p": (raw, digest(raw))}), {"p": digest(raw)})
        for bad in ({"p": (raw + b" ", digest(raw))}, {" ": (raw, digest(raw))},
                    {"p": None}, {"p": (raw,)}):
            with self.assertRaisesRegex(ValueError, "POINT_RECEIPT"):
                _point_pins(bad)


class ArchiveBoundaries(unittest.TestCase):
    def test_no_unpinned_or_rerouted_work(self):
        t = "2000-01-01T00:00:00Z"
        key = Scope(digest(b"r"), "r", "qa", t, t, digest(b"e"), digest(b"p"))
        _originals(key, b"e", b"p")
        for env, payload in ((b"e ", b"p"), (b"e", b"p "), (b"p", b"e")):
            with self.assertRaisesRegex(ValueError, "ARCHIVE_BYTES"):
                _originals(key, env, payload)
        for delta in (dict(batch_hash=""), dict(route="agent3"), dict(expected_ref=" ")):
            with self.assertRaisesRegex(ValueError, "ARCHIVE"):
                _originals(key._replace(**delta), b"e", b"p")

    def test_empty_index_does_not_succeed(self):
        with self.assertRaisesRegex(ValueError, "EMPTY_REVIEW"):
            with review_pass([]):
                self.fail()
