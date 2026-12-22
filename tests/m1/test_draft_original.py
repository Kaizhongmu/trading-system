"""Malformed byte inputs and isolated revision controls only. No article or grant."""
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
import sys
import traceback
import unittest

from trading_system.core import decode, digest, validate
from trading_system.draft_original import _fields, check_history, load_original


TIMES = tuple(f"2000-01-01T12:00:0{i}Z" for i in range(6))
FIRST = dict(article_id="k@x", revision=1, publisher="p", published_at=None,
             first_seen_at=TIMES[1], available_at=TIMES[2])
SECOND = dict(FIRST, revision=2, first_seen_at="2000-01-01T07:00:01-05:00",
              published_at=TIMES[0], available_at=TIMES[3])
THIRD = dict(SECOND, revision=3, available_at=TIMES[4])


@contextmanager
def _calls():
    """Observe real calls in this test thread, without replacing any function."""
    previous = sys.getprofile()
    counts = Counter()
    targets = {decode.__code__: "decode", validate.__code__: "validate"}

    def observe(frame, event, arg):
        if event == "call" and frame.f_code in targets:
            counts[targets[frame.f_code]] += 1

    try:
        sys.setprofile(observe)
        yield counts
    finally:
        sys.setprofile(previous)


class DraftOriginal(unittest.TestCase):
    def reject(self, raw, pin):
        try:
            load_original(raw, sha256=pin, article_id="k", revision=1)
        except ValueError as exc:
            self.assertEqual(exc.args, ("DRAFT_ORIGINAL",))
            self.assertNotIn("private-marker", traceback.format_exc())
        else:
            self.fail("invalid original accepted")

    def test_check_exact_bytes_against_independent_pin_before_decoding(self):
        raw = b'{"private-marker":1}'
        pin = digest(raw)
        with _calls() as counts:
            for data, expected in ((raw + b" ", pin), (bytearray(raw), pin), (raw, pin.upper()),
                                   (raw, None), (raw, pin.encode()), (memoryview(raw), pin)):
                self.reject(data, expected)
        self.assertEqual(counts, {})

    def test_duplicate_keys_invalid_encoding_and_incomplete_schema_are_never_released(self):
        with _calls() as counts:
            for raw in (b'{"private-marker":1,"private-marker":2}', b'{"private-marker":NaN}',
                        b'{"private-marker":', b'\xff', b'[]'):
                self.reject(raw, digest(raw))
            self.assertEqual(counts, {"decode": 5})
            raw = b'{"private-marker":1}'
            self.reject(raw, digest(raw))
        self.assertEqual(counts["validate"], 1)

    def test_exact_version_and_nonblank_metadata_without_changing_input(self):
        row = dict(FIRST, title=" t ", source_record_ref="r", channel="c",
                   summary=None, facts=[], attributed_opinions=[], translated_title=None)
        before = deepcopy(row)
        _fields(row, "k@x", 1)
        self.assertEqual(row, before)
        for identity, version in (("x", 1), ("k@x", 2), ("k@x", True), ("k@x", 1.0)):
            with self.assertRaises(ValueError):
                _fields(row, identity, version)
        for bad in ("\u3000", "a/b", "a\\b", "a\x00b"):
            with self.assertRaises(ValueError):
                _fields(dict(row, article_id=bad), bad, 1)
        for name in ("title", "publisher", "channel", "source_record_ref", "translated_title"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                _fields(dict(row, **{name: "\u3000"}), "k@x", 1)

    def test_complete_ordered_history_preserves_first_sighting_and_later_availability(self):
        check_history(FIRST, ())
        check_history(SECOND, [FIRST])
        check_history(THIRD, (FIRST, SECOND))
        # The same instant may have a different offset, but cannot be a later correction.
        with self.assertRaisesRegex(ValueError, "^DRAFT_HISTORY$"):
            check_history(dict(THIRD, available_at="2000-01-01T07:00:03-05:00"), [FIRST, SECOND])

    def test_unknown_predecessor_duplicate_foreign_and_future_revisions_are_rejected(self):
        for earlier in ((), [FIRST], [SECOND], [SECOND, FIRST], [FIRST, FIRST],
                        [FIRST, SECOND, THIRD], [FIRST, None], [FIRST, {}],
                        iter((FIRST, SECOND)), "ab", None):
            with self.assertRaisesRegex(ValueError, "^DRAFT_HISTORY$"):
                check_history(THIRD, earlier)
        for field in (dict(article_id="other"), dict(publisher="other"), dict(first_seen_at=TIMES[0]),
                      dict(available_at=TIMES[5]), dict(available_at=TIMES[2]),
                      dict(published_at=TIMES[2]), dict(revision=2.0)):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "^DRAFT_HISTORY$"):
                check_history(THIRD, [FIRST, dict(SECOND, **field)])
        for change in (dict(revision=True), dict(revision=0), dict(available_at=TIMES[0]),
                       dict(published_at=TIMES[2]), dict(first_seen_at=TIMES[0][:-1]),
                       dict(first_seen_at="2000-01-01T12:00:00-00:00")):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "^DRAFT_HISTORY$"):
                check_history(dict(FIRST, **change), ())
