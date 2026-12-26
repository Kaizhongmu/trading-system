"""Exercise the scheduled clock through weekend preparation, opening and issuance."""
from datetime import timedelta
from math import log, sin
from unittest import TestCase
from unittest.mock import patch

from trading_system.runtime import desk, result, service, guard
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import et
from trading_system.runtime.inputs import names

import test_refresh as samples

CFG, FRI = samples.CFG, samples.FRI
SUN, MON = "2026-12-27", "2026-12-28"
MISSING = "2026-12-22"
OTHER = selection("DDD", "BBB", "CCC", ["AAA"])


class Session:
    def __init__(self, *, missing=False):
        case = self.case = samples.Daily()
        case.setUp()
        self.b = case.b
        self.now = et(FRI, "23:59")
        self.gap = None
        put = case.feed.put

        def take(row):
            if missing and row["day"] == MISSING and row["symbol"] == "BBB":
                self.gap = row
                return
            return put(row)

        with patch.object(case.feed, "put", side_effect=take):
            self.engine = case.prepared_engine(lambda: self.now)
        self.home = case.home
        self.run(FRI, "prepare", "friday")

    def close(self):
        self.case.doCleanups()

    def run(self, day, name, part=""):
        e = self.engine
        task = next(t for t in e.tasks(day, CFG) if t.name == name and t.part == part)
        self.now = task.when + timedelta(milliseconds=377)
        e.execute(task)
        return task

    def screen(self, *, quick=False):
        return desk.display(
            self.home, {"view": ["current"]} if quick else {}, None, lambda: self.now, "local"
        )

    def preview(self):
        self.now += timedelta(seconds=2)
        service.preview(self.engine, CFG, self.now.isoformat())

    def supply(self):
        self.now += timedelta(seconds=1)
        self.case.feed.put(dict(self.gap, available_at=self.now.isoformat()))
        self.preview()

    def prepare(self, *, late=False):
        self.run(SUN, "prepare", "v1")
        at = et(MON, "08:30")
        for i, key in enumerate(names(CFG)[:3]):
            received = at + timedelta(microseconds=int(late and i == 2))
            self.case.feed.put(
                dict(
                    kind="pre",
                    symbol=key,
                    day=MON,
                    source="anonymous",
                    available_at=received.isoformat(),
                    observed_at=et(MON, "08:28").isoformat(),
                    pre_bps=[18, 13, -88][i],
                    pre_volume=321,
                )
            )
        self.run(MON, "prepare", "v2")

    def issue(self):
        self.run(MON, "activate")
        start = et(MON, "09:30")
        for i in range(8):
            end = start + timedelta(minutes=i + 1)
            for j, symbol in enumerate(names(CFG)[:3]):
                price = 75 + j + sin(i * 0.12 + j) * 0.1
                self.case.feed.put(
                    dict(
                        kind="minute",
                        day=MON,
                        start=(end - timedelta(minutes=1)).isoformat(),
                        end=end.isoformat(),
                        symbol=symbol,
                        source="anonymous",
                        available_at=(end + timedelta(seconds=2)).isoformat(),
                        open=price - 0.003,
                        close=price,
                        low=price - 0.005,
                        high=price + 0.007,
                        volume=103,
                        vwap=price,
                        spread_bps=1.0,
                        slippage_bps=0.5,
                    )
                )
        for i in range(4):
            self.run(MON, "slot", str(i))

    def hold_other(self):
        self.now = et(MON, "16:01:04")
        stamp = self.now.isoformat()
        self.b.select(stamp, **OTHER)
        self.b.once(
            "test-cover",
            stamp,
            lambda: guard.trip(self.b, stamp, "PART1", OTHER["symbol"], ["T16_COVERAGE_ID"]),
        )


