"""Projection boundaries and isolated scalar checks. No lists, quotes or filings."""
from fractions import Fraction
from types import SimpleNamespace
import unittest

from trading_system.core import instant
from trading_system.views import (
    _ARTICLE, _ArticleVersions, _MODES, _ROUTES, _article, _clock, _link, _rank_order,
    _article_key, _display_article, _event_binding, _invalidations, _trend_evidence, _visible, _weights,
    project, unavailable,
)


def _fields():
    # Isolated identity, status and clock keys, not a news payload or receipt.
    t = "2000-01-01T12:00:00Z"
    row = dict(article_id="k", revision=1, title="t", publisher="p", channel="c",
               source_record_ref="s", first_seen_at=t, available_at=t, published_at=t,
               time_precision="exact", evidence_level="body", admission="evidence",
               duplicate_of=None, coverage="complete", missing_fields=[],
               summary="s", claim_type="fact", facts=["f"], attributed_opinions=[])
    clocks = dict.fromkeys(("as_of", "ingested_at", "generated_at", "available_at", "effective_from"), t)
    env = dict(clocks, producer="skill1", run_id="r", consumer="skill2", message_type="news.article",
               message_id="r/k@1", snapshot_hash="x", versions={"data": "k@1"},
               payload_ref="records/k@1.json", is_shadow=False, is_backfill=False, status="READY",
               approval_ref=None, review_ref=None, valid_until=None, missing_fields=[],
               depends_on=[], input_snapshot_refs=[], quality_ref=None)
    forward = dict(env, consumer="communicate", message_id="display")
    window = dict(analysis_as_of=t, window_start="2000-01-01", window_end="2000-01-01")
    return row, env, forward, window


def _trend(window, article, original, *, seen=None, receipts=None, histories=None):
    if histories is None:
        histories = {window["analysis_as_of"]: [article["ref"]]}
    versions = _ArticleVersions({"article_history": histories}, {article["ref"]: article})
    _trend_evidence(window, article, original, versions=versions, seen=seen or set(),
                    originals={} if receipts is None else receipts)


