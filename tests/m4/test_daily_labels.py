"""Opaque local references stay outside the serialized Page 2 projection."""
from copy import deepcopy
import json
from unittest import TestCase

from trading_system.views import _visible_groups


def probe(marker):
    columns = "instrument_id membership list_version category_id as_of market_structure missing_fields"
    return dict(dict.fromkeys(columns.split()), historical_match=dict.fromkeys(
        ("sample_count", "mode", "summary", "confidence")), observations=[], news=[],
        ref=marker, observed_inferences=[], upcoming_refs=[marker],
        invalidation_checks=[dict(condition_ref=marker, state="unknown", alert_ref=None,
                                  reassessment_request_ref=None),
                             dict(condition_ref=" ", state="unknown", alert_ref=marker,
                                  reassessment_request_ref=marker)])


class DailyLabels(TestCase):
    def test_private_reference_numbering_is_local_to_the_page_and_kind(self):
        a = probe("local-unpublished")
        b = probe("local-other")
        c = deepcopy(a)
        groups = {"observations": {"a": a, "b": b, "c": c}}
        before = deepcopy(groups)
        result = _visible_groups("page_2", groups)
        self.assertNotIn("local-", json.dumps(result))
        self.assertEqual(groups, before)
        first, second, third = result["observations"]
        self.assertEqual(first, third)
        self.assertNotEqual(first["upcoming_refs"], second["upcoming_refs"])
        self.assertEqual(first["upcoming_refs"], ["事项 1（引用待核）"])
        one, two = first["invalidation_checks"]
        self.assertEqual(one["condition_ref"], "条件 1（引用待核）")
        self.assertIsNone(one["alert_ref"])
        self.assertIsNone(one["reassessment_request_ref"])
        self.assertEqual(two["condition_ref"], "待核")
        self.assertNotEqual(two["alert_ref"], two["reassessment_request_ref"])
        single, = _visible_groups("page_2", {"observations": {"b": b}})["observations"]
        self.assertEqual(single["upcoming_refs"], first["upcoming_refs"])
