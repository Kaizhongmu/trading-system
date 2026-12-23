"""Invented query pairs only. No network, external archive or device needed."""
from collections import Counter
from copy import deepcopy
import unittest

from trading_system.core import canonical, decode, digest
from trading_system.news_receipts import assess_run
from trading_system.news_routes import WEB, _MAGAZINES, merge_routes
from trading_system.web_receipt import audit_articles, normalize


def _time(second):
    return f"2024-01-03T16:00:{second:02d}Z"


def _lines(rows):
    return b"".join(canonical(r) + b"\n" for r in rows)


def _articles(rows, summary):
    raw = _lines(rows)
    summary["articles_sha256"] = digest(raw)
    summary["route_summary"] = merge_routes(
        b"", raw, cutoff=summary["finish"], failures=summary["failures"])["summary"][WEB]
    summary["time_precision_counts"] = dict(Counter(x["time_precision"] for x in rows))
    return raw


def _fixture():
    a, b, c = ("https://example.invalid/" + s for s in ("main", "detail", "blocked"))
    steps = [
        ("q", "index", {"search_query": [{"q": "topic"}]}, [a, c]),
        ("z", "empty", {"search_query": [{"q": "absent"}]}, []),
        ("f", "context", {"find": [{"ref_id": "result", "pattern": "heading"}]}, [a]),
        ("l", "lead", {"click": [{"ref_id": "view", "id": 7}]}, [b]),
        ("x", "open_failed", {"open": [{"ref_id": "closed"}]}, [c]),
        ("b", "body", {"open": [{"ref_id": "result", "lineno": 3}]}, [a]),
    ]
    rows, requests = [], []
    for i, (k, status, args, urls) in enumerate(steps):
        rows.append(dict(k=k, args=args, approved=False, token_usage=None))
        seen = _time(2*i+2)
        entry = dict(k=k, publisher="Outlet", start=_time(2*i+1), observed_at=seen,
                     seconds=1, status=status, note="blocked" if k == "x" else None)
        rows.append(dict(entry, seen=seen, urls=urls, empty=not urls))
        requests.append(dict(entry, url_count=len(urls)))
    raw = _lines(rows)
    summary = dict(queries_sha256=digest(raw), channel=WEB, admitted=0, token_usage=None,
                   start=_time(0), finish=_time(13), window_start=_time(0), window_end=_time(13),
                   elapsed_seconds=13, audit_cutoff=_time(14), elapsed_to_audit_seconds=14,
                   requests=requests, attempts=len(steps), status_counts={s[1]: 1 for s in steps},
                   empty_count=1, empty_queries=["z"], failure_count=1,
                   failures=[dict(channel=WEB, publisher="Outlet", reason="blocked",
                                  observed_at=_time(10))])
    items = []
    for k, first, level, url in (("l", "f", "lead", b), ("x", "q", "headline", c),
                                 ("b", "q", "body", a)):
        items.append(dict(article_id=k, channel=WEB, publisher="Outlet", title="Synthetic",
                          revision=1, evidence_level=level, coverage="partial",
                          admission="pending" if k == "b" else "lead", credibility="media",
                          source_url=url, time_precision="unknown", locator=f"{first} → {k} L1",
                          first_seen_at=_time(6 if first == "f" else 2),
                          body_seen_at=_time(12) if k == "b" else None))
    return raw, summary, _articles(items, summary)


def _assess(articles, summary, trace, groups, failures):
    # No Apple observation or body attempt in this isolated Web fixture.
    at = summary["finish"]
    apple = dict(start=at, finish=at, elapsed_seconds=0, paid=False, admitted=0,
                 first_view=[dict(publisher=n, story_cards=0, observed_at=at) for n in _MAGAZINES],
                 first_screen_card_count=0, body_attempts=0, failures=[], timing_conflicts=[],
                 partial_bodies=0, complete_texts=0)
    merged = merge_routes(b"", articles, cutoff=at, failures=failures)
    return assess_run(merged, apple=apple, web=groups, trace=trace, at=at)["web"]


