"""Allowed static JSON structure and field boundaries. No app or file input."""
from copy import deepcopy
from dataclasses import asdict, replace
import json
from unittest import TestCase

from trading_system.ax_gaps import mapping_gaps
from trading_system.ax_input import review_input
from trading_system.ax_inventory import AuditTable
from trading_system.core import digest
from trading_system.screen_plan import ScreenRequest

if __package__:
    from .test_ax_cards import A, B, FIRST, OPTIONS, PIN, URL, VIEW
else:
    from test_ax_cards import A, B, FIRST, OPTIONS, PIN, URL, VIEW


ORDER = ScreenRequest(FIRST, "batch", "search")


def raw(obj):
    return json.dumps(obj, ensure_ascii=True).encode()


def packet():
    data = dict(request=asdict(ORDER), approved=asdict(ORDER), view=asdict(VIEW),
                capture_ref=PIN.capture_ref, nodes=[A._asdict(), B._asdict()],
                pin=dict(PIN._asdict(), elements=[slot._asdict() for slot in PIN.elements]),
                table=OPTIONS)
    return json.loads(raw(data))


class Input(TestCase):
    def reject(self, buf):
        with self.assertRaises(ValueError) as failure:
            review_input(buf)
        self.assertEqual(failure.exception.args, ("AX_INPUT",))

    def test_same_primitive_and_same_keyword_inputs(self):
        for options in (OPTIONS, dict(OPTIONS, links=()), dict(OPTIONS, publishers=(), links=())):
            data = packet()
            data["table"] = options
            reference = mapping_gaps(ORDER, approved=replace(ORDER, plan=replace(FIRST)),
                                     view=VIEW, capture_ref=PIN.capture_ref, pin=PIN, nodes=(A, B),
                                     table=AuditTable(**options))
            self.assertEqual(review_input(raw(data)), reference)
            for section in ("request", "approved"):
                for key in ("after", "shared_ref"):
                    data[section].pop(key)
            for row in data["nodes"]:
                row.pop("description")
            for row in data["pin"]["elements"]:
                row.pop("span")
            self.assertEqual(review_input(raw(data)), reference)
            del data["pin"]["elements"][0]["edition"]
            self.assertEqual(review_input(raw(data))["issues"]["AX_EDITION_UNKNOWN"], (0,))

    def test_real_boolean_unfocused_results_and_explicit_observed_values_only(self):
        for field in ("query_focused", "frontmost", "query", "screen_ref", "surface"):
            data = packet()
            original = data["view"].pop(field)
            self.reject(raw(data))
            for value in (None, 0, 1, "", not original):
                data["view"][field] = value
                self.reject(raw(data))
        for name in list(packet()):
            data = packet()
            data.pop(name)
            self.reject(raw(data))
        for path in (("request",), ("approved",), ("request", "plan"), ("approved", "plan"),
                     ("nodes", 0), ("view",), ("pin",), ("pin", "elements", 1), ("table",), ()):
            data = packet()
            obj = data
            for field in path:
                obj = obj[field]
            obj["private-marker"] = "extra"
            self.reject(raw(data))

    def test_exact_arrays_for_positions_and_mappings(self):
        for path in (("nodes",), ("nodes", 0, "actions"), ("pin", "elements"),
                     ("pin", "elements", 1, "edition"), ("table", "publishers"),
                     ("table", "share_actions"), ("table", "save_actions"),
                     ("table", "links"), ("table", "links", 0)):
            for bad in ({}, "xx", 1, False, [None]):
                data = packet()
                obj = data
                for field in path[:-1]:
                    obj = obj[field]
                obj[path[-1]] = bad
                self.reject(raw(data))

    def test_unicode_pairs_are_literal_code_points_even_in_nested_span(self):
        text = "🔎P " + A.title
        data = packet()
        data["nodes"][0].update(publisher=None, title=None, description=text)
        slot = data["pin"]["elements"][0]
        slot["span"] = dict(text_sha256=digest(text.encode()), publisher=[1, 2], title=[3, len(text)])
        original = raw(data)
        self.assertIn(b"\\ud83d\\udd0e", original)
        self.assertEqual(review_input(original)["issues"], {})
        self.assertEqual(review_input(json.dumps(data, ensure_ascii=False).encode()), review_input(original))
        for value in ("\ud800", "\udfff"):
            invalid = deepcopy(data)
            invalid["nodes"][1]["title"] = value
            self.reject(raw(invalid))
            invalid = deepcopy(data)
            invalid["nodes"][1]["description"] = value
            self.reject(raw(invalid))
            invalid = deepcopy(data)
            invalid["nodes"][1][value] = True
            self.reject(raw(invalid))
        slot["span"]["title"] = [False, len(text)]
        self.reject(raw(data))
        slot["span"]["title"] = [3, len(text)]
        slot["span"]["url"] = URL
        self.reject(raw(data))

    def test_malformed_data_does_not_degrade_to_an_empty_diagnostic(self):
        valid = raw(packet())
        for value in (valid.decode(), bytearray(valid), memoryview(valid), b"", b"[]",
                      valid + valid, valid[:-1], valid + b"\xfe",
                      valid.replace(b'"total": 2', b'"total": NaN'),
                      valid.replace(b'"total": 2', b'"total": 2, "t\\u006ftal": 2'),
                      valid.replace(b'"capture_ref":', b'"capture_ref": "extra", "capture_ref":'),
                      valid.replace(b'"title":', b'"title": null, "title":'),
                      valid.replace(b'"actions":', b'"actions": [], "actions":'),
                      valid.replace(b'"batch_ref":', b'"batch_ref": null, "batch_ref":'),
                      b"[" * 1300 + b"]" * 1300):
            self.reject(value)
