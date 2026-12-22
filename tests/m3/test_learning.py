"""Learning boundaries only. No proposals, signatures or literature claims."""
import unittest

from trading_system.core import canonical, digest, instant, validate
from trading_system.learning import (
    _clock, _cooldown, _rule_key, _sources, _thresholds, empty_list, inspect_learning,
)


class Learning(unittest.TestCase):
    close = "2026-11-27T13:00:00-05:00"
    opening = "2026-11-30T09:30:00-05:00"

    def setUp(self):
        self.empty = empty_list(session="2026-11-27", part1_receipt_ref="r",
                                current_rules_version="v", rejection_history_ref="h")
        self.clock = dict(part1_complete=True, part1_completed_at=self.close,
                          started_at=self.close, finished_at=self.close)

    def test_empty_still_versioned(self):
        self.assertEqual(self.empty["new_factors"], [])
        with self.assertRaisesRegex(ValueError, "LEARNING_BINDING"):
            inspect_learning(self.empty, sessions=(), manifest={}, verified_digest=None,
                             as_of=self.close)
        del self.empty["rejection_history_ref"]
        with self.assertRaises(ValueError):
            validate("predictions.candidates", self.empty)

    def test_prior_completion_and_budget(self):
        at = "2026-11-27T13:30:00-05:00"
        _clock(self.close, self.opening, dict(self.clock, finished_at=at), at)
        for changes in (dict(part1_complete=False), dict(part1_completed_at=at),
                        dict(finished_at="2026-11-27T13:30:00.000001-05:00")):
            with self.assertRaises(ValueError):
                _clock(self.close, self.opening, dict(self.clock, **changes), self.opening)

    def test_preopen_reserve(self):
        before = "2026-11-30T08:59:59.999999-05:00"
        audit = dict(self.clock, started_at=before, finished_at=before)
        _clock(self.close, self.opening, audit, self.opening)
        audit["finished_at"] = "2026-11-30T09:00:00-05:00"
        with self.assertRaisesRegex(ValueError, "LEARNING_DEADLINE"):
            _clock(self.close, self.opening, audit, self.opening)

    def test_rule_identity_excludes_title_and_id(self):
        row = dict(formula="a + b", thresholds=dict(status="NOT_APPLICABLE"))
        self.assertEqual(_rule_key(row), _rule_key(dict(row, name="id", candidate_id="xyz",
                                                       formula=" a  + b ")))

    def test_numeric_tiers(self):
        defined = dict(status="DEFINED", loose="1", central="2", strict="3")
        _thresholds("threshold_changes", defined, False)
        gap = dict(status="NOT_APPLICABLE")
        for group, levels, qualitative in (("threshold_changes", gap, False),
                                           ("new_factors", gap, True),
                                           ("threshold_changes", dict(defined, strict=" 2 "), False),
                                           ("combination_changes", dict(defined, loose="x"), True)):
            with self.assertRaises(ValueError):
                _thresholds(group, levels, qualitative)

    def test_rejected_identity_and_alias(self):
        at = instant(self.close)
        later = instant(self.opening)
        positions = {"a": 0, "b": 20, "c": 21}
        history = [dict(session="a", identity="i", rule_key="k", rejected_at=self.close,
                        evidence_keys=["x"])]
        for identity, rule in (("i", "other"), ("other", "k")):
            for keys in ({"x": later}, {"y": at}):
                with self.assertRaisesRegex(ValueError, "REPROPOSAL_WITHOUT_NEW_EVIDENCE"):
                    _cooldown(history, positions, "b", identity, rule, keys, later)
            _cooldown(history, positions, "b", identity, rule, {"y": later}, later)
            _cooldown(history, positions, "c", identity, rule, {"x": at}, later)
        with self.assertRaisesRegex(ValueError, "REJECTION_HISTORY"):
            _cooldown(history, {"b": 1}, "b", "i", "k", {}, later)

    def test_unknown_late_or_duplicate_evidence(self):
        item = dict(verified_ref="v", applicability_checked=True, qualitative=False,
                    evidence_key="k", first_known_at=self.close, verified_at=self.opening)
        index = {digest(canonical(key)): item for key in ("a", "b")}
        for citations, available in ((["x"], self.opening), (["a"], self.close),
                                      (["a", "b"], self.opening)):
            with self.assertRaises(ValueError):
                _sources(citations, index, instant(available))
