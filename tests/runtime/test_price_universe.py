"""A dated research list grants neither current picks nor minute or score access."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, decode, digest
from trading_system.runtime import desk, price_universe, workspace
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from trading_system.runtime.metrics import report
from trading_system.runtime.replay_request import ReplayRequest
from trading_system.shadow_exchange import store_new
from test_application import FIRST, LAST, SETTINGS, fill


def stamp(day, hour):
    return et(day, hour).isoformat()


class PriceList(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.root = workspace.private(self.home / "archive")
        self.now = et(LAST, "16:03")
        self.known = stamp(FIRST, "13:02")
        issued = stamp(FIRST, "12:58")
        until = stamp("2026-12-01", "00:00")
        pin = "a" * 64
        run = "run-" + "a" * 32
        self.index = self.root / ("verified-" + run + ".json")
        self.doc = dict(
            receipt="b" * 64,
            projection="c" * 64,
            run_id=run,
            plan=["plan.json", pin],
            verified_at=self.known,
        )
        store_new(self.index, canonical(self.doc))
        record = dict(
            run_id=run,
            projection=self.doc["projection"],
            sealed=stamp(FIRST, "13:01"),
            versions=dict(data=pin),
        )
        manifest = dict(
            receipt_sha256=self.doc["receipt"], valid_until=until, as_of=issued, review=dict(batch="R")
        )
        self.release = ({}, self.root / run, manifest, None, record)
        self.data = dict(
            plan=dict(list_version="v1", effective_session=FIRST, market="BBB", sector={"测试数据": "CCC"}),
            groups={"AAA": "测试数据", "DDD": "测试数据", "EEE": "测试数据"},
            review=dict(purpose="candidate_review", batch="R", as_of=issued, valid_until=until),
            scores={"AAA": {"total": 123.45}},
            screen={"status": "unknown"},
        )
        self.saved = selection("FFF", "BBB", "GGG", ["HHH"], minutes=6)
        self.patch_release = patch.object(price_universe, "pinned_release", return_value=self.release)
        self.patch_plan = patch.object(price_universe, "load_plan", return_value=self.data)
        self.source = self.patch_release.start()
        self.plan = self.patch_plan.start()
        self.addCleanup(self.patch_release.stop)
        self.addCleanup(self.patch_plan.stop)

    def options(self):
        return price_universe.available(self.root, self.now.isoformat(), self.saved)

    def test_pin_expiry_parent_and_list_scope(self):
        view = self.options()
        self.plan.assert_called_with(self.root / "plan.json", "a" * 64, self.known)
        self.assertEqual(sorted(view["choices"]), ["AAA", "DDD", "EEE"])
        hidden = price_universe.available(self.root, self.now.isoformat(), SETTINGS)
        self.assertEqual(hidden, {})
        self.assertNotIn(b"123.45", canonical(view))
        self.assertFalse(view["scope"]["trading_approved"])
        self.assertNotIn("screen", view)
        self.assertEqual(
            price_universe.available(self.root, stamp(FIRST, "13:01"), None), dict(gap="LIST_UNAVAILABLE")
        )
        self.source.return_value = None
        self.assertNotIn("pin", self.options())
        self.source.return_value = self.release
        for change in (
            dict(receipt="d" * 64),
            dict(run_id="run-invalid"),
            dict(projection="f" * 64),
            dict(plan=["../../outside", "a" * 64]),
            dict(plan=["plan.json", "b" * 64]),
        ):
            self.index.write_bytes(canonical(dict(self.doc, **change)))
            self.assertNotIn("pin", self.options())
        self.index.write_bytes(canonical(self.doc))
        self.data["review"]["purpose"] = "other"
        self.assertNotIn("pin", self.options())

    def test_separate_group_resists_injection_and_never_changes_default(self):
        book = Book(self.home / "local", "local")
        self.addCleanup(book.close)
        book.select(stamp(FIRST, "11:00"), **self.saved)
        before = book.verify()
        requests = ReplayRequest(self.home, self.root, True, lambda: self.now, Event())
        self.addCleanup(requests.close)
        opts = requests.options()
        body = dict(
            symbol="AAA", last=LAST, version=opts["version"], price_list=opts["price_list"]["pin"]
        )
        for change in (
            dict(symbol="CCC"),
            dict(symbol="FFF"),
            dict(symbol="ZZZZ"),
            dict(sector="YYY"),
            dict(price_list=None),
        ):
            with self.assertRaises(ValueError):
                requests.start(dict(body, **change))
        self.source.return_value = None
        with self.assertRaisesRegex(ValueError, "PRICE_LIST_CHANGED"):
            requests.start(body)
        self.source.return_value = self.release
        self.assertFalse((self.home / "replays").exists())
        with patch.object(
            workspace.research_sources, "reader_records", side_effect=AssertionError("reader called")
        ):
            run = requests.start(body)["run"]
            requests.close()
        status = requests.options()["task"]
        self.assertEqual(status["status"], "done", status)
        self.assertTrue(status["daily_only"])
        self.assertIn(
            dict(run=run, symbol=SETTINGS["symbol"], last=status["last"], daily_only=True),
            desk._run_inventory(self.home)[1],
        )
        folder = self.home / "replays" / run
        plan = decode((folder / "plan.json").read_bytes())
        self.assertEqual(plan["settings"], SETTINGS)
        self.assertEqual(plan["initialization"]["price_study"], opts["price_list"]["scope"])
        self.assertNotIn(b"123.45", canonical(plan))
        self.assertFalse((self.home / "latest.json").exists())
        trial = workspace.read_report(self.home, run)
        self.assertEqual(trial["counts"]["planned"], 0)
        self.assertFalse(trial["counts"]["daily"])
        self.assertEqual(trial, workspace.replay(self.home, run, resume=True))
        self.assertFalse((self.home / "latest.json").exists())
        self.assertEqual(book.verify(), before)
        self.assertEqual(book.latest("selection", self.now.isoformat()), self.saved)
        self.assertIn("日卡截止时名单尚未核验", (folder / "evaluation.md").read_text())

    def test_known_after_close_blocks_first_day_then_daily_flows_without_minutes(self):
        b = Book(self.home / "fixture", "fixture")
        self.addCleanup(b.close)
        at = stamp(LAST, "23:59:59")
        b.select(stamp(FIRST, "00:00"), **SETTINGS)
        scope = self.options()["scope"]
        e = Engine(b, FIRST, LAST, initialization={"price_study": scope})
        fill(e)
        e.run()
        r = report(b, FIRST, LAST, at)
        self.assertEqual(r["counts"]["settled"], 1)
        self.assertEqual(r["counts"]["planned"], 0)
        self.assertEqual(r["days"][0]["gaps"], ["LIST_NOT_AVAILABLE_YET"])
        self.assertFalse(b.latest("slot", at))
        self.assertFalse(b.latest("checkpoint", self.known))
        self.assertEqual(e._list_gap(scope["valid_until"]), "LIST_EXPIRED")
        d = desk.project(b, at=at, day=LAST)
        self.assertEqual(d["card"]["version"], r["days"][-1]["card"])
        self.assertEqual(d["card"]["mu_id"], r["days"][-1]["mu_id"])
        self.assertEqual(d["navigation"], [])
        self.assertEqual(r["live_shadow_days"], 0)
        self.assertEqual(digest(canonical(d["active_settings"])), digest(canonical(SETTINGS)))

    def _restricted(self, symbol, status, *, known=None, expiry=None, withdraw=None, resume=False):
        import test_research_runtime as source

        b = Book(self.home / "fixture", "fixture")
        self.addCleanup(b.close)
        b.select(stamp(FIRST, "00:00"), **SETTINGS)
        e = Engine(b, FIRST, LAST, initialization={"price_study": self.options()["scope"]})
        fill(e, n=0)
        article = source.article(
            symbols=[symbol],
            published_at=stamp(FIRST, "12:00"),
            first_seen_at=stamp(FIRST, "12:01"),
            body_seen_at=stamp(FIRST, "12:02"),
            first_knowable_at=stamp(FIRST, "12:03"),
            available_at=stamp(FIRST, "12:04"),
        )
        row = dict(
            kind="listing",
            symbol=symbol,
            article_refs=[source.ref(article)],
            status_ref=source.ref(article),
            by="author",
            status=status,
            exchange="NYSE",
            instrument="common",
            available_at=known or stamp(FIRST, "12:09"),
        )
        if expiry:
            row["valid_until"] = expiry
        records = source.checked(article) + source.checked(row)
        if withdraw:
            records.append(dict(records[-1], decision="rejected", available_at=withdraw))
        if resume:
            records += source.checked(
                dict(
                    row,
                    status="active",
                    valid_until=stamp("2026-12-01", "00:00"),
                    available_at=stamp("2026-11-29", "14:00"),
                )
            )
        with b.transaction():
            for item in records:
                e.feed.put(
                    dict(kind="news", fixture=True, available_at=item["available_at"], record=item)
                )
        e.run(through=stamp(LAST, "16:10"))
        return b, b.read("daily", LAST)

    def test_halted_peer_vetoes_fit_label_and_page(self):
        b, d = self._restricted("DDD", "halted")
        end = stamp(LAST, "16:05")
        self.assertIn("INACTIVE_MEMBER", d["gaps"])
        self.assertEqual(d["inactive_peers"], ["DDD"])
        self.assertFalse(d["issued"])
        self.assertIsNone(b.latest("fit_review", end))
        self.assertFalse(b.recorded("daily", LAST, end))
        view = desk.project(b, at=end, day=LAST)
        self.assertFalse(view["activated"])
        self.assertIsNone(view["card"])
        self.assertEqual(view["inactive_peers"], ["DDD"])

    def test_delisting_after_fit_before_v1_stops_reuse(self):
        b, d = self._restricted("EEE", "delisted", known=stamp("2026-11-29", "18:30"))
        self.assertIsNotNone(b.latest("fit_review", stamp("2026-11-29", "18:00")))
        self.assertFalse(d["issued"])
        self.assertIn("INACTIVE_MEMBER", d["gaps"])

    def test_peer_expiry_at_activation_keeps_original_card_but_does_not_issue(self):
        b, d = self._restricted("EEE", "active", expiry=stamp(LAST, "09:00"))
        self.assertTrue(d["checkpoint"]["eligible"])
        self.assertFalse(d["issued"])
        self.assertIn("INACTIVE_MEMBER", d["gaps"])
        self.assertIsNone(desk.project(b, at=stamp(LAST, "10:00"), day=LAST)["card"])

    def test_peer_withdrawal_after_v2_blocks_activation(self):
        b, d = self._restricted(
            "EEE", "active", expiry=stamp("2026-12-01", "00:00"), withdraw=stamp(LAST, "08:59")
        )
        self.assertTrue(d["checkpoint"]["eligible"])
        self.assertFalse(d["issued"])
        self.assertIn("INACTIVE_MEMBER", d["gaps"])

    def test_separately_reviewed_resumption_before_v1_allows_original_group(self):
        b, d = self._restricted("DDD", "halted", resume=True)
        self.assertTrue(d["issued"], d["gaps"])
        self.assertEqual(d["settings"], SETTINGS)
        self.assertTrue(b.recorded("daily", LAST, stamp(LAST, "16:05")))
        self.assertFalse(b.latest("event", stamp(LAST, "16:05")))
        self.assertEqual(b.latest("agent3_review", stamp(LAST, "16:05"))["records"], 0)

    def test_activation_after_missed_v1_and_v2_still_explains_absent_card(self):
        b = Book(self.home / "fixture", "fixture")
        self.addCleanup(b.close)
        b.select(stamp(FIRST, "00:00"), **SETTINGS)
        scope = dict(self.options()["scope"], available_at=stamp(LAST, "08:35"))
        e = Engine(b, FIRST, LAST, initialization=dict(price_study=scope))
        fill(e, n=0)
        e.run(through=stamp(LAST, "10:00"))
        d = b.read("daily", LAST)
        self.assertFalse(d["issued"])
        self.assertEqual(d["gaps"], ["LIST_NOT_AVAILABLE_YET"])

    def test_list_drops_prices_not_interruption_markers(self):
        from datetime import timedelta
        from trading_system.runtime.inputs import Feed
        from trading_system.runtime.restrictions import trade_spans

        local = Book(self.home / "local", "local")
        journal = Book(self.home / "replay", "replay")
        for obj in (local, journal):
            self.addCleanup(obj.close)
        source, study = Feed(local), Feed(journal)
        originals = []
        for i, flag in enumerate(("halted", "resumed", "trading")):
            begin = et(LAST, "11:02") + timedelta(minutes=i)
            rec = dict(
                kind="minute",
                symbol="AAA",
                source="anonymous",
                day=LAST,
                start=begin.isoformat(),
                end=(begin + timedelta(minutes=1)).isoformat(),
                available_at=(begin + timedelta(minutes=1, seconds=1)).isoformat(),
                halt_status=flag,
                open=73,
                high=75,
                low=71,
                close=72,
                volume=22,
            )
            source.put(rec)
            originals.append(digest(canonical(rec)))
        now = self.now.isoformat()
        self.assertEqual(study.copy_observed(local, SETTINGS, now, daily_only=True), dict(interruption=2))
        self.assertEqual(study.copy_observed(local, SETTINGS, now, daily_only=True), {})
        self.assertFalse(trade_spans(study, "AAA", LAST, stamp(LAST, "11:03")))
        self.assertEqual(len(trade_spans(study, "AAA", LAST, stamp(LAST, "11:04"))), 1)
        self.assertEqual(trade_spans(study, "AAA", LAST, now), trade_spans(source, "AAA", LAST, now))
        self.assertEqual(len(trade_spans(study, "AAA", LAST, now)), 2)
        records = [decode(r[0]) for r in journal.conn.execute("SELECT data FROM inputs ORDER BY rowid")]
        self.assertEqual([r["original"] for r in records], originals[:2])
        self.assertFalse(any(set(r) & {"open", "high", "low", "close", "volume"} for r in records))
        self.assertTrue(all(r["kind"] == "interruption" for r in records))
        with self.assertRaisesRegex(ValueError, "INTERRUPTION_ONLY"):
            source.put(records[0])
        with self.assertRaisesRegex(ValueError, "INTERRUPTION_ONLY"):
            study.put(dict(records[0], close=42))

    def test_interruption_is_absent_from_daily_score_and_visible_as_a_gap(self):
        from trading_system.runtime import result

        b = Book(self.home / "fixture", "fixture")
        self.addCleanup(b.close)
        b.select(stamp(FIRST, "00:00"), **SETTINGS)
        e = Engine(b, FIRST, LAST, initialization=dict(price_study=self.options()["scope"]))
        fill(e, n=0)
        e.feed.put(
            dict(
                kind="minute",
                symbol="AAA",
                source="notice",
                day=LAST,
                fixture=True,
                start=stamp(LAST, "11:02"),
                end=stamp(LAST, "11:03"),
                available_at=stamp(LAST, "11:04"),
                halt_status="halted",
            )
        )
        at = stamp(LAST, "16:10")
        e.run(through=at)
        before = result.project(b, stamp(LAST, "11:03"), symbol="AAA", day=LAST)
        self.assertIsNone(before["reason"])
        data = result.project(b, at, symbol="AAA", day=LAST)
        self.assertEqual(data["status"], "pending")
        self.assertEqual(data["reason"], "DAY_INTERRUPTED")
        self.assertIsNone(data["prices"])
        self.assertTrue(all(p["actual_bps"] is None for p in data["points"]))
        r = report(b, FIRST, LAST, at)
        self.assertEqual(r["intraday"]["model"]["n"], 0)
        self.assertIn("DAY_INTERRUPTED", r["days"][-1]["gaps"])
        self.assertEqual(r["counts"]["daily"], 1)

    def test_original_published_release_must_match_its_receipt(self):
        release = workspace.private(workspace.private(self.root / "previous") / self.doc["run_id"])
        record = dict(
            run_id=release.name,
            receipt_sha256=self.doc["receipt"],
            review=dict(sha256=self.doc["projection"]),
        )
        p = release / "manifest.json"
        pin = store_new(p, canonical(record))
        self.index.write_bytes(canonical(dict(self.doc, published=["previous", pin])))
        self.assertIn("pin", self.options())
        p.write_bytes(canonical(dict(record, receipt_sha256="d" * 64)))
        self.assertNotIn("pin", self.options())
        self.index.write_bytes(canonical(dict(self.doc, published=["previous", digest(p.read_bytes())])))
        self.assertNotIn("pin", self.options())
