"""Compare disjoint field projections only. No article, message or signature."""
from dataclasses import replace
from typing import NamedTuple
import unittest

from trading_system.core import instant
from trading_system.draft_fields import Metadata, _fields, _material, _metadata, _timing
from trading_system.editorial_review import Body

if __package__:
    from .test_editorial import REQ, SOURCE, T
else:
    from test_editorial import REQ, SOURCE, T


class _ReviewTime(NamedTuple):
    reviewed_at: str


class DraftFields(unittest.TestCase):
    def test_exact_source_receipt_actual_channel_and_publication_precision(self):
        row = dict(source_record_ref="private", publisher="p", channel="web", title="h",
                   time_precision="exact", published_at="2000-01-01T07:00:00-05:00",
                   evidence_level="body")
        self.assertEqual(_material(row, SOURCE), ())
        for name, value in (("source_record_ref", "other"), ("publisher", "P"),
                            ("channel", "apple_news"), ("title", "h "), ("published_at", T[1]),
                            ("time_precision", "unknown"), ("evidence_level", "lead")):
            with self.subTest(name=name):
                self.assertEqual(_material(dict(row, **{name: value}), SOURCE), (name,))
        for precision in ("unknown", "approximate"):
            source = replace(SOURCE, time_precision=precision, published_at=None)
            pending = dict(row, time_precision=precision, published_at=None)
            self.assertEqual(_material(pending, source), ())
            self.assertEqual(_material(row, source), ("time_precision", "published_at"))
            self.assertEqual(_material(pending, SOURCE), ("time_precision", "published_at"))

    def test_relation_requires_the_group_actor_and_action_in_their_original_roles(self):
        meta = Metadata(T[1], T[6], None, "x", "media", None, ("g", "k", "a"),
                        "pending", "partial", ("x", "y"))
        rel = dict(group_ref="g", actor_ref="k", action_ref="a")
        row = dict(first_seen_at="2000-01-01T07:00:01-05:00", available_at=T[6],
                   source_url=None, published_text="x", credibility="media", duplicate_of=None,
                   admission="pending", coverage="partial", missing_fields=["x", "y"])
        self.assertEqual(_metadata(row, meta), ("pending_relation",))
        related = dict(row, pending_relation=rel)
        self.assertEqual(_metadata(related, meta), ())
        for key in rel:
            changed = dict(rel, **{key: "other"})
            self.assertEqual(_metadata(dict(row, pending_relation=changed), meta), ("pending_relation",))
        swapped = dict(rel, actor_ref="a", action_ref="k")
        self.assertEqual(_metadata(dict(row, pending_relation=swapped), meta), ("pending_relation",))
        duplicate = replace(meta, pending_relation=None, duplicate_of="d")
        self.assertEqual(_metadata(dict(row, duplicate_of="d"), duplicate), ())
        self.assertEqual(_metadata(related, duplicate), ("duplicate_of", "pending_relation"))
        for name, value in (("first_seen_at", T[2]), ("available_at", T[7]),
                            ("source_url", "urn:x"), ("published_text", None),
                            ("credibility", "official"), ("admission", "evidence"),
                            ("coverage", "complete"), ("missing_fields", ["y", "x"])):
            with self.subTest(name=name):
                self.assertEqual(_metadata(dict(related, **{name: value}), meta), (name,))

    def test_translation_exemption_and_unrequested_body_stay_local_to_one_request(self):
        exempt = replace(REQ, fields=("domains",), title_exemption_ref="x")
        values = dict(domains=("d",))
        row = dict(translated_title=None, domains=["d"], summary=None, facts=[],
                   attributed_opinions=[], claim_type="unverified")
        self.assertEqual(_fields(row, exempt, values), ())
        self.assertEqual(_fields(dict(row, translated_title="z"), exempt, values), ("translated_title",))
        regular = replace(REQ, fields=("translated_title", "domains"))
        translated = dict(values, translated_title="z")
        self.assertEqual(_fields(row, regular, translated), ("translated_title",))
        for request, actual in ((exempt, translated), (regular, values),
                                (regular, dict(translated, body=Body("s", ("f",), ())))):
            with self.assertRaisesRegex(ValueError, "^DRAFT_FIELDS$"):
                _fields(row, request, actual)
        extra = dict(row, translated_title="z", summary="s", facts=["f"], claim_type="mixed",
                     attributed_opinions=[dict(speaker="a", opinion="u")])
        self.assertEqual(_fields(extra, regular, translated),
                         ("summary", "facts", "attributed_opinions", "claim_type"))

    def test_facts_domains_and_speaker_opinion_pairs_are_ordered_and_exact(self):
        values = dict(translated_title="z", domains=("d", "e"),
                      body=Body("s", ("f", "g"), (("a", "u"), ("b", "v"))))
        pairs = [dict(speaker="a", opinion="u"), dict(speaker="b", opinion="v")]
        row = dict(translated_title="z", domains=["d", "e"], summary="s", facts=["f", "g"],
                   attributed_opinions=pairs, claim_type="mixed")
        self.assertEqual(_fields(row, REQ, values), ())
        swapped = [dict(speaker="a", opinion="v"), dict(speaker="b", opinion="u")]
        for name, value in (("domains", ["e", "d"]), ("summary", "S"), ("facts", ["g", "f"]),
                            ("facts", ["f", "f", "g"]), ("claim_type", "opinion"),
                            ("attributed_opinions", swapped), ("attributed_opinions", pairs[::-1])):
            with self.subTest(name=name):
                self.assertEqual(_fields(dict(row, **{name: value}), REQ, values), (name,))

    def test_only_a_revision_can_retain_an_earlier_sighting_and_never_a_later_one(self):
        limits = (instant(T[4]), instant(T[6]), instant(T[6]))
        row = dict(revision=1, first_seen_at="2000-01-01T07:00:01-05:00", available_at=T[6])
        reviews = (_ReviewTime(T[6]),)
        self.assertIsNone(_timing(row, SOURCE, reviews, *limits))
        later = replace(SOURCE, first_seen_at=T[3], available_at=T[4])
        self.assertEqual(_timing(row, later, reviews, *limits), "FIRST_SEEN")
        self.assertIsNone(_timing(dict(row, revision=2), later, reviews, *limits))
        for revision in (1, 2):
            changed = dict(row, revision=revision, first_seen_at=T[2])
            self.assertEqual(_timing(changed, SOURCE, reviews, *limits), "FIRST_SEEN")

    def test_content_cutoff_review_and_registration_times_are_separate(self):
        row = dict(revision=1, first_seen_at=T[1], available_at=T[6])
        times = tuple(map(instant, T))
        reviews = (_ReviewTime(T[5]), _ReviewTime("2000-01-01T07:00:06-05:00"))
        self.assertIsNone(_timing(row, SOURCE, reviews, times[2], times[6], times[6]))
        for content, registration, checked, reason in ((1, 6, 6, "LATE_SOURCE"),
                                                        (2, 5, 6, "LATE_DRAFT"),
                                                        (2, 6, 5, "UNCHECKED_VERSION")):
            self.assertEqual(_timing(row, SOURCE, reviews, times[content], times[registration],
                                     times[checked]), reason)
        for proof in (reviews, reviews[::-1]):
            self.assertEqual(_timing(dict(row, available_at=T[5]), SOURCE, proof,
                                     times[2], times[6], times[6]), "BACKDATED")
        self.assertEqual(_timing(dict(row, available_at=T[1]), SOURCE, (),
                                 times[2], times[6], times[6]), "BACKDATED")