class ViewBoundaries(unittest.TestCase):
    def test_history_as_of_uses_numeric_suffix_and_normalized_instants(self):
        t = "2000-01-01T12:00:00Z"
        earlier = "2000-01-01T06:59:59-05:00"
        history = {t: ["a@b@10", "a@b@2", "a@1"], earlier: ["a@b@2"]}
        versions = _ArticleVersions({"article_history": history}, {})
        versions.require("a@b@2", instant("2000-01-01T11:59:59Z"))
        versions.require("a@b@10", instant(t))
        versions.require("a@1", instant(t))
        with self.assertRaisesRegex(ValueError, "VIEW_SUPERSEDED"):
            versions.require("a@b@2", instant(t))
        for value in ("a", "a@", "a@0", "a@01", "a@１", "@1", " @1", "a@1.0",
                      "a@-1", "a@+1", "a@1 ", "a/b@1"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "VIEW_ARTICLE_HISTORY"):
                _ArticleVersions({"article_history": {t: [value]}}, {}).at(instant(t))
        for bad in ({earlier: ["a@1"]}, {t: [], "2000-01-01T07:00:00-05:00": []}):
            with self.assertRaisesRegex(ValueError, "VIEW_ARTICLE_HISTORY"):
                _ArticleVersions({"article_history": bad}, {}).at(instant(t))

    def test_a_later_history_cannot_forget_a_revision(self):
        t, later = "2000-01-01T07:00:00-05:00", "2000-01-01T12:00:00.000001Z"
        for first in (True, False):
            for omitted in ("k@1", "k@2"):
                histories = {later: [omitted], t: ["k@1", "k@2"]}
                versions = _ArticleVersions({"article_history": histories}, {})
                if first:
                    versions.require("k@2", instant(t))
                with self.assertRaisesRegex(ValueError, "VIEW_HISTORY_REGRESSION"):
                    versions.require(omitted, instant(later))
                versions.require("k@2", instant(t))
        versions = _ArticleVersions({"article_history": {later: ["k@2", "k@1"], t: ["k@1"]}}, {})
        versions.require("k@2", instant(later))
        versions.require("k@1", instant(t))

    def test_trend_must_recheck_each_time_and_keep_original_id_separate(self):
        row, env, forward, window = _fields()
        t, later = window["analysis_as_of"], "2000-01-01T12:00:01Z"
        a = _display_article(row, forward, instant(t))
        mids = ["display", "other", "quality", "view"]
        for i in range(len(mids)):
            seen = mids.copy()
            seen[i] = env["message_id"]
            with self.assertRaisesRegex(ValueError, "VIEW_ORIGINAL_ID"):
                _trend(window, a, env, seen=set(seen))
        receipts = {}
        _trend(window, a, env, seen=set(mids), receipts=receipts)
        _trend(dict(window, analysis_as_of=later), a, env, seen=set(mids), receipts=receipts)
        self.assertEqual(len(receipts), 1)
        with self.assertRaisesRegex(ValueError, "VIEW_ORIGINAL_ID"):
            _trend(window, a, dict(env, reason_codes=["changed"]), receipts=receipts)
        expiring = dict(env, valid_until=later)
        receipts = {}
        _trend(window, a, expiring, receipts=receipts)
        with self.assertRaisesRegex(ValueError, "EXPIRED"):
            _trend(dict(window, analysis_as_of=later), a, expiring, receipts=receipts)
        histories = {t: ["k@1"], later: ["k@2", "k@1"]}
        _trend(window, a, env, histories=histories)
        with self.assertRaisesRegex(ValueError, "VIEW_SUPERSEDED"):
            _trend(dict(window, analysis_as_of=later), a, env, histories=histories)

    def test_skill2_needs_registered_version_and_original_clock(self):
        row, env, forward, window = _fields()
        later = "2000-01-01T12:00:00.000001Z"
        # The page may be forwarded later. Only the original receipt proves availability.
        forward.update(dict.fromkeys(("as_of", "ingested_at", "generated_at", "available_at",
                                      "effective_from"), later))
        a = _display_article(row, forward, _clock(forward, instant(later), instant(later)))
        self.assertEqual(_article_key(a, env), "k@1")
        _trend(window, a, env)
        for change in ({"payload_ref": "records/k@2.json"}, {"consumer": "qa"},
                       {"producer": "qa"}, {"run_id": "Q02-archive"},
                       {"effective_from": later}, {"available_at": later, "effective_from": later},
                       {"valid_until": window["analysis_as_of"]}, {"message_id": "display"},
                       {"versions": {"data": "k@2"}}, {"snapshot_hash": "y"},
                       {"review_ref": "r"}, {"approval_ref": "a"}, {"status": "PARTIAL"},
                       {"quality_ref": "q"}, {"input_snapshot_refs": ["x"]}, {"depends_on": ["y"]},
                       {"missing_fields": ["x"]}, {"is_shadow": True}, {"is_backfill": True}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                _trend(window, a, dict(env, **change))
        with self.assertRaisesRegex(ValueError, "VIEW_TREND_WINDOW"):
            _trend(window, dict(a, published_at="2000-01-01T01:00:00Z"), env)

    def test_incomplete_forward_is_only_a_marked_lead_on_both_pages(self):
        row, env, forward, window = _fields()
        at = instant(window["analysis_as_of"])
        for coverage, missing in (("complete", []), ("partial", ["x"]), ("complete", ["y"])):
            packet = dict(forward, status="DEGRADED", missing_fields=missing,
                          reason_codes=["gap"], quality_ref="q")
            a = _display_article(dict(row, coverage=coverage, missing_fields=missing), packet, at)
            self.assertIs(_article({"k": a}, "k", at, False), a)
            with self.assertRaisesRegex(ValueError, "VIEW_LEAD"):
                _article({"k": a}, "k", at, True)
            with self.assertRaises(ValueError):
                _trend(window, a, env)
            for page in _ROUTES:
                projection = _visible(page, "articles", dict(dict.fromkeys(_ARTICLE.split()), **a,
                                                             source_url=None))
                self.assertTrue(projection["incomplete"])
                self.assertEqual((projection["admission"], projection["claim_type"]), ("pending", "unverified"))
                self.assertFalse(projection.get("summary") or projection.get("facts"))
                self.assertNotIn("_raw_hash", projection)
            self.assertEqual(a["admission"], "evidence")
        with self.assertRaisesRegex(ValueError, "VIEW_MISSING_MISMATCH"):
            _display_article(row, dict(forward, missing_fields=["x"]), at)
        for status, missing in (("READY", ["x"]), ("PARTIAL", []), ("DEGRADED", [])):
            packet = dict(forward, status=status, missing_fields=missing, reason_codes=[])
            with self.assertRaisesRegex(ValueError, "VIEW_ARTICLE_STATUS"):
                _display_article(dict(row, missing_fields=missing), packet, at)
        with self.assertRaisesRegex(ValueError, "VIEW_ARTICLE_CLOCK"):
            _display_article(row, dict(forward, ingested_at="2000-01-01T11:59:59Z"), at)

    def test_non_evidence_cannot_support_trend_direction_or_structure(self):
        row, env, forward, window = _fields()
        at = instant(window["analysis_as_of"])
        good = _display_article(row, forward, at)
        self.assertIs(_article({"k": good}, "k", at, True), good)
        visible = _visible("page_1", "articles", dict(dict.fromkeys(_ARTICLE.split()), **good,
                                                       source_url=None))
        self.assertFalse(visible["incomplete"])
        self.assertEqual((visible["admission"], visible["facts"]), ("evidence", ["f"]))
        for delta in (dict(evidence_level="headline"), dict(evidence_level="lead"),
                      dict(admission="pending"), dict(duplicate_of="x"), dict(pending_relation={}),
                      dict(time_precision="approximate"), dict(published_at=None)):
            a = _display_article(dict(row, **delta), forward, at)
            with self.subTest(delta=delta):
                with self.assertRaisesRegex(ValueError, "VIEW_LEAD"):
                    _article({"k": a}, "k", at, True)
                with self.assertRaises(ValueError):
                    _trend(window, a, env)

    def test_absent_lead_claims_are_allowed_but_blank_assertions_are_not(self):
        row, _, forward, window = _fields()
        at = instant(window["analysis_as_of"])
        lead = dict(row, evidence_level="headline", admission="lead", summary=None,
                    facts=[], claim_type="unverified")
        self.assertEqual(_display_article(lead, forward, at)["admission"], "lead")
        for delta in (dict(summary=" "), dict(facts=["f", " "]),
                      dict(claim_type="mixed", attributed_opinions=[dict(speaker=" ", opinion="o")]),
                      dict(claim_type="mixed", attributed_opinions=[dict(speaker="s", opinion=" ")])):
            with self.subTest(delta=delta), self.assertRaisesRegex(ValueError, "VIEW_BLANK_CLAIM"):
                _display_article(dict(row, **delta), forward, at)

    def test_invalidation_requires_current_evidence_and_unambiguous_sources(self):
        row, _, forward, window = _fields()
        t, later = window["analysis_as_of"], "2000-01-01T12:00:00.000001Z"
        a = _display_article(row, forward, instant(t))
        manifest = dict(article_history={t: ["k@1", "old@1"]}, other_evidence={"i": {"x": t}})

        def verify(refs, pins=manifest, article=a):
            obs = dict(as_of=t, observations=[{"snapshot_ref": "b"}],
                       invalidation_checks=[dict(evidence_refs=refs)])
            articles = {"k@1": article}
            _invalidations(articles, {"i": obs}, pins, _ArticleVersions(pins, articles))

        verify([], {})
        verify(["k@1", "b", "x"])  # Does not require listing the news again under obs.news.
        verify(["b"], dict(article_history={t: ["k@1"]}))
        for history in (None, [], ["old@1"], ["k@1", "k@1"]):
            with self.subTest(history=history), self.assertRaisesRegex(ValueError, "VIEW_ARTICLE_HISTORY"):
                verify(["x"], dict(manifest, article_history={t: history}))
        for refs in (["k@1", "k@2"], ["k@2", "k@1"]):
            with self.assertRaisesRegex(ValueError, "VIEW_SUPERSEDED"):
                verify(["k@1"], dict(manifest, article_history={t: refs}))
        for refs, other in ((["old@1"], {}), (["old@1"], {"i": {"old@1": t}}),
                            (["b"], {"i": {"b": t}}), (["x"], {"j": {"x": t}}),
                            (["x"], {"i": {"x": later}}), (["?"], {})):
            with self.subTest(refs=refs, other=other), self.assertRaises(ValueError):
                verify(refs, dict(manifest, other_evidence=other))
        for change in (dict(available_at=later), dict(admission="pending"), dict(_complete=False)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                verify(["k@1"], article=dict(a, **change))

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
