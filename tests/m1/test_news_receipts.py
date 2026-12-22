"""Synthetic request traces, without a device, publisher access or admission."""
from copy import deepcopy
import unittest

from trading_system.core import canonical, digest
from trading_system.news_receipts import assess_run
from trading_system.news_routes import APPLE, WEB, _MAGAZINES, binding_digest, merge_routes

T = "2026-01-02T18:00:"
END = T + "40Z"


def _item(channel, name, version=1, body=True):
    row = dict(channel=channel, article_id=name, publisher="Reuters", title="private headline",
               locator="secret", revision=version, first_seen_at=T+"11Z", credibility="media",
               coverage="partial", evidence_level="body" if body else "headline")
    if channel == WEB:
        row["source_url"] = "https://example.invalid/h"
    if body:
        row["body_seen_at"] = T+("15Z" if channel == WEB else "12Z")
    return canonical(row)


def _run(legacy=False, bound=False):
    names = tuple(x.replace("'", "’") for x in _MAGAZINES)
    refusal = dict(channel=APPLE, publisher=names[0], reason="subscription_required",
                   observed_at=T+"16Z")
    apple = dict(start=T+"10Z", finish=T+"25Z", elapsed_seconds=15,
                 first_view=[dict(story_cards=i, publisher=p, observed_at=T+"11Z")
                             for i, p in enumerate(names)],
                 first_screen_card_count=21, first_screen_denominator="cards",
                 body_attempts=2, partial_bodies=1, complete_texts=0, timing_conflicts=[],
                 failures=[refusal], paid=False, admitted=0)
    lines, requests, failures = [], [], [refusal]
    steps = [("index", "04", "13"), ("read", "11", "15"),
             ("empty", "19", "20"), ("denied", "21", "22"),
             ("open_failed", "26", "28.000852")]
    for i, (status, a, b) in enumerate(steps):
        key = f"secret-{i}"
        start, seen = T+a+"Z", T+b+"Z"
        urls = ["https://example.invalid/h"] if i < 2 else []
        mode = "search_query" if status in ("index", "empty") else "open"
        call = dict(approved=False, args={mode: [{}]}, k=key, token_usage=None)
        result = dict(empty=False, k=key, start=start, seen=seen, urls=urls)
        entry = dict(k=key, note="sensitive", seconds=int(float(b))-int(a), url_count=len(urls))
        if not legacy:
            entry["status"] = result["status"] = status
        lines.extend([call, result])
        requests.append(entry)
        if not urls:
            failure = dict(channel=WEB, publisher="private", reason=entry["note"], observed_at=seen)
            if not legacy:
                failure["k"] = key
            failures.append(failure)
    first, second = _item(APPLE, "a"), _item(APPLE, "a", version=2)
    left, right = first+b"\n"+second, _item(WEB, "b", body=False)
    bindings = ((digest(second), "document", "v2"), (digest(right), "document", "v2")) if bound else ()
    pin = binding_digest(digest(left), digest(right), bindings) if bound else None
    merged = merge_routes(left, right, cutoff=END, failures=failures,
                          bindings=bindings, verified_digest=pin)
    return dict(merged=merged, apple=apple, web={"private": dict(requests=requests)},
                trace=b"\n".join(map(canonical, lines)), at=END)


