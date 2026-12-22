"""Projection boundaries and isolated scalar checks. No lists, quotes or filings."""
from fractions import Fraction
from types import SimpleNamespace
import unittest

from trading_system.core import instant
from trading_system.views import (
    _ARTICLE, _MODES, _ROUTES, _article, _clock, _link, _rank_order,
    _article_key, _event_binding, _trend_evidence, _visible, _weights, project, unavailable,
)


class ViewBoundaries(unittest.TestCase):
    def test_skill2_needs_registered_version_and_original_clock(self):
        t = "2000-01-01T12:00:00Z"
        a = dict(article_id="k", revision=1, ref="k@1", _raw_hash="x", published_at=t, available_at=t)
        env = dict.fromkeys(("as_of", "ingested_at", "generated_at", "available_at", "effective_from"), t)
        env.update(producer="skill1", run_id="r", consumer="skill2", message_type="news.article", snapshot_hash="x",
                   versions={"data":"k@1"}, payload_ref="records/k@1.json",
                   is_shadow=False, is_backfill=False, status="READY", valid_until=None)
        window = dict(analysis_as_of=t, window_start="2000-01-01", window_end="2000-01-01")
        self.assertEqual(_article_key(a, env), "k@1")
        _trend_evidence(window, a, env)
        for change in ({"payload_ref": "records/k@2.json"}, {"consumer": "qa"},
                       {"producer": "qa"}, {"run_id": "Q02-archive"},
                       {"effective_from": "2000-01-01T12:00:00.000001Z"}):
            with self.assertRaises(ValueError):
                _trend_evidence(window, a, dict(env, **change))
        with self.assertRaisesRegex(ValueError, "VIEW_TREND_WINDOW"):
            _trend_evidence(window, dict(a, published_at="2000-01-01T01:00:00Z"), env)

    def test_same_instrument_does_not_authorize_another_source(self):
        identity = dict(list_version="s", membership="regular")
        scope = dict(identity, instrument_id="i")
        item = dict(direction=0, event_revision_ref="e", article_ref="a")
        mapping = {"i": {"e": dict(identity, direction=0, article_refs=["a"])}}
        _event_binding(mapping, scope, item)
        for edge in ({"article_ref": "b"}, {"event_revision_ref": "f"}, {"direction": 1}):
            with self.assertRaisesRegex(ValueError, "VIEW_EVENT_REF"):
                _event_binding(mapping, scope, dict(item, **edge))
        for edge in ({"list_version": "t"}, {"membership": "start"}, {"instrument_id": "j"}):
            with self.assertRaisesRegex(ValueError, "VIEW_EVENT_REF"):
                _event_binding(mapping, dict(scope, **edge), item)

    def test_empty_is_not_a_claim_of_no_news(self):
        for page in ("page_1", "page_2"):
            state = unavailable(page)
            self.assertEqual(state["mode"], "unavailable")
            self.assertIsNone(state["published_at"])
            self.assertFalse(any(state[k] for k in ("articles", "trends", "scores", "companies",
                                                   "observations", "notices")))
            self.assertFalse(_MODES["unavailable"] & {"READY", "DEGRADED"})
        with self.assertRaisesRegex(ValueError, "RESEARCH_PAGE"):
            unavailable("real_time")

    def test_no_label_or_paired_page_route(self):
        forbidden = {"news.label", "news.event", "predictions.forecast", "markets.bar"}
        for allowed in _ROUTES.values():
            self.assertFalse(forbidden.intersection(allowed))
        self.assertNotIn("news.observation", _ROUTES["page_1"])
        self.assertNotIn("news.trend", _ROUTES["page_2"])

    def test_reject_before_decoding_untrusted_payload(self):
        packet = SimpleNamespace(envelope=b"opaque", raw=b"opaque")
        with self.assertRaisesRegex(ValueError, "VIEW_BINDING"):
            project(packet, page="page_1", as_of=None, packets={}, manifest={}, verified_digest=None)

    def test_late_source_and_exact_expiry(self):
        t, later = "2000-01-01T00:00:00Z", "2000-01-01T00:00:00.000001Z"
        env = dict.fromkeys(("as_of", "ingested_at", "generated_at", "available_at", "effective_from"), t)
        env["valid_until"] = later
        self.assertEqual(_clock(env, instant(t), instant(t)), instant(t))
        for row, at in ((env, later), (dict(env, effective_from=later), t),
                        (dict(env, ingested_at=later), t)):
            with self.assertRaisesRegex(ValueError, "VIEW_CLOCK"):
                _clock(row, instant(t), instant(at))

    def test_only_resolved_body_evidence_can_support_a_conclusion(self):
        t = "2000-01-01T00:00:00Z"
        for state in ("pending", "lead", "evidence"):
            rows = {"k": dict(available_at=t, admission=state)}
            self.assertIs(_article(rows, "k", instant(t), False), rows["k"])
            with self.assertRaisesRegex(ValueError, "VIEW_LEAD"):
                _article(rows, "k", instant(t), True)
            with self.assertRaisesRegex(ValueError, "VIEW_ARTICLE_CLOCK"):
                _article(rows, "k", instant("1999-12-31T23:59:59Z"), False)

    def test_field_minimization(self):
        keys = _ARTICLE.split() + "source_url source_record_ref body summary facts attributed_opinions".split()
        probe = dict.fromkeys(keys)
        for page in _ROUTES:
            visible = _visible(page, "articles", probe)
            self.assertNotIn("body", visible)
            self.assertNotIn("source_record_ref", visible)
            self.assertEqual("summary" in visible, page == "page_1")
        with self.assertRaisesRegex(ValueError, "PAGE_FIELD"):
            _visible("page_2", "labels", {})

    def test_only_displayable_links(self):
        self.assertEqual(_link("https://example.org/"), "https://example.org/")
        for url in ("file:///x", "javascript:void(0)", "https:///x", "https://x@y/",
                    "https://[", "https://x:invalid/", "//example.org/", "https://x/\n"):
            self.assertIsNone(_link(url))

    def test_exact_contributions_and_missing_weights(self):
        weights = dict(a=0.1, b=0.2, c=0.7)
        values = dict(a=3, b=1, c=None)
        parts = dict(a=0.3, b=0.2, c=None)
        self.assertEqual(_weights(weights, parts, values), (Fraction(1, 2), Fraction(7, 10)))
        for invalid in (dict(parts, c=0), dict(parts, a=0.31)):
            with self.assertRaises(ValueError):
                _weights(weights, invalid, values)
        with self.assertRaisesRegex(ValueError, "VIEW_WEIGHT_SUM"):
            _weights(dict(weights, b=0.21), parts, values)

    def test_priority_and_equal_positions(self):
        top = (3, 2, 2)
        _rank_order([(top, 1), (top, 1), ((3, 2, 1), 3)])
        for bad in ((top, 2), ((3, 2, 1), 1), ((3, 3, 1), 2), ((4, 1, 1), 2)):
            with self.assertRaisesRegex(ValueError, "VIEW_RANK"):
                _rank_order([(top, 1), bad])