class WebReceipt(unittest.TestCase):
    def test_assessment_and_source_provenance(self):
        raw, summary, articles = _fixture()
        before = deepcopy(summary)
        trace, groups, failures = normalize(raw, summary)
        audit = audit_articles(raw, summary, articles)
        self.assertEqual(summary, before)
        self.assertEqual((trace, groups, failures), normalize(raw, summary))
        self.assertEqual(audit["first_seen_url_matches"], 2)
        self.assertEqual(audit["first_seen_unbound"], [
            dict(article_id="l", first_key="f", reported_at=_time(6),
                 direct_key="l", direct_at=_time(8))])
        source = raw.splitlines()
        mapped = list(map(decode, trace.splitlines()))
        for i, row in enumerate(mapped):
            self.assertEqual(row["source_line_sha256"], digest(source[i]))
            old = decode(source[i])
            if i % 2:
                self.assertEqual(row["source_status"], old["status"])
                self.assertEqual(row["source_urls"], old["urls"])
            else:
                self.assertEqual(row["source_args"], old["args"])
        for index, op in ((4, "find"), (6, "click")):
            self.assertEqual(mapped[index]["operation"], op)
            self.assertIn("open", mapped[index]["args"])
        self.assertEqual(mapped[9]["urls"], [])
        self.assertEqual([x["k"] for x in failures], ["z", "x"])
        stats = _assess(articles, summary, trace, groups, failures)
        self.assertEqual((stats["attempts"], stats["covered"], stats["failed"]), (6, 4, 2))
        self.assertEqual((stats["partial"], stats["leads"]), (1, 2))
        self.assertEqual((stats["search"]["failed"], stats["open"]["failed"]), (1, 1))
        self.assertEqual(stats["active_seconds"], 6)
        self.assertEqual(stats["elapsed_seconds"], 11)

    def test_click_body_with_unbound_index_and_legacy_failure_list(self):
        raw, summary, articles = _fixture()
        rows = list(map(decode, raw.splitlines()))
        rows[7]["status"] = summary["requests"][3]["status"] = "body"
        summary["status_counts"]["body"] += 1
        del summary["status_counts"]["lead"]
        changed = _lines(rows)
        summary["queries_sha256"] = digest(changed)
        items = list(map(decode, articles.splitlines()))
        items[0].update(evidence_level="body", body_seen_at=_time(8), admission="pending")
        articles = _articles(items, summary)
        audit = audit_articles(changed, summary, articles)
        self.assertEqual(audit["bodies"], 2)
        self.assertEqual(len(audit["first_seen_unbound"]), 1)
        trace, groups, failures = normalize(changed, summary)
        self.assertEqual(_assess(articles, summary, trace, groups, failures)["partial"], 2)
        with self.assertRaisesRegex(ValueError, "^NEWS_RECEIPT_WEB$"):
            _assess(articles, summary, trace, groups, summary["failures"])

    def test_summary_and_pin_checks(self):
        raw, base, articles = _fixture()
        for field, bad in (("queries_sha256", "wrong"), ("attempts", 5), ("failure_count", True),
                           ("empty_count", 0), ("empty_queries", ["q"]), ("status_counts", {}),
                           ("failures", []), ("requests", base["requests"][1:]),
                           ("route_summary", dict(base["route_summary"], bodies=0)),
                           ("elapsed_seconds", 12), ("audit_cutoff", _time(11)),
                           ("channel", "other"), ("token_usage", 0), ("admitted", False)):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "^WEB_RECEIPT$"):
                normalize(raw, dict(base, **{field: bad}))
        with self.assertRaises(ValueError):
            audit_articles(raw, base, articles + b"\n")
        with self.assertRaises(ValueError):
            normalize(raw + b" ", base)

    def test_inconsistent_pairs_even_if_raw_rehashed(self):
        raw, base, _ = _fixture()
        for idx, change in [
            (0, {"approved": True}), (0, {"token_usage": 1}),
            (0, {"args": {"open": [{"ref_id": "v"}], "search_query": [{"q": "x"}]}}),
            (0, {"args": {"open": [{"ref_id": "v"}]}}),
            (4, {"args": {"find": [{"ref_id": "v"}]}}),
            (6, {"args": {"click": [{"ref_id": "v", "id": True}]}}),
            (1, {"seen": _time(1)}), (1, {"observed_at": _time(1)}),
            (1, {"publisher": "changed"}), (1, {"empty": True}), (1, {"k": "f"}),
            (5, {"urls": ["https://fixture@example.invalid"]}),
            (5, {"urls": ["http://example.invalid/"]}), (5, {"urls": []}),
            (9, {"status": "body"}), (9, {"note": None}), (11, {"extra": 1}),
        ]:
            rows = list(map(decode, raw.splitlines()))
            rows[idx].update(change)
            altered = _lines(rows)
            with self.subTest(i=idx, fields=list(change)), self.assertRaises(ValueError):
                normalize(altered, dict(base, queries_sha256=digest(altered)))
        lines = raw.splitlines()
        for bad in (lines[1:], lines[:-2], lines[2:4]+lines[:2]+lines[4:], lines + lines[-2:]):
            altered = b"\n".join(bad)
            with self.assertRaises(ValueError):
                normalize(altered, dict(base, queries_sha256=digest(altered)))

    def test_matching_raw_and_summary_still_require_valid_order_and_duration(self):
        raw, base, _ = _fixture()
        for delta in (dict(start=_time(1), seconds=3), dict(seconds=2),
                      dict(seconds=True), dict(k="q"), dict(start=_time(5))):
            rows, summary = list(map(decode, raw.splitlines())), deepcopy(base)
            rows[3].update(delta)
            rows[2]["k"] = rows[3]["k"]
            summary["requests"][1].update(delta)
            if "k" in delta:
                summary["empty_queries"] = [delta["k"]]
            altered = _lines(rows)
            summary["queries_sha256"] = digest(altered)
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                normalize(altered, summary)

    def test_articles_must_match_access_kind_url_and_time(self):
        raw, base, articles = _fixture()
        # Even matching byte hashes and updated counts cannot substitute a
        # context page, a blocked request, or a later direct URL for a body.
        for idx, change in [
            (0, dict(evidence_level="body", admission="pending", body_seen_at=_time(8))),
            (1, dict(evidence_level="body", admission="pending", body_seen_at=_time(10))),
            (2, dict(body_seen_at=_time(6), locator="q → f L1")),
            (2, dict(body_seen_at=_time(11))), (2, dict(first_seen_at=_time(1))),
            (2, dict(first_seen_at=_time(6), locator="f → b L1")),
            (2, dict(source_url="https://example.invalid/other")),
            (2, dict(coverage="complete")),
            (2, dict(locator="q → missing L1")), (2, dict(locator="q")),
            (0, dict(first_seen_at=_time(8))), (2, dict(available_at=_time(12))),
        ]:
            rows, summary = list(map(decode, articles.splitlines())), deepcopy(base)
            rows[idx].update(change)
            altered = _articles(rows, summary)
            with self.subTest(idx=idx, fields=list(change)), self.assertRaisesRegex(
                    ValueError, "^WEB_ARTICLE$"):
                audit_articles(raw, summary, altered)


if __name__ == "__main__":
    unittest.main()
