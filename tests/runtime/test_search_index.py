"""Isolated Web Search receipts and existing research consumers. No model, online service or trading."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import instant
from trading_system.runtime import brief_material, research_sources, search_index, workspace
from trading_system.runtime.inputs import Feed
from trading_system.runtime.book import Book
from trading_system.runtime.research_evidence import ref, register
from test_research_runtime import clock, SETTINGS
from test_briefs import write


def reply(topic="SEC", *, when="13:09", status="index", details=None):
    default = [dict(title="Sample result", url="https://example.org/news")]
    return dict(
        topic=topic,
        request=dict(
            system2_search_query=[dict(q="Public question", domains=["example.org"])],
            n_results=4,
            n_tokens=1900,
        ),
        started_at=clock("13:07"),
        observed_at=clock(when),
        status=status,
        hits=(default if details is None else details) if status == "index" else [],
    )


class Index(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.folder = workspace.private(self.home / "inbox")
        self.book = Book(self.home / "journal", "fixture")
        self.addCleanup(self.book.close)
        self.book.select(clock("13:00"), **SETTINGS)
        self.feed = Feed(self.book)

    def send(self, *replies, at="13:15", name="release", fixture=True):
        file = write(
            self.folder / (name + search_index.SUFFIX),
            dict(schema="web-search/1", engine="Web Search", replies=list(replies), fixture=fixture),
        )
        return search_index.receive(self.feed, file, clock=lambda: clock(at))

    def visible(self, at="13:20"):
        t = clock(at)
        news, active, _, _, _, errors = register(
            self.feed.records("news", t), at=t, start=instant(clock("13:00"))
        )
        self.assertFalse(active)
        self.assertFalse(errors.get("ARTICLE_CHAIN_INVALID"))
        return news, search_index.display(self.book, t, news)

    def test_repeat_topics_first_seen_receipt_clock_restart_and_material_lookup(self):
        early, late = reply(), reply("Issuer IR", when="13:12")
        result = self.send(late, early)
        self.assertEqual(result["rows"], 1)
        self.assertEqual(self.visible("13:14"), ([], None))
        old, screen = self.visible()
        self.assertEqual(len(old), 1)
        self.assertEqual(instant(old[0]["transport_at"]), instant(clock("13:15")))
        self.assertEqual(old[0]["first_seen_at"], clock("13:09"))
        self.assertFalse(old[0]["usable"])
        self.assertIsNone(old[0]["body_seen_at"])
        self.assertEqual(screen["hits"], 2)
        self.assertEqual(screen["unique"], 1)
        self.assertEqual(screen["visible"], 1)
        first, second = screen["topics"][:2]
        self.assertEqual(first["results"][0]["lead"], second["results"][0]["lead"])
        self.assertTrue(first["results"][0]["added"])
        self.assertFalse(second["results"][0]["added"])
        a, available = brief_material.source(self.book, old[0]["ref"], clock("13:16"))
        self.assertEqual(ref(a), old[0]["ref"])
        self.assertEqual(instant(available), instant(clock("13:15")))
        self.assertEqual(a["topic"], "SEC")
        before = self.book.verify()
        self.assertEqual(self.send(late, early, at="13:17", name="copy")["status"], "duplicate")
        self.assertEqual(before, self.book.verify())
        self.assertEqual(self.send(reply(when="13:17"), at="13:18")["rows"], 0)
        self.assertEqual(self.visible()[0], old)
        with_book = Book(self.home / "journal", "fixture", readonly=True)
        try:
            self.assertEqual(search_index.display(with_book, clock("13:16"), old), screen)
            self.assertEqual(with_book.verify(), self.book.verify())
        finally:
            with_book.close()

    def test_same_title_distinct_address_and_unusable_result_are_not_collapsed(self):
        hits = [
            dict(title="Same", url="https://example.org/" + suffix)
            for suffix in ("one", "two", "search?q=term")
        ]
        self.send(
            reply(details=hits),
            reply("Breaking", status="blocked"),
            reply("Exchange", status="failed"),
            reply("Premarket", status="empty"),
            reply("DIGITIMES", status="unreadable"),
        )
        articles, data = self.visible()
        self.assertEqual((len(articles), data["unique"], data["attempted"], data["hits"]), (2, 2, 5, 3))
        states = {r["topic"]: r["status"] for r in data["topics"]}
        self.assertEqual(
            [states[t] for t in research_sources.WEB_TOPICS[:6]],
            ["index", "not_requested", "failed", "blocked", "empty", "unreadable"],
        )
        self.assertEqual(data["topics"][0]["unlinked"], ["Same"])
        self.assertNotIn("search?q", str(data))
        self.assertEqual(search_index.display(self.book, clock("13:20"), [])["visible"], 0)
        self.book.verify()

    def test_offsite_and_private_link_titles_never_reach_news_or_screen(self):
        results = [
            dict(title="Unrelated page", url="https://example.org.example.net/"),
            dict(title="Private page", url="https://user@example.org/"),
            dict(title="Accepted", url="https://press.example.org/notice"),
        ]
        self.send(reply(details=results))
        articles, data = self.visible()
        self.assertEqual([r["title"] for r in articles], ["Accepted"])
        self.assertEqual(data["topics"][0]["gaps"], ["SEARCH_SITE_MISMATCH"])
        self.assertEqual(data["topics"][0]["unlinked"], [])
        self.assertNotIn("Private page", str(data))
        self.assertNotIn("Unrelated page", str(self.book.latest(search_index.TOPIC, clock("13:20"))))
        self.book.verify()

    def test_unsafe_or_postdated_files_never_partially_import(self):
        base = self.book.verify()
        for wrong in [
            reply("Breaking", when="13:17"),
            reply("Other"),
            dict(reply("Exchange"), request=dict(reply()["request"], system2_search_query=[])),
            reply(),
            dict(reply("Exchange"), body="unsupported"),
        ]:
            with self.assertRaises(ValueError):
                self.send(reply(), wrong)
        with self.assertRaisesRegex(ValueError, "MIXED_DATA"):
            self.send(reply(), fixture=False)
        self.assertEqual(self.book.verify(), base)

    def test_automatic_inbox_propagates_only_current_index_entries(self):
        write(
            self.folder / ("initial" + search_index.SUFFIX),
            dict(schema="web-search/1", engine="Web Search", replies=[reply()], fixture=True),
        )
        with patch.object(workspace, "stamp", return_value=clock("13:15")):
            receipt = workspace.inbox(self.feed, self.home)
            self.assertEqual(receipt[0]["rows"], 1)
            self.assertEqual(workspace.inbox(self.feed, self.home), [])
        self.assertEqual(self.visible()[1]["batch"], receipt[0]["batch"])
        self.book.verify()

    def test_earlier_lead_preserves_issuer_and_edition_during_renewed_review(self):
        from test_briefs import Packets, report, run

        p = Packets()
        p.setUp()
        self.addCleanup(p.doCleanups)
        first = p.send("agent1")
        p.material()
        p.material(1)
        p.review(p.row(first, "13:06")["packet"])
        self.assertEqual(p.row(first, "13:12")["status"], "delivered")
        hits = [
            {"title": "sample" + str(i), "url": url}
            for i, url in enumerate(
                ("https://other.example.org/fiction0", "https://example.org/fiction1")
            )
        ]
        file = write(
            p.root / ("repeat" + search_index.SUFFIX),
            dict(schema="web-search/1", engine="Web Search", replies=[reply(details=hits)], fixture=True),
        )
        result = search_index.receive(p.f, file, clock=lambda: clock("13:14"))
        self.assertEqual(result["rows"], 0)
        news = run(p.f.records("news", clock("13:14")))
        self.assertEqual(len(news["trends"]), 1)
        current = search_index.display(p.b, clock("13:14"), news["news"])
        rows = current["topics"][0]["results"]
        self.assertEqual([r["lead"] for r in rows], p.articles)
        self.assertEqual([r["publisher"] for r in rows], ["unit0", "unit1"])
        p.articles = [r["lead"] for r in rows]
        for i in range(2):
            p.material(i, "13:15", body="update " + str(i))
        self.assertFalse(run(p.f.records("news", clock("13:15")))["trends"])
        corrected = report("agent1")
        corrected["readings"][0]["facts"] = ["New release"]
        key = p.send("agent1", corrected, "13:16")
        self.assertEqual(p.row(key, "13:17")["status"], "awaiting_review")
        p.b.verify()

    def test_distinct_publishers_cannot_select_each_others_proofs(self):
        from trading_system.runtime.subscription import web_lead

        hit = reply()["hits"][0]
        for i, source in enumerate(["Institute", "Unrelated"]):
            row = web_lead(
                dict(hit, publisher=source), "agent1", clock("13:01"), clock("13:0" + str(i + 2))
            )
            self.feed.put(dict(kind="news", fixture=True, record=row, available_at=clock("13:05")))
            self.assertEqual(self.send(reply(when="13:1" + str(i)), name=str(i))["rows"], 0)
            packet = self.visible()[1]
            if i == 0:
                self.assertEqual(packet["topics"][0]["results"][0]["lead"], ref(row))
                self.assertEqual(packet["topics"][0]["results"][0]["method"], "subscription_web")
            else:
                self.assertEqual(packet["unique"], 0)
                self.assertIn("SEARCH_ID_CONFLICT", packet["topics"][0]["gaps"])

    def test_headlines_hidden_for_sensitive_paths_and_counted_separately_out_of_window(self):
        hits = [
            dict(title="Disallowed", url="https://example.org/" + url)
            for url in ("login/private", "%6Cogin/secret", "page?access_token=not-real")
        ]
        hits.append(dict(title="Allowed", url="https://example.org/item"))
        self.send(reply(details=hits))
        articles, data = self.visible()
        self.assertEqual(data["current"], 1)
        self.assertNotIn("Disallowed", str(data))
        old = search_index.display(
            self.book, clock("13:20"), [dict(x, in_window=False) for x in articles]
        )
        self.assertEqual((old["current"], old["visible"]), (0, 1))
        self.assertFalse(old["topics"][0]["results"][0]["in_window"])

    def test_open_session_intake_visible_after_close_without_manual_refresh(self):
        from datetime import timedelta
        from unittest.mock import Mock
        from trading_system.runtime import service, desk
        from trading_system.runtime.clock import et

        day = "2026-12-28"
        now = et(day, "15:51")
        home = workspace.private(self.home / "isolated")
        b = Book(home / "local", "local")
        self.addCleanup(b.close)
        b.select((now - timedelta(seconds=5)).isoformat(), **SETTINGS)
        stages = ["15:54", "15:56", "16:00", "16:02", "16:55"]
        capture = {}

        def server(*args, stopped, notify, **kw):
            def advance(_):
                nonlocal now
                d = desk.project(b, at=now.isoformat())
                capture[now.strftime("%H:%M")] = (d.get("web_index") or {}).get("visible"), d[
                    "research"
                ].get("updates_pending")
                if not stages or kw["runtime"].get("error"):
                    stopped.set()
                    return
                now = et(day, stages.pop(0))
                if len(stages) == 4:
                    result = dict(
                        reply(),
                        started_at=et(day, "15:52").isoformat(),
                        observed_at=et(day, "15:53").isoformat(),
                    )
                    write(
                        home / "inbox" / ("news" + search_index.SUFFIX),
                        dict(schema="web-search/1", engine="Web Search", replies=[result]),
                    )

            notify.wait = advance
            return Mock()

        with patch.object(service, "now", side_effect=lambda: now), patch.object(
            workspace, "now", side_effect=lambda: now
        ), patch.object(service.signal, "signal"), patch.object(service, "server", side_effect=server):
            service.serve(home, 0, home / "unused", fetch=False, reader=False)
        self.assertEqual(capture["15:54"], (0, True))
        self.assertEqual(capture["16:00"], (1, False))
        self.assertEqual(capture["16:55"], (1, False))
        self.assertIsNone(b.latest("fault", now.isoformat()))
        self.assertEqual(len(list(b.rows(search_index.TOPIC, now.isoformat()))), 1)
        b.verify()

    def test_legacy_index_requires_proof_to_keep_unlinked_titles_and_screened_urls(self):
        from trading_system.core import canonical, digest

        hidden = dict(title="Restricted", url="https://example.org/login/secret")
        valid = dict(title="Index only", url="https://example.org/list?page=1")
        sensitive = dict(title="Profile", url="https://example.org/account/notice")
        hits = [hidden, valid, sensitive]
        response = reply(details=hits)
        bundle = dict(schema="web-search/1", engine="Web Search", replies=[response], fixture=True)
        key = digest(canonical(bundle))
        rows = [
            dict(title=item["title"], reason="NO_DIRECT_LINK", proof=digest(canonical(item)))
            for item in hits[:2]
        ]
        rows.append(dict(lead="legacy", added=True))
        part = dict(
            topic="SEC",
            links=rows,
            gaps=["NO_DIRECT_LINK"],
            status="index",
            started_at=clock("13:07"),
            observed_at=clock("13:09"),
        )
        old = dict(batch=key, at=clock("13:10"), original=key, unique=1, added=1, topics=[part])
        self.book.once(
            "web-search/" + key, old["at"], lambda: self.book.send(search_index.TOPIC, key, old)
        )
        article = dict(
            ref="legacy",
            method="web_search",
            channel="Web Search",
            title=sensitive["title"],
            status="lead",
            latest=True,
            usable=False,
            reference=dict(url=sensitive["url"], host="example.org"),
        )
        public = list(search_index.visible_news([article]))
        self.assertNotIn("reference", public[0])
        self.assertNotIn("Profile", str(public))
        self.assertIn("reference", article)
        view = lambda: search_index.display(self.book, clock("13:20"), [article])
        self.assertEqual(view()["visible"], 0)
        self.assertEqual(view()["topics"][0]["unlinked"], [])
        path = write(self.folder / ("original" + search_index.SUFFIX), bundle)
        self.assertEqual(view()["topics"][0]["unlinked"], ["Index only"])
        self.assertEqual(
            search_index.receive(self.feed, path, clock=lambda: clock("13:20"))["status"], "duplicate"
        )
        self.assertNotIn("Restricted", str(view()))
        path.chmod(0o644)
        self.assertFalse(view()["topics"][0]["unlinked"])
        self.assertEqual(self.book.latest(search_index.TOPIC, clock("13:20")), old)
        self.book.verify()

    def test_legacy_subscription_preserves_safe_positions_across_news_and_notes(self):
        from trading_system.runtime.subscription import web_lead

        titles = ["Release", "Account details", "Different release"]
        starts = ("notice/public", "account/notice", "accounts/public")
        urls = ["https://example.org/" + path for path in starts]
        items = [dict(title=t, url=u, publisher="Outlet", finding=t) for t, u in zip(titles, urls)]
        leads = [web_lead(item, "agent1", clock("13:00"), clock("13:01")) for item in items]
        checks = [dict(title=r["title"], article_ref=ref(r)) for r in leads]
        note = dict(
            role="agent1",
            status="awaiting_source_check",
            usable=False,
            at=clock("13:01"),
            items=items,
            checks=checks,
            overview="Account details",
            research=dict(excerpt=urls[1]),
        )
        news = [
            dict(r, status="lead", reference=dict(url=r["source_url"], host="example.org"), ref=ref(r))
            for r in leads
        ]
        shown = list(search_index.visible_news(news))
        (cleaned,) = search_index.visible_notes([note])
        self.assertEqual(cleaned["restricted_count"], 1)
        self.assertNotIn("Account details", str((shown, cleaned)))
        self.assertNotIn(urls[1], str((shown, cleaned)))
        self.assertEqual(cleaned["items"][1], {"status": "restricted"})
        for i in (0, 2):
            self.assertEqual(cleaned["checks"][i]["article_ref"], shown[i]["ref"])
            self.assertEqual(cleaned["items"][i], items[i])
            self.assertEqual(shown[i], news[i])
        self.assertEqual(note["items"][1]["url"], urls[1])
        for method in search_index.LEADS:
            old = dict(news[1], method=method)
            self.assertNotIn("reference", next(search_index.visible_news([old])))
            record = dict(old, method="reviewed_original", status="reviewed")
            self.assertEqual(next(search_index.visible_news([record]))["title"], titles[1])
