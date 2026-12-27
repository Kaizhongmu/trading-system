"""Visible coverage uses only the selected research window and its real handoff queue."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from test_sec_event_handoff import proposal, complete as approve
from trading_system.core import instant
from trading_system.runtime import briefs, desk, service
from trading_system.runtime.engine import Engine
from test_research_runtime import article, checked, clock, run
from trading_system.news_routes import APPLE, WEB, _MAGAZINES
from trading_system.runtime.research_sources import WEB_TOPICS
from trading_system.runtime import research_visible as view
from trading_system.runtime.research_evidence import ref


def complete(symbol="UNIT"):
    records = []
    for channel, sources in [(APPLE, _MAGAZINES), (WEB, WEB_TOPICS)]:
        for i, topic in enumerate(sorted(sources)):
            k = f"source-{channel}-{i}"
            row = article(
                channel,
                article_id=k,
                publisher=topic if channel == APPLE else "Fixture issuer",
                symbols=[symbol],
                body_sha256=ref(k),
            )
            if channel == WEB:
                row.update(source_url=f"https://example.org/news{i}", topic=topic)
            records.extend(checked(row))
    return records


def display(rows, work=None):
    snapshot = run(rows)
    snapshot.update(
        daily_news=view.daily(snapshot, symbol="UNIT"), event_status=view.event_status(snapshot)
    )
    return snapshot, view.event_coverage(snapshot, work or [])


class EventCoverage(TestCase):
    def test_missing_route_or_other_company_is_not_a_negative_finding(self):
        records = complete()
        snapshot, result = display(records)
        self.assertEqual((result["state"], result["reviewed"]), ("no_known", 15))
        self.assertEqual(display(complete("OTHERA"))[1]["state"], "uncovered")
        self.assertEqual(display(records[:-2])[1]["state"], "uncovered")
        self.assertNotEqual(display(records[:-1])[1]["state"], "no_known")
        self.assertEqual(display(records, [dict(stage="awaiting_review")])[1]["state"], "unresolved")
        snapshot["daily_news"]["version"] = "different"
        self.assertIsNone(view.event_coverage(snapshot, []))

    def test_full_routes_must_each_include_the_selected_company(self):
        own = complete()
        for part, missing in ((slice(0, 2), WEB), (slice(-2, None), APPLE)):
            rows = complete("OTHER")
            rows[part] = own[part]
            result = display(rows)[1]
            self.assertEqual((result["state"], result["reviewed"]), ("uncovered", 1))
            self.assertEqual(result["routes"], [dict(channel=missing, stage="symbol")])
        rows[:2] = own[:2]
        self.assertEqual(display(rows)[1]["state"], "no_known")

    def test_failed_intake_stays_visible_even_with_registered_evidence(self):
        from trading_system.runtime.research_sources import gap

        rows = complete() + [gap(WEB, "SEC / IR", "SOURCE_CONFIG_INVALID", observed_at=clock("13:40"))]
        r, c = display(rows)
        self.assertEqual(c["reviewed"], 15)
        self.assertIn(dict(channel=WEB, stage="failure"), c["routes"])
        self.assertEqual(c["state"], "uncovered")

    def test_source_review_blind_and_refresh_are_separate_and_time_bounded(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        p = proposal(Path(folder.name))
        self.addCleanup(p.b.close)
        approve(p)
        source = clock("13:12")
        cutoff = clock("13:13")
        engine = Engine(p.b, "2026-12-22", "2026-12-29")
        service.preview(engine, p.b.latest("selection", cutoff), cutoff)

        def work(when, symbol="UNIT"):
            return briefs.queue(
                p.b, clock(when), limit=0, event_scope=(symbol, instant(source), instant(cutoff))
            )["event_work"]

        before = p.b.verify()
        self.assertEqual(
            [work(t)[0]["stage"] for t in ("13:13", "13:15", "13:17", "13:19")],
            ["awaiting_review", "awaiting_blind_votes", "final_review", "refresh"],
        )
        self.assertEqual(work("13:17", "OTHER"), [])
        after = desk.project(p.b, at=clock("13:19"))["research"]
        self.assertEqual(after["event_status"]["coverage"]["work"][0]["stage"], "refresh")
        self.assertEqual(after["event_status"]["rows"], [])
        prior = desk.project(p.b, at=cutoff)["research"]
        self.assertEqual(prior["event_status"]["coverage"]["work"][0]["stage"], "awaiting_review")
        self.assertEqual(after["version"], prior["version"])
        self.assertEqual(p.b.verify(), before)
