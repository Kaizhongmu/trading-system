"""Read synthetic controls alongside the draft and the independently sealed close."""
from copy import deepcopy
import unittest
from unittest.mock import patch

import test_close_log as closing
import test_daily_capture as fixtures
import test_forward_projection as draft
from desktop import close_log, forward_projection as view
from trading_system import daily_capture as dc, forward_session as fs, live_book


class ControlsProjection(unittest.TestCase):
    def setUp(self):
        self.case = closing.Closing()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.close()
        self.args = self.case.args
        self.base = self.case.src
        self.base.args["anchor"] = self.args["anchor"]

    def freeze(self, options, now, prices):
        self.case.clock = now
        screen = dict(directory="b"*64, status="unknown", issues=["STALE_BATCH"], source_sealed_at=now)
        inputs = dict(prices=prices, plan=dict(market=options["market"], list_version="test"))
        with patch.object(fs, "load_plan", return_value=inputs), \
             patch.object(fs, "_venues", return_value=options["exchange"]), \
             patch.object(fs, "_screen", return_value=screen), patch.object(dc, "timestamp", return_value=now):
            proof = fs.capture_controls(self.args["book"], self.args["seals"], anchor=self.args["anchor"],
                        path=self.args["path"], pin=closing.PIN, target=options["target"],
                        calendar_available_at=options["calendar_available_at"])
        self.args["anchor"] = proof["anchor"]
        return proof

    def test_actual_writer_preserves_draft_and_night(self):
        old = view.project(**self.base.args)
        options = dict(market="SPY", exchange={"X":"NYSE"}, target=draft.START,
                       calendar_available_at=draft.CLOCK)
        proof = self.freeze(options, draft.AT, self.base.args["prices_root"])
        self.assertEqual(proof["kind"], "daily_anchor")
        self.base.args["anchor"] = proof["anchor"]
        self.assertEqual(view.project(**self.base.args), old)
        self.base.reject("SAFETY", confirmation=proof)
        self.case.clock = closing.NIGHT
        night = close_log.record_night(**self.args)
        self.args["anchor"] = night["anchor"]
        result = close_log.verify_night(**self.args, night=night)
        self.assertEqual((result["status"],result["day_credit"]), ("NO_PREDICTION",0))

    def series(self):
        fixture = fixtures.CaptureTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        with patch.dict(fixture.history, {s:fixtures.quote(s,(21,22),fixtures.NOW) for s in ("X","Y")}):
            self.freeze(fixtures.ARGS,fixtures.NOW,fixture.root)
        proof = self.freeze(fixtures.ARGS,fixtures.NOW,fixture.root)
        for stamp in (fixtures.OPEN,fixtures.LATER):
            self.case.clock = stamp
            with patch.object(dc,"timestamp",return_value=stamp):
                receipt = fs.reconcile_controls(self.args["book"], self.args["seals"], anchor=self.args["anchor"],
                                                confirmation=proof, prices=fixture.root)
            self.args["anchor"] = receipt["anchor"]
        rows = live_book.read(self.args["book"],anchor=self.args["anchor"])
        self.assertEqual([x["kind"] for x in rows[-4:]],["daily_plan","daily_anchor","daily_gap","daily_outcome"])
        return rows

    def test_scoped_gap_and_outcome_cannot_replace_evidence(self):
        rows = self.series()
        self.assertEqual(view._latest(rows), view._latest(rows[:-4]))
        for bad in (rows+rows[-1:], rows[:-3]+rows[-2:], rows[:-4]+rows[-1:]):
            with self.assertRaises(ValueError):
                view._latest(bad)
        for i,key,value in ((-1,"freeze_ref",dc._pin(rows[-4])),(-1,"mature_keys",[]),
                            (-3,"scope","c"*64),(-3,"changed_keys",[]),(-4,"day_credit",False)):
            bad = deepcopy(rows)
            bad[i]["data"][key] = value
            with self.assertRaises(ValueError):
                view._latest(bad)
        for i,key,value in ((-2,"recorded_at",fixtures.NOW),(-3,"recorded_at",fixtures.OPEN),
                            (-1,"key","e"*64),(-1,"kind","daily_gap")):
            bad = deepcopy(rows)
            bad[i][key] = value
            with self.assertRaises(ValueError):
                view._latest(bad)

    def test_raw_daily_floor_after_early_close(self):
        rows = self.series()
        def observed(when):
            altered = deepcopy(rows)
            record = altered[-1]["data"]["outcome"]["entries"]["X"]["result"]
            record["source"]["available_at"] = "2026-12-24T" + when + "-05:00"
            return view._latest(altered)
        for when in ("13:01:00", "15:59:59.999999"):
            with self.assertRaisesRegex(ValueError, "PROJECTION"):
                observed(when)
        self.assertEqual(observed("16:00:00"), view._latest(rows))

    def test_rehash_cannot_change_visible_scope_across_anchors(self):
        rows = self.series()[:-2]
        batch = rows[-1]["data"]["frozen"]
        result = batch["entries"]["X"]["result"]
        self.assertEqual(batch["exchange"]["X"], "NYSE")
        batch["exchange"]["X"] = "NASDAQ"
        day = view.benchmark._day(batch["target"])
        result["session"], = view.calendar_rows(day, day, exchange="NASDAQ",
                                                available_at=batch["calendar_available_at"])
        rows[-1]["data"]["frozen_sha256"] = dc._pin(batch)
        with self.assertRaisesRegex(ValueError, "PROJECTION"):
            view._latest(rows)

    def test_rehashed_invalid_batches(self):
        rows = self.series()
        for path,value in ((["eligible"],0),(["day_credit"],False),(["finished_at"],fixtures.OPEN),
                           (["entries","X","day_key"],"c"*64),(["entries","X","result","eligible"],0),
                           (["entries","X","result","source","available_at"],fixtures.LATER),
                           (["entries","X","result","horizons","open","zero_return","sigma_bps"],1)):
            bad = deepcopy(rows[:-2])
            data = bad[-1]["data"]
            item = data["frozen"]
            for field in path[:-1]:
                item = item[field]
            item[path[-1]] = value
            data["frozen_sha256"] = dc._pin(data["frozen"])
            with self.assertRaises(ValueError):
                view._latest(bad)
        bad = deepcopy(rows)
        old = rows[-3]["data"]["frozen"]["entries"]["X"]["result"]["source"]
        bad[-1]["data"]["outcome"]["entries"]["X"]["result"]["source"]["receipt_id"] = old["receipt_id"]
        with self.assertRaises(ValueError):
            view._latest(bad)
        for key,value in (("mature",1),("frozen_sha256","e"*64),("eligible",True),("mode","live")):
            bad = deepcopy(rows)
            bad[-1]["data"]["outcome"]["entries"]["X"]["result"][key] = value
            with self.assertRaises(ValueError):
                view._latest(bad)
