"""Real code paths with synthetic batches in disposable owner-only directories."""
from unittest.mock import patch
import unittest

import test_forward_projection as f
from desktop import observed_run as api
from trading_system import live_book, news_routes, route_intake
from trading_system.core import canonical, decode
from trading_system.shadow_exchange import private_read, store_new


class MeasuredRun(unittest.TestCase):
    def setUp(self):
        src = f.Projection()
        self.addCleanup(src.doCleanups)
        src.setUp()
        self.src = src
        clock = patch.object(route_intake, "timestamp", return_value=f.AT)
        clock.start()
        self.addCleanup(clock.stop)
        self.out = src.base / "observations"
        self.out.mkdir(mode=0o700)
        self.batch()

    def batch(self):
        first = "2026-02-03T22:29:58Z"
        article = dict(channel=news_routes.APPLE, publisher="Reuters", article_id="a",
                       revision=1, locator="raw", first_seen_at=first, body_seen_at=f.AT,
                       evidence_level="body", coverage="partial", credibility="media",
                       domains=["test"], title="held-copy")
        a = canonical(article)
        w = canonical(dict(article, article_id="b", channel=news_routes.WEB,
                           source_url="https://example.invalid/item"))
        m = news_routes.merge_routes(a, w, cutoff=f.AT)
        left = dict(start=first, finish=f.AT, elapsed_seconds=2, first_screen_card_count=7,
                    first_view=[dict(publisher=p, observed_at=first, story_cards=1)
                                for p in news_routes._MAGAZINES],
                    body_attempts=1, failures=[], timing_conflicts=[], complete_texts=0,
                    partial_bodies=1, admitted=0, paid=False)
        right = dict(source=dict(requests=[dict(k="one", note="", seconds=2, url_count=1,
                                                status="read")]))
        call = dict(k="one", args=dict(open=[{}]), token_usage=None, approved=False)
        log = dict(k="one", start=first, seen=f.AT, urls=["https://example.invalid/item"], status="read")
        raw = dict(apple=a, web=w, apple_log=canonical(left), web_log=canonical(right),
                   merged=canonical(m), trace=canonical(call) + b"\n" + canonical(log))
        paths = {k: "pair-" + k for k in raw}
        args = self.src.args
        files = {paths[k]: store_new(args["news_root"] / paths[k], v) for k, v in raw.items()}
        self.src.append("news_run", dict(routes=dict(group=files), web_attempts=1, admitted=0,
                                         day_credit=0, access=m["summary"]))
        self.cfg = dict(version="LIVE-01", anchor=args["anchor"], confirmation=args["confirmation"],
                        output=self.out.name, code_version="a"*40, keys=paths,
                        **{k: args[k].name for k in
                           ("book", "seals", "prices_root", "news_root", "history_root")})

    def plan(self, filename="plan"):
        path = self.src.base / filename
        return path, store_new(path, canonical(self.cfg))

    def test_one_review_multiple_receipts(self):
        path, key = self.plan()
        issued = api.materialize(path, pin=key)
        counts = api.verify(path, pin=key, receipt_pin=issued["receipt_pin"])
        self.assertEqual((counts["checked"], counts["admitted"]), (2, 0))
        text = issued["report"].read_text()
        self.assertNotIn("held-copy", text)
        self.assertIn("实际重叠 2.0 秒", text)
        with self.assertRaisesRegex(ValueError, "QA_ALREADY_CAPTURED"):
            api.materialize(path, pin=key)
        with self.assertRaisesRegex(ValueError, "SNAPSHOT_EXISTS"):
            api.materialize(path, pin=key, previous_qa_pin=issued["qa_pin"])
        self.src.seal(f.safety())
        self.cfg.update(anchor=self.src.args["anchor"], confirmation=self.src.args["confirmation"])
        with self.assertRaisesRegex(ValueError, "BOOK_COUNT"):
            api.verify(path, pin=key, receipt_pin=issued["receipt_pin"])
        next_path, next_key = self.plan("next")
        with self.assertRaisesRegex(ValueError, "INPUT_PIN"):
            api.materialize(next_path, pin=next_key, previous_qa_pin="b"*64)
        new = api.materialize(next_path, pin=next_key, previous_qa_pin=issued["qa_pin"])
        self.assertEqual(new["qa_pin"], issued["qa_pin"])
        self.assertNotEqual(new["report"], issued["report"])
        self.assertEqual(api.verify(next_path, pin=next_key, receipt_pin=new["receipt_pin"]), counts)

    def test_cannot_write_among_sources_or_outside(self):
        for index, output in enumerate(["news_root", "../elsewhere", "book", "seals"]):
            self.cfg["output"] = output
            path, pin = self.plan("target-" + str(index))
            with self.subTest(output=output), self.assertRaises(ValueError):
                api.materialize(path, pin=pin)
        self.assertFalse(list(self.out.iterdir()))

    def test_swapped_packet_inputs_and_edited_source(self):
        data = self.cfg["keys"]
        data["apple"], data["web"] = data["web"], data["apple"]
        path, pin = self.plan()
        with self.assertRaisesRegex(ValueError, "ROUTE"):
            api.materialize(path, pin=pin)
        data["apple"], data["web"] = data["web"], data["apple"]
        (self.src.args["news_root"] / data["trace"]).write_bytes(b"")
        path, pin = self.plan("next")
        with self.assertRaisesRegex(ValueError, "INPUT_PIN"):
            api.materialize(path, pin=pin)
        self.assertFalse(list(self.out.iterdir()))

    def test_report_does_not_survive_substitution(self):
        path, pin = self.plan()
        with self.assertRaisesRegex(ValueError, "EXTERNAL_PIN"):
            api.materialize(path, pin=None)
        result = api.materialize(path, pin=pin)
        proof = result["receipt_pin"]
        record = decode(private_read(result["receipt"], proof))
        self.assertEqual(record["day_credit"], 0)
        result["report"].write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "INPUT_PIN"):
            api.verify(path, pin=pin, receipt_pin=proof)
        self.assertEqual(len(live_book.read(self.src.args["book"], anchor=self.cfg["anchor"])), 6)