class Opening(TestCase):
    def begin(self, **kw):
        s = Session(**kw)
        self.addCleanup(s.close)
        return s

    def test_maturity_and_restart_read_the_version_indicated_before_open(self):
        for late in (True, False):
            with self.subTest(sector_late=late):
                s = self.begin()
                friday = s.screen()["prepared"]
                self.assertIsNone(friday["opening"]["picked"])
                s.prepare(late=late)
                prep = s.screen()["prepared"]
                earlier = desk.project(s.b, at=(s.now - timedelta(microseconds=1)).isoformat())[
                    "prepared"
                ]
                self.assertEqual(earlier["revision"], "v1")
                self.assertEqual(len(earlier["opening"]["rows"]), 2)
                path = prep["opening"]
                self.assertEqual(path, s.screen(quick=True)["prepared"]["opening"])
                self.assertEqual([x["revision"] for x in path["rows"]], ["friday", "v1", "v2"])
                self.assertEqual(path["reasons"], ["NO_SECTOR_PRE"] if late else [])
                self.assertFalse(path["activated"])
                expect = earlier["card"] if late else prep["card"]
                self.assertEqual(path["picked"], expect["version"])
                self.assertNotEqual(path["rows"][-1]["id"], path["rows"][-2]["id"])
                self.assertEqual(
                    prep.get("fallback", prep)["evidence"]["attribution"]["terms"]["id"]["final"],
                    expect["mu_id"],
                )
                s.issue()
                actual = s.screen()
                self.assertEqual(actual["opening"], dict(path, activated=True))
                self.assertEqual(actual["card"], expect)
                self.assertEqual(actual["revision"], "v1" if late else "v2")
                book = Book(s.home / "local", "local", readonly=True)
                try:
                    at = s.now.isoformat()
                    for i in range(4):
                        r = result.project(book, at, day=MON, symbol="AAA", slot=i)
                        self.assertEqual(r["card_version"], path["picked"])
                        self.assertEqual(r["opening"], actual["opening"])
                        if i == 0:
                            self.assertEqual(r["status"], "mature")
                            leg = r["points"][0]
                            move = 10000 * log((75 + sin(0.84) * 0.1) / (75 + sin(0.12) * 0.1))
                            self.assertAlmostEqual(leg["actual_bps"], move)
                            self.assertAlmostEqual(
                                leg["model"]["error_bps"], move - leg["model"]["mean_bps"]
                            )
                finally:
                    book.close()

    def test_original_gap_survives_receipt_then_new_trial_and_v1_succeed(self):
        s = self.begin(missing=True)
        s.preview()
        expected = [dict(day=MISSING, symbols=["BBB"])]
        view = s.screen()
        self.assertEqual(view["provisional_missing"], expected)
        first = view["prepared"]
        self.assertIsNone(first["card"])
        self.assertEqual(first["missing"], expected)
        self.assertTrue(all(r["id"] is None for r in first["opening"]["rows"]))
        s.supply()
        view = s.screen()
        self.assertEqual(view["prepared"], first)
        self.assertTrue(view["provisional_basis"]["attribution"])
        self.assertFalse(view["provisional_missing"])
        s.run(SUN, "prepare", "v1")
        sunday = s.screen()["prepared"]
        self.assertEqual(sunday["card"]["version"], sunday["opening"]["picked"])
        self.assertEqual(sunday["card"]["mu_id"], view["provisional"]["mu_id"])

    def test_locked_configuration_remains_independent_of_pending_selection(self):
        s = self.begin()
        s.prepare(late=True)
        version = s.screen()["prepared"]["opening"]["picked"]
        s.b.select(s.now.isoformat(), **OTHER)
        for quick in (False, True):
            current = s.screen(quick=quick)
            self.assertTrue(current["lock_changed"])
            self.assertIsNone(current["prepared"])
        s.run(MON, "activate")
        active = s.screen()
        self.assertEqual(active["card"]["version"], version)
        self.assertFalse(active["lock_changed"])
        s.hold_other()
        held = s.screen()
        self.assertEqual(held["card"]["version"], version)
        self.assertIn("HOLD_PART1", held["provisional_holds"])
        self.assertIsNone(held["provisional"])

    def test_withdrawal_suppresses_both_versions_before_and_after_activation(self):
        s = self.begin()
        s.prepare()
        stamp = s.now.isoformat()
        s.b.once("test-hold", stamp, lambda: guard.trip(s.b, stamp, "PART1", "AAA", ["T16_COVERAGE_ID"]))
        before = s.screen()["prepared"]
        self.assertIn("HOLD_PART1", before["holds"])
        self.assertIsNone(before["card"])
        self.assertNotIn("fallback", before)
        s.run(MON, "activate")
        after = s.screen()
        self.assertFalse(after["activated"])
        for route in (before["opening"], after["opening"]):
            self.assertIsNone(route["picked"])
            self.assertTrue(all(r["id"] is None for r in route["rows"]))

    def test_no_trial_can_replace_a_missed_or_refused_opening(self):
        for missing in (True, False):
            with self.subTest(missing=missing):
                s = self.begin(missing=missing)
                s.prepare(late=True)
                s.preview()
                self.assertIsNotNone(s.screen()["provisional"])
                if missing:
                    s.run(MON, "activate")
                else:
                    s.now = et(MON, "09:30")
                for quick in (False, True):
                    view = s.screen(quick=quick)
                    self.assertFalse(view["activated"])
                    self.assertIsNone(view["provisional"])
                    self.assertIsNone(view["provisional_basis"])
                    self.assertIsNone(view["prepared"])
                if not missing:
                    continue
                s.now = et(MON, "09:45")
                s.b.select(s.now.isoformat(), **dict(CFG, symbol="EEE", market="FFF", sector="GGG"))
                for quick in (False, True):
                    view = s.screen(quick=quick)
                    self.assertEqual(view["active_settings"], CFG)
                    self.assertEqual(view["selection"]["symbol"], "EEE")
                    self.assertEqual(view["day_missing"], [dict(day=MISSING, symbols=["BBB"])])
                    self.assertEqual(view["day_cutoff"], et(SUN, "23:59").isoformat())
                    self.assertFalse(view["day_issued"])

    def test_local_slot_without_activation_never_supplies_the_preopen_trial(self):
        s = self.begin()
        s.prepare(late=True)
        s.preview()
        trial = s.screen()
        self.assertGreater(trial["provisional"]["sigma_day"], 0)
        s.run(MON, "slot", "0")
        for _ in range(2):
            r = desk.display(s.home, dict(day=[MON], slot=["0"]), None, lambda: s.now, "local")
            self.assertIsNone(r["market"])
            self.assertIsNone(r["provisional"])
            self.assertIsNone(r["provisional_basis"])
            self.assertIsNone(r["live"]["prediction"]["mean_bps"])
            self.assertFalse(r["activated"])
            self.assertEqual(trial["research"]["version"], r["research"]["version"])
