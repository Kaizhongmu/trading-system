"""Structural rejection paths only. No stored companies, prices, or replay packs."""
from unittest import TestCase

from trading_system.core import canonical, digest
from trading_system.projection_audit import _daily, _forecasts, _index, _same, _score


T = "2025-04-07T15:00:00Z"
LATE = "2025-04-07T15:00:00.000001Z"


def _packet(key):
    identity = ("run", "skill1", "agent3", "news.article", key)
    e = dict(run_id="run", producer="skill1", consumer="agent3", message_type="news.article",
             message_id="msg-" + digest(canonical(identity)), is_backfill=False, as_of=T,
             generated_at=T, effective_from=T, depends_on=[])
    return dict(envelope=e, payload=dict(article_id=key))


class ProjectionTests(TestCase):
    def test_message_identity_and_cutoff(self):
        item = _packet("unit")
        _index([item], T, T)
        item["payload"]["article_id"] = "other"
        self.assertRaisesRegex(ValueError, "DESK_ID", _index, [item], T, T)
        item = _packet("unit")
        item["envelope"]["effective_from"] = LATE
        self.assertRaisesRegex(ValueError, "AFTER_VIEW", _index, [item], T, T)
        item["envelope"]["as_of"] = LATE
        self.assertRaisesRegex(ValueError, "INPUT_CUTOFF", _index, [item], T, LATE)

    def test_parent_not_yet_available(self):
        first, second = _packet("a"), _packet("b")
        first["envelope"]["effective_from"] = LATE
        second["envelope"]["depends_on"] = [first["envelope"]["message_id"]]
        self.assertRaisesRegex(ValueError, "PARENT_CLOCK", _index, [first, second], T, LATE)

    def test_missing_stop_is_not_a_new_stop(self):
        routes = {("predictions.forecast", "review"): {}}
        for prior in (0, 2):
            self.assertEqual(_forecasts(routes, dict(previously_withheld=prior), [], [1, 2], None), {})
        for prior in (-1, True, 1, 3):
            self.assertRaisesRegex(ValueError, "STOP_", _forecasts, routes,
                                   dict(previously_withheld=prior), [], [1, 2], None)

    def test_unrouted_observation(self):
        args = ([], ["bar"], {}, set(), [], T)
        self.assertRaisesRegex(ValueError, "ARTICLE_ROUTE", _daily, None, None, None,
                               ({}, dict(news=[dict(article_ref="missing")])), *args)
        self.assertRaisesRegex(ValueError, "OBSERVATION_ROUTE", _daily, None, None, None,
                               (dict(depends_on=["other"]), dict(news=[])), *args)

    def test_score_after_cutoff(self):
        packet = (dict(as_of=T), dict(list_version="v", score_version="unit-T01-preview",
                                      membership="regular", provisional=True,
                                      effective_session=T[:10]))
        self.assertRaisesRegex(ValueError, "SCORE_SOURCE", _score, dict(observation_at=LATE),
                               packet, dict(batch="unit", as_of=T), "v", T[:10])

    def test_projection_is_type_and_presence_sensitive(self):
        for left, right in ((True, 1), ({"forecast": None}, {}), ([1, 2], [2, 1])):
            self.assertRaisesRegex(ValueError, "COMPANY_REPLAY", _same, left, right, "COMPANY_REPLAY")


class DisplayScope(TestCase):
    def test_derived_header_and_report(self):
        from trading_system.desk import run_notices
        from trading_system.desk_inputs import settings
        from trading_system.projection_audit import _scope
        params = settings()
        receipt = dict(versions=dict(rules="desk-refresh-v3", parameter=params["version"]),
                       failures={}, started="2026-12-24T15:00:00-05:00")
        run = dict(version=params["version"], effective_sessions=0,
                   required_sessions=params["shadow_minimum"], source="Market History",
                   notices=run_notices("2026-12-24", {}))
        report = dict(shadow_days=0)
        self.assertEqual(_scope(run, receipt, report), "2026-12-24")
        for change in [dict(required_sessions=20), dict(source="control"), dict(version="other"),
                       dict(effective_sessions=True), dict(notices=[]),
                       dict(notices=run_notices("2026-12-23", {})),
                       dict(notices=run_notices("2026-12-22", {})),
                       dict(notices=run_notices(None, {}))]:
            with self.assertRaises(ValueError):
                _scope(dict(run, **change), receipt, report)

    def test_issues_are_rebuilt_from_verified_inputs(self):
        from trading_system.desk import company_issues
        fit = dict(mean_bps=None, warnings=[])
        issues = company_issues("XX", "2026-12-23", {"XX": "GAP"}, [], None,
                                dict(rows=[]), fit, dict(news=[]))
        self.assertIn("日线本轮未通过", issues[0])
        self.assertTrue(any("状态未知" in line for line in issues))
        self.assertFalse(any("已核至" in line for line in issues))
