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
