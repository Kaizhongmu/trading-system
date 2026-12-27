"""Offline clients, temporary empty research roots, no access to personal files."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch
from zipfile import ZipFile

from trading_system.core import canonical
from trading_system.news_routes import WEB
from trading_system.runtime import connections, library, research_evidence, subscription
from trading_system.runtime.book import Book, selection
from trading_system.runtime.inputs import Feed
from trading_system.runtime.clock import et

DAY = "2026-11-25"
START = et(DAY, "20:20:01").isoformat()
END = et(DAY, "20:22:22").isoformat()
CFG = selection("TEST", "MKT", "SECT")


class Offline(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.b = Book(self.home / "local", "local")
        self.addCleanup(self.b.close)
        self.feed = Feed(self.b)

    def test_client_drops_payment_and_endpoint_overrides(self):
        with patch.dict(
            "os.environ",
            {"OPENAI_API_KEY": "synthetic", "OPENAI_BASE_URL": "ignored", "DEFAULT_SECRET": "never"},
            clear=False,
        ), patch.object(subscription.shutil, "which", return_value="/fixture/codex"), patch.object(
            subscription.subprocess, "run"
        ) as run:
            run.return_value = Mock(returncode=0, stdout=b"", stderr=b"Logged in using ChatGPT")
            path, environment = subscription.client()
            self.assertEqual(path, "/fixture/codex")
            self.assertFalse({"OPENAI_API_KEY", "OPENAI_BASE_URL", "DEFAULT_SECRET"} & environment.keys())
            self.assertEqual(environment, run.call_args.kwargs["env"])
            run.return_value = Mock(returncode=0, stdout=b"Logged in using API key", stderr=b"")
            with self.assertRaisesRegex(ValueError, "CHATGPT_SESSION_REQUIRED"):
                subscription.client()
            run.side_effect = subprocess.TimeoutExpired("status", 10)
            with self.assertRaisesRegex(ValueError, "LOGIN_CHECK_TIMEOUT"):
                subscription.client()

    def test_exact_threshold_and_unknown_weekly_usage_block(self):
        def test(short=2, week=70):
            return subscription._gate(
                dict(
                    rateLimits=dict(
                        primary=dict(windowDurationMins=300, usedPercent=short),
                        secondary=dict(windowDurationMins=10080, usedPercent=week),
                    )
                )
            )

        self.assertFalse(test(94, 94)["api_enabled"])
        for short, week in ((20, 95), (95, 0), (5, 101), (0, None), (0, True)):
            with self.assertRaises(ValueError):
                test(short, week)
        with self.assertRaisesRegex(ValueError, "WEEKLY_LIMIT_UNAVAILABLE"):
            subscription._gate(dict(rateLimits={}))

    def test_measured_search_is_a_lead_only_and_replay_never_calls(self):
        obj = dict(
            overview="synthetic",
            items=[
                dict(
                    title="t",
                    publisher="p",
                    url="https://example.invalid/item",
                    date=DAY,
                    finding="sample",
                    limitation="none",
                )
            ],
            gaps=[],
        )
        usage = dict(input_tokens=400, cached_input_tokens=120, output_tokens=90)
        messages = [
            dict(type="item.completed", item=dict(type="web_search")),
            dict(type="item.completed", item=dict(type="agent_message", text=canonical(obj).decode())),
            dict(type="turn.completed", usage=usage),
        ]

        def invoke(prompt, entry, stop):
            self.assertNotIn(CFG["symbol"], prompt)
            return subscription._response(b"\n".join(map(canonical, messages)), entry)

        with patch.object(subscription, "preflight") as pre, patch.object(
            subscription, "_invoke", side_effect=invoke
        ) as call, patch.object(subscription, "ESTIMATE", 200), patch.object(
            subscription, "_now", side_effect=[START, END, END]
        ):
            first = subscription.run(self.b, CFG, "learning")
            self.assertEqual(first, subscription.run(self.b, CFG, "learning"))
            self.assertEqual((pre.call_count, call.call_count), (1, 1))
            self.assertEqual(first["tokens"]["total"], 490)
            self.assertEqual(first["overrun"]["search_actions"], 1)
            self.assertEqual(first["token_status"], "measured")
        self.assertFalse(self.feed.records("news", START))
        self.assertEqual(self.feed.records("news", END)[0]["admission"], "lead")
        self.assertFalse(self.feed.records("learning", END))
        from trading_system.core import digest

        out = self.b.latest("research_notes", END)
        self.assertFalse(out["usable"])
        self.assertEqual(
            out["checks"][0]["article_ref"], digest(canonical(self.feed.records("news", END)[0]))
        )
        self.assertEqual(out["checks"][0]["role"], "learning")
        self.assertTrue(self.b.verify()["messages"])
        with self.assertRaisesRegex(ValueError, "MODEL_SCOPE"):
            subscription.run(Mock(mode="replay"), CFG, "learning")

    def test_research_scope_is_closed_calendar_and_public_only(self):
        from trading_system.runtime.research_sources import reference
        from trading_system.news_routes import APPLE

        time = et("2026-12-27", "21:00").isoformat()
        a = subscription._task("agent1", "UNIT", time, weeks=5)
        self.assertIn("5 周", a)
        self.assertIn("硅谷101", a)
        self.assertNotIn("UNIT", a)
        b = subscription._task("agent3", "UNIT", time)
        self.assertIn("2026-12-24 07:00", b)
        self.assertIn("sec-2.02:", b)
        self.assertIn("guidance", b)
        self.assertNotIn("sec-2.02:", a)
        self.assertIn("UNIT", b)
        self.assertIn("OFI", subscription._task("learning", "UNIT", time))
        with self.assertRaises(ValueError):
            subscription._task("agent1", "UNIT", time, weeks="private")
        link = "https://www.sec.gov/Archives/edgar/data/1/report.htm"
        self.assertEqual(reference(link), dict(host="www.sec.gov", url=link))
        self.assertIsNone(reference(link, APPLE))
        self.assertTrue(reference("https://apple.news/Aab_-23", APPLE))
        for unsafe in (
            "https://127.0.0.1/",
            "https://localhost/",
            "https://a.local/",
            "https://[::1]/",
            "https://a.b.localhost/",
            "https://user@example.com/x",
            "file:///x",
            "http://example.com",
            "https://a.example.com:8008/x",
            "javascript:alert(1)",
            link + "?token=example",
            link + "#auth",
            link + "%20",
            "https://example.com/login/abc",
        ):
            self.assertIsNone(reference(unsafe), unsafe)

    def test_missing_usage_interrupted_run_and_night_only(self):
        with patch.object(
            subscription, "_now", return_value=et(DAY, "11:30").isoformat()
        ), self.assertRaisesRegex(ValueError, "NIGHT_ONLY"):
            subscription.run(self.b, CFG, "agent1")
        self.b.once("request/" + DAY + "/agent1", START, lambda: None)
        with patch.object(subscription, "preflight"), patch.object(
            subscription, "_now", return_value=END
        ), patch.object(subscription, "_invoke", side_effect=ValueError("UNKNOWN_STATUS")) as call:
            self.assertEqual(subscription.run(self.b, CFG, "agent1")["status"], "INTERRUPTED")
            call.assert_not_called()
            result = subscription.run(self.b, CFG, "learning")
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["token_status"], "missing")
            self.assertIsNone(result["tokens"])
        row = {}
        response = canonical(
            dict(
                type="item.completed",
                item=dict(
                    type="agent_message",
                    text=canonical(dict(overview="no access", gaps=[], items=[])).decode(),
                ),
            )
        )
        self.assertEqual(
            subscription._response(response + b"\n" + canonical(dict(type="turn.completed")), row)[
                "gaps"
            ],
            ["NO_SEARCH_RECEIPT"],
        )
        self.assertIsNone(row["tokens"])

    def test_source_scope_and_repeated_discovery_do_not_fork_article(self):
        ciks = ["123"]
        sample = dict(
            url="https://example.invalid/feed", approved_host="example.invalid", publisher="unit"
        )
        cfg = dict(ciks=ciks, issuers=[sample], agent="Public test")
        path = self.home / "sources.json"
        path.write_bytes(canonical(cfg))
        path.chmod(0o644)
        self.assertEqual(connections.public_filings(self.home)[0]["reason"], "SOURCE_CONFIG_INVALID")
        path.chmod(0o600)
        src = connections.sources
        first = src._lead(
            "SEC", "test", "https://example.invalid/item", "SEC", START, START, method="sec_submissions"
        )
        with patch.object(src, "sec_records", return_value=[first]) as sec, patch.object(
            src,
            "issuer_records",
            side_effect=[[src.gap(WEB, "unit", "NO_RELEASES", observed_at=t)] for t in (START, END)],
        ) as ir, patch.object(connections, "stamp", return_value=END):
            self.assertEqual(connections.receive_public(self.feed, self.home, START)["rows"], 2)
            self.assertEqual(connections.receive_public(self.feed, self.home, END)["rows"], 1)
            self.assertEqual(sec.call_args.kwargs["agent"], cfg["agent"])
            self.assertNotEqual(ir.call_args.kwargs["agent"], cfg["agent"])
        articles, _, _, _, quality, errors = research_evidence.register(
            self.feed.records("news", END), at=END, start=et(DAY, "07:00")
        )
        self.assertFalse(errors)
        self.assertEqual(len(articles), 1)
        self.assertFalse(articles[0]["usable"])
        self.assertEqual(quality["routes"][WEB]["failures"], 1)
        self.assertEqual(quality["routes"][WEB]["failed_attempts"], 2)
        self.assertEqual(quality["failures"][0]["attempts"], 2)
        for url in (
            "http://example.invalid/rss",
            "https://user@example.invalid/path",
            "https://example.invalid/path?token=sample",
            "https://other.invalid/feed",
        ):
            with self.assertRaises(ValueError):
                connections._check_filings(dict(cfg, issuers=[dict(sample, url=url)]))

    def test_local_book_requires_edition_and_does_not_export_chapter_text(self):
        def create(terms, year=2018):
            path = self.home / "synthetic.epub"
            starts = [1, 18, 90, 110, 130, 150, 170, 190]
            with ZipFile(path, "w") as z:
                z.writestr(
                    "content.opf",
                    "<package><metadata><title>日本蜡烛图技术新解 测试</title>"
                    f"<creator>尼森 测试</creator><date>{year}</date></metadata></package>",
                )
                z.writestr(
                    "toc.ncx",
                    "<root>"
                    + "".join(
                        f"<navPoint><navLabel><text>第{i}章</text>"
                        f'</navLabel><content src="index_split_001.html#p{start}"/></navPoint>'
                        for i, start in enumerate(starts, 1)
                    )
                    + "</root>",
                )
                z.writestr(
                    "index_split_001.html",
                    "".join(f'<a id="p{i}"/>synth-only' for i in starts)
                    + f'<a id="p63"/>{terms}<a id="p69"/>十字星开盘收盘实体',
                )
            return path

        with self.assertRaisesRegex(ValueError, "LIBRARY_EDITION"):
            library.inspect(create("", 2001))
        with self.assertRaisesRegex(ValueError, "EVIDENCE_MISSING"):
            library.inspect(create(""))
        path = create("纺锤线实体成交量")
        result = library.register(self.b, path, lambda: START)
        self.assertEqual(library.register(self.b, path, lambda: END), result)
        self.assertFalse(result["images_analyzed"])
        self.assertEqual(len(result["index"]), 8)
        self.assertNotIn(b"synth-only", canonical(result))
        self.assertEqual(len(self.feed.records("learning", END)), 4)
        self.assertEqual(self.feed.records("learning", et(DAY, "20:19").isoformat()), [])
