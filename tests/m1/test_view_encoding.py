"""Recheck the exact anonymous identity bytes for every observed card, including repeats."""
from unittest import TestCase
from unittest.mock import patch

from trading_system import collection
from trading_system.core import canonical, digest


def _identities():
    # Seven sources, four fresh observations per source, 48 anonymous positions each.
    for i in range(7):
        for _ in range(4):
            for j in range(48):
                yield f"r{i}-{j}", (f"p{i}", f' h“{i}”:"{j}"\\片 {j % 7}⌚', f"v{j}" if j % 5 else None)


def _row(ref, identity):
    publisher, title, version = identity
    return dict(target_ref=ref, publisher=publisher, title=title, version_ref=version)


class Encoding(TestCase):
    def setUp(self):
        self.seen = {}
        self.views = collection._ObservedViews()._for_source(self.seen, [])

    def test_all_observations_reencode_the_full_ordered_tuple(self):
        encoded, expected = [], []

        def capture(raw):
            encoded.append(raw)
            return digest(raw)

        with patch.object(collection, "digest", capture):
            for ref, identity in _identities():
                row = _row(ref, identity)
                original = canonical(identity)
                expected.append(original)
                self.assertIs(self.views.track(row), row)
                self.assertEqual(self.seen[ref], digest(original))
                self.assertFalse(self.views.disputed(ref))
        self.assertEqual(len(expected), 1344)
        self.assertEqual(encoded, expected)

    def test_absent_version_equals_null_but_later_changes_withdraw_the_original(self):
        row = dict(target_ref="r", publisher="p", title=' "x"\n\0\t\\ 🧭 / é ')
        original = canonical(("p", row["title"], None))
        self.views.track(row)
        row["version_ref"] = None
        self.views.track(row)
        self.assertFalse(self.views.disputed("r"))
        row["version_ref"] = "v"
        self.views.track(row)
        self.assertTrue(self.views.disputed("r"))
        self.assertEqual(self.seen, {"r": digest(original)})
        for other in ("e\u0301", "é"):
            self.views.track(dict(row, target_ref="t", title=other))
        self.assertTrue(self.views.disputed("t"))

    def test_empty_and_unusual_fields_keep_original_bytes(self):
        cases = (("", "", ""), (None, None, None), (" ", "\r\n", None),
                 ("p", {"z": 2, "a": ["a", None, 1.5]}, "v"), ([], {}, False))
        with patch.object(collection, "digest", wraps=digest) as compute:
            for i, identity in enumerate(cases):
                self.views.track(_row(str(i), identity))
                compute.assert_called_with(canonical(identity))
            self.assertEqual(compute.call_count, len(cases))

    def test_unsupported_input_fails_before_recording_any_identity(self):
        cycle = []
        cycle.append(cycle)
        for bad in ("\ud800", b"b", object(), float("inf"), float("nan"), cycle,
                    {1: "a", "a": "b"}):
            identity = ("p", bad, None)
            with self.assertRaises((TypeError, ValueError)) as control:
                canonical(identity)
            with self.assertRaises(type(control.exception)) as candidate:
                self.views.track(_row("r", identity))
            self.assertEqual(candidate.exception.args, control.exception.args)
            self.assertEqual(self.seen, {})
            self.assertFalse(self.views.disputed("r"))
        self.views.track(_row("r", ("p", "h", "v")))
        self.assertEqual(self.seen["r"], digest(canonical(("p", "h", "v"))))

    def test_recursive_containers_follow_the_original_encoding_path(self):
        nested = []
        for _ in range(2000):
            nested = [nested]
        with patch.object(collection, "canonical", wraps=canonical) as original:
            with self.assertRaises(RecursionError):
                self.views.track(_row("r", ("p", nested, None)))
            self.assertEqual(original.call_count, 1)
        self.assertEqual(self.seen, {})