class Receipts(unittest.TestCase):
    def test_overlap_and_denominators(self):
        args = _run()
        before = deepcopy(args)
        report = assess_run(**args)
        self.assertEqual(before, args)
        self.assertEqual(report["wall_seconds"], 24.000852)
        self.assertEqual(report["overlap_seconds"], 15)
        self.assertEqual(report["overlap_active_seconds"], 7)
        self.assertEqual(report["gaps"], [])
        a, w = report["apple"], report["web"]
        self.assertEqual((a["planned"], a["covered"], a["attempts"], a["failed"]), (7, 6, 2, 1))
        self.assertEqual((a["full"], a["partial"], a["leads"]), (0, 1, 0))
        self.assertEqual(a["failure_counts"]["subscription"], 1)
        self.assertEqual((w["planned"], w["covered"], w["failure_rate"]), (5, 2, 0.6))
        self.assertEqual((w["full"], w["partial"], w["leads"]), (0, 0, 1))
        self.assertEqual(w["open"]["attempts"], 3)
        self.assertEqual(w["search"]["failed"], 1)
        self.assertEqual(w["failure_counts"], dict(denied=1, open_failed=1, empty=1, unknown=0))
        self.assertEqual(w["active_seconds"], 15.000852)
        self.assertEqual(w["request_seconds"], 17.000852)
        self.assertEqual(assess_run(**_run(bound=True)), report)
        for token in (b"private", b"secret", b"example.invalid", b"Reuters", b"2026", b"sensitive"):
            self.assertNotIn(token, canonical(report))

    def test_old_trace(self):
        report = assess_run(**_run(legacy=True))
        self.assertIn("WEB_STATUS_UNRECORDED", report["gaps"])
        self.assertEqual(report["web"]["failure_counts"]["unknown"], 3)
        self.assertEqual(report["web"]["failed"], 3)

    def test_empty_trace(self):
        args = _run()
        args.update(merged=merge_routes(_item(APPLE, "a"), b"", cutoff=END,
                                        failures=args["apple"]["failures"]), trace=b"", web={})
        report = assess_run(**args)
        self.assertIn("NO_WEB_REQUESTS", report["gaps"])
        self.assertIsNone(report["wall_seconds"])
        self.assertIsNone(report["web"]["failure_rate"])

    def test_open_has_to_return_this_body_at_this_time(self):
        for legacy in (False, True):
            args = _run(legacy=legacy)
            failures = args["apple"]["failures"] + args["merged"]["routes"][WEB]["failures"]
            web = _item(WEB, "b")
            for item, accepted in [(web, True), (web.replace(b"/h", b"/x"), False),
                                   (web.replace(b"15Z", b"13Z"), False)]:
                args["merged"] = merge_routes(_item(APPLE, "a"), item, cutoff=END, failures=failures)
                if accepted:
                    self.assertEqual(assess_run(**args)["web"]["partial"], 1)
                else:
                    with self.assertRaisesRegex(ValueError, "^NEWS_RECEIPT_WEB$"):
                        assess_run(**args)
            args.update(merged=merge_routes(_item(APPLE, "a"), web, cutoff=END,
                                            failures=args["apple"]["failures"]), trace=b"", web={})
            with self.assertRaisesRegex(ValueError, "^NEWS_RECEIPT_WEB$"):
                assess_run(**args)

    def test_apple_opens_must_fall_within_collection(self):
        for body_time, failure_time in [(b"34Z", "16Z"), (b"12Z", "09Z")]:
            args = _run()
            args["apple"]["failures"][0]["observed_at"] = T+failure_time
            failures = args["apple"]["failures"] + args["merged"]["routes"][WEB]["failures"]
            left = _item(APPLE, "a").replace(b"12Z", body_time)
            args["merged"] = merge_routes(left, b"", cutoff=END, failures=failures)
            with self.assertRaisesRegex(ValueError, "^NEWS_RECEIPT_APPLE$"):
                assess_run(**args)

    def test_combined_reason_and_disjoint_windows(self):
        args = _run()
        refusal = args["apple"]["failures"][0]
        refusal["reason"] = "UPDATED_LIST_WRONG_STORY_AND_SUBSCRIPTION_REQUIRED"
        failures = [refusal, *args["merged"]["routes"][WEB]["failures"]]
        args["merged"] = merge_routes(_item(APPLE, "a"), _item(WEB, "b", body=False),
                                       cutoff=END, failures=failures)
        args["apple"]["timing_conflicts"] = ["internal"]
        report = assess_run(**args)
        self.assertEqual(report["apple"]["failure_counts"]["changed_and_subscription"], 1)
        self.assertEqual(report["apple"]["failed"], 1)
        self.assertIn("APPLE_TIMING_CONFLICT", report["gaps"])
        args["trace"] = args["trace"].replace(b"18:00:", b"17:59:")
        for item in failures[1:]:
            item["observed_at"] = item["observed_at"].replace("18:00:", "17:59:")
        args["merged"] = merge_routes(_item(APPLE, "a"), b"", cutoff=END, failures=failures)
        result = assess_run(**args)
        self.assertEqual(result["overlap_seconds"], 0)
        self.assertEqual(result["overlap_active_seconds"], 0)

    def test_conflicts_rejected(self):
        for chain, value in [
                (("at",), T+"39Z"), (("merged", "admitted"), 1),
                (("apple", "elapsed_seconds"), 15.002), (("apple", "body_attempts"), True),
                (("apple", "paid"), True), (("apple", "first_screen_card_count"), 0),
                (("apple", "first_view", 0, "publisher"), "Reuters"),
                (("apple", "partial_bodies"), 2), (("apple", "failures"), []),
                (("web", "private", "requests", 0, "seconds"), 1),
                (("web", "private", "requests", 1, "status"), "index"),
                (("web", "private", "requests", 2, "url_count"), 1),
                (("web", "private", "requests", 3, "note"), "changed"),
                (("merged", "routes", WEB, "failures", 0, "observed_at"), END)]:
            args = _run()
            parent = args
            for key in chain[:-1]:
                parent = parent[key]
            parent[chain[-1]] = value
            with self.subTest(chain=chain), self.assertRaisesRegex(ValueError, "^NEWS_RECEIPT_"):
                assess_run(**args)

    def test_crossing_and_missing_calls(self):
        args = _run(legacy=True)
        lines = args["trace"].splitlines()
        for order in ([0, 2, 1, 3], [0, 2, 3, 1]):
            moved = b"\n".join([lines[i] for i in order] + lines[4:])
            self.assertEqual(assess_run(**dict(args, trace=moved)), assess_run(**args))
        for order in ([1, 0, 2, 3], [0, 0, 1, 3], [0, 1, 2, 1], [0, 2, 1]):
            moved = b"\n".join([lines[i] for i in order] + lines[4:])
            with self.assertRaisesRegex(ValueError, "^NEWS_RECEIPT_WEB$"):
                assess_run(**dict(args, trace=moved))

    def test_trace_pairing(self):
        args = _run()
        raw = args["trace"]
        for altered in (raw+b"\n"+raw, b"\n".join(raw.splitlines()[1:]),
                        raw.replace(b'"secret-1"', b'"secret-0"'),
                        raw.replace(b'"denied"', b'"index"'),
                        raw.replace(b'"approved":false', b'"approved":true'),
                        raw.replace(b"18:00:04Z", b"18:00:42Z")):
            with self.assertRaisesRegex(ValueError, "^NEWS_RECEIPT_WEB$"):
                assess_run(**dict(args, trace=altered))
