"""Exercise the closing receipt and deadline with disposable synthetic inputs only."""
from copy import deepcopy
from unittest.mock import patch
import unittest

import test_forward_projection as f
from desktop import close_log as log
from trading_system import forward_session, live_book, trading_clock
from trading_system.core import canonical, instant
from trading_system.shadow_exchange import store_new


PIN = "d" * 64
NIGHT = f.DAY + "T23:59:00-05:00"
OPEN = f.START + "T09:30:00-05:00"


def sample():
    return dict(plan_pin=PIN, target_session=f.DAY, calendar_available_at=f.CLOCK,
                close_at=f.DAY+"T16:00:00-05:00", next_open_at=OPEN,
                observed_at=f.AT, started_at=f.DAY+"T21:00:00Z", finished_at=f.AT,
                eligible=False, adjusted=False, published_at=None, day_credit=0,
                directory=dict(status="screened", resolved=True), rows={"X": dict(kind="equity")},
                counts=dict(total=1, arrived=0, cached=0, stale=1, with_revisions=0))


class Closing(unittest.TestCase):
    def setUp(self):
        x = f.Projection()
        x.setUp()
        self.addCleanup(x.doCleanups)
        self.src = x
        x.append("news_run", dict(x.manifest, admitted=0))
        x.seal(dict(f.safety(), plan_pin=PIN, day_credit=0))
        self.clock = f.AT
        self.report = sample()
        for obj, field, clock in (
                (live_book, "timestamp", lambda: self.clock),
                (trading_clock, "_now", lambda: instant(self.clock)),
                (forward_session, "timestamp", lambda: self.clock),
                (log, "audit_close", lambda *a, **k: deepcopy(self.report))):
            bind = patch.object(obj, field, side_effect=clock)
            bind.start()
            self.addCleanup(bind.stop)
        self.manual = patch.object(log, "_manual_proof")
        self.manual.start()
        self.addCleanup(self.manual.stop)
        self.args = dict(book=x.args["book"], seals=x.args["seals"], anchor=x.args["anchor"],
                         path=x.base/"local-plan", pin=PIN)

    def close(self):
        receipt = log.capture_close(**self.args, safety=self.src.args["confirmation"],
                                    calendar_available_at=f.CLOCK, update=["record", PIN])
        self.args.update(anchor=receipt["anchor"], confirmation=receipt)
        return log.verify_close(**self.args)

    def test_real_journal_required_even_with_the_right_plan(self):
        self.manual.stop()
        root = self.src.base
        plan = root/"local-plan"
        p = store_new(plan, canonical(dict(output="local")))
        run = root/"local"/"run"
        run.mkdir(mode=0o700, parents=True)
        journal = f.safety()["journal"]
        r = store_new(run/"receipt.json", canonical(dict(journal=journal, session=f.DAY)))
        record = dict(plan=[plan.name, p], run_id="run", verified_at=f.AT, receipt=r)
        update = ["proof", store_new(root/"proof", canonical(record))]
        body = dict(sample(), plan_pin=p)
        with patch.object(log, "verify_update") as verify:
            log._manual_proof(plan, update, f.safety(), body)
            verify.assert_called_once_with(root/"proof", update[1])
            replaced = f.safety()
            replaced["journal"]["expected_count"] += 1
            with self.assertRaisesRegex(ValueError, "CLOSE_JOURNAL"):
                log._manual_proof(plan, update, replaced, body)
            with self.assertRaisesRegex(ValueError, "CLOSE_UPDATE"):
                log._manual_proof(plan, update, f.safety(), dict(body, plan_pin=PIN))

    def test_no_autocredit_and_original_prefix(self):
        item = self.close()
        self.assertEqual(item["slots"]["expected"], 192)
        self.assertEqual(item["slots"]["missing"], 191)
        self.assertEqual(item["slots"]["withheld"], 1)
        self.assertEqual(item["day_credit"], 0)
        with self.assertRaisesRegex(ValueError, "MISSED_CHECKPOINT"):
            log.record_night(**self.args)
        self.clock = NIGHT
        night = log.record_night(**self.args)
        self.args["anchor"] = night["anchor"]
        result = log.verify_night(**self.args, night=night)
        self.assertEqual(result["status"], "NO_PREDICTION")
        self.assertIn("CLOSE_INPUT_INCOMPLETE", result["reasons"])
        self.assertNotIn("DIRECTORY_UNRESOLVED", result["reasons"])
        self.assertEqual(result["day_credit"], 0)
        self.assertEqual(result["checkpoint"]["version"], "v1")
        self.assertEqual(result["inputs"]["book"], self.args["confirmation"]["anchor"]["head"])
        self.clock = f.START + "T00:18:00-05:00"
        self.note()
        self.assertEqual(log.verify_night(**self.args, night=night), result)
        with self.assertRaisesRegex(ValueError, "MISSED_CHECKPOINT"):
            log.record_night(**self.args)

    def test_screen_completed_with_issues_is_not_a_clear_screen(self):
        self.report.update(directory=dict(status="screened", resolved=False))
        self.close()
        self.clock = NIGHT
        night = log.record_night(**self.args)
        self.args["anchor"] = night["anchor"]
        result = log.verify_night(**self.args, night=night)
        self.assertIn("DIRECTORY_UNRESOLVED", result["reasons"])
        self.report["directory"]["resolved"] = True
        with self.assertRaisesRegex(ValueError, "CLOSE_REPLAY"):
            log.verify_night(**self.args, night=night)

    def note(self):
        a = self.args
        a["anchor"] = live_book.append(a["book"], anchor=a["anchor"], kind="meter_note",
                                       identity="later", data={"day_credit": 0})

    def test_cutoff_excludes_records_from_same_minute_but_later(self):
        self.close()
        self.clock = f.DAY + "T23:59:01-05:00"
        self.note()
        with self.assertRaisesRegex(ValueError, "NIGHT_LATE_EVIDENCE"):
            log.record_night(**self.args)

    def test_replay_rejects_replacements(self):
        self.close()
        with self.assertRaisesRegex(ValueError, "CLOSE_PLAN"):
            log.verify_close(**dict(self.args, pin="e"*64))
        self.report["counts"].update(arrived=1, stale=0)
        with self.assertRaisesRegex(ValueError, "CLOSE_REPLAY"):
            log.verify_close(**self.args)

    def test_close_guard_and_input_binding(self):
        for change in [dict(eligible=True), dict(adjusted=True), dict(day_credit=False),
                       dict(started_at=f.DAY+"T20:58:00Z"), dict(next_open_at=f.AT),
                       dict(observed_at=f.CLOCK), dict(target_session=f.START),
                       dict(plan_pin="e"*64), dict(rows={"Y": dict(kind="equity")})]:
            self.report = dict(sample(), **change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.close()
        self.report = sample()
        self.close()

    def test_later_notes_cannot_replace_safety_witness(self):
        self.note()
        with self.assertRaisesRegex(ValueError, "CLOSE_SWEEP"):
            self.close()

    def test_night_rejects_unbound_reason_even_if_genuinely_sealed(self):
        self.close()
        self.clock = NIGHT
        a = self.args
        night = forward_session.night_gap(a["book"], a["seals"], anchor=a["anchor"],
                                          target=f.START, calendar_available_at=f.CLOCK,
                                          input_pins={"other": PIN}, reasons=["OTHER"])
        with self.assertRaisesRegex(ValueError, "NIGHT_REPLAY"):
            log.verify_night(**dict(a, anchor=night["anchor"]), night=night)

    def later_close(self, day, *, missing_only=False, pin=PIN):
        d = f.date.fromisoformat(day)
        current, = trading_clock.calendar_rows(d,d,available_at=f.CLOCK)
        nxt = f.date.fromisoformat(current["next_session"])
        upcoming, = trading_clock.calendar_rows(nxt,nxt,available_at=f.CLOCK)
        self.clock = day+"T22:30:00Z"
        self.report.update(plan_pin=pin,target_session=day,close_at=current["close_at"],next_open_at=upcoming["open_at"],
                           started_at=day+"T21:00:00Z",finished_at=self.clock,observed_at=self.clock)
        grid = [["X",instant(t).isoformat()] for t in f.slot_schedule(current,slot_minutes=2,as_of=self.clock)]
        withheld = int(not missing_only)
        data = dict(f.safety(),as_of=self.clock,plan_pin=pin,day_credit=0)
        data["journal"].update(session=day,expected_count=len(grid),missing=grid[withheld:],withheld=grid[:withheld])
        data["counts"].update(expected=len(grid),missing=len(grid)-withheld,withheld=withheld,observed=withheld)
        self.src.args["anchor"] = self.args["anchor"]
        self.args.pop("confirmation",None)
        self.args["pin"] = pin
        self.src.seal(data)
        self.args["anchor"] = self.src.args["anchor"]
        result = self.close()
        self.clock = day+"T23:59:00-05:00"
        return result

    def test_first_registered_close_advances_without_reset(self):
        self.later_close(f.START)
        night = log.record_night(**self.args)
        self.args["anchor"] = night["anchor"]
        result = log.verify_night(**self.args,night=night)
        self.assertEqual(result["checkpoint"]["target_session"],"2026-02-05")
        self.assertEqual(result["status"],"NO_PREDICTION")
        self.assertEqual(result["day_credit"],0)
        rows = live_book.read(self.args["book"],anchor=night["anchor"])
        self.assertEqual(result["inputs"]["registration"],log._pin(rows[0]))
        self.assertEqual(rows[0]["data"],f.draft())

    def test_weekend_points_replay_at_each_original_prefix(self):
        self.later_close("2026-02-06")
        friday = log.record_night(**self.args)
        self.args["anchor"] = friday["anchor"]
        self.clock = "2026-02-07T23:59:00-05:00"
        with self.assertRaisesRegex(ValueError,"MISSED_CHECKPOINT"):
            log.record_night(**self.args)
        self.clock = "2026-02-08T23:59:00-05:00"
        sunday = log.record_night(**self.args)
        self.args["anchor"] = sunday["anchor"]
        self.clock = "2026-02-09T08:30:00-05:00"
        with self.assertRaisesRegex(ValueError,"NIGHT_LATE_EVIDENCE"):
            log.record_night(**self.args)
        self.note()
        for night,version in ((friday,"friday"),(sunday,"v1")):
            item = log.verify_night(**self.args,night=night)
            self.assertEqual(item["checkpoint"]["version"],version)
            self.assertEqual(item["checkpoint"]["target_session"],"2026-02-09")
            self.assertEqual(item["day_credit"],0)
        self.report["observed_at"] = self.clock
        with self.assertRaisesRegex(ValueError,"CLOSE_REPLAY"):
            log.verify_night(**self.args,night=friday)

    def test_early_close_and_holiday_calendar(self):
        item = self.later_close("2026-11-27")
        self.assertEqual(item["slots"]["expected"],102)
        self.assertEqual(item["audit"]["close_at"],"2026-11-27T13:00:00-05:00")
        original = log.live_streak.summarize
        with patch.object(log.live_streak,"summarize",wraps=original) as run:
            night = log.record_night(**self.args)
        args = run.call_args.kwargs
        self.assertEqual((args["records"],args["first_day"],args["through"]),({},"2026-02-04","2026-11-27"))
        self.assertEqual(args["as_of"],item["audit"]["observed_at"])
        result = log.verify_night(**dict(self.args,anchor=night["anchor"]),night=night)
        self.assertEqual(result["checkpoint"]["target_session"],"2026-11-30")

    def test_later_close_cannot_hide_earlier_prediction_or_approved_registration(self):
        close = self.later_close("2026-02-05")
        base = live_book.read(self.args["book"],anchor=self.args["anchor"])
        for edit in (lambda d:d.update(valid_credit=True),lambda d:d.update(real_training_version="trained"),
                     lambda d:d.update(registration_digest="0"*64),lambda d:d.update(released=True),
                     lambda d:d["report"]["system"].update(total=1),lambda d:d.update(day_credit=1)):
            rows = deepcopy(base)
            edit(rows[0]["data"])
            with self.assertRaises(ValueError):
                log._context(rows,close,self.args["confirmation"])
        rows = deepcopy(base)
        earliest = next(r["data"] for r in rows if r["kind"]=="safety")
        earliest["counts"]["withheld"] = 0
        earliest["journal"]["withheld"].clear()
        with self.assertRaises(ValueError):
            log._context(rows,close,self.args["confirmation"])
        self.args["anchor"] = live_book.append(self.args["book"],anchor=self.args["anchor"],kind="checkpoint",
            identity="other",data=dict(status="PREDICTION",day_credit=0))
        with self.assertRaises(ValueError):
            log.record_night(**self.args)

    def test_two_closes_one_draft_no_backfill(self):
        self.later_close(f.START)
        first = log.record_night(**self.args)
        first_args,previous = dict(self.args),deepcopy(self.report)
        self.args["anchor"] = first["anchor"]
        self.later_close("2026-02-05",pin="a"*64)
        second = log.record_night(**self.args)
        self.args["anchor"] = first_args["anchor"] = second["anchor"]
        later = log.verify_night(**self.args,night=second)
        self.report = previous
        earlier = log.verify_night(**first_args,night=first)
        self.assertEqual(later["inputs"]["registration"],earlier["inputs"]["registration"])
        self.assertEqual(later["checkpoint"]["target_session"],"2026-02-06")
        self.assertEqual(earlier["checkpoint"]["target_session"],"2026-02-05")
        self.assertNotEqual(later["inputs"]["safety"],earlier["inputs"]["safety"])
        with self.assertRaisesRegex(ValueError,"NIGHT_SCOPE"):
            log.record_night(**first_args)

    def test_empty_grid_is_an_explicit_gap_not_an_observed_withholding(self):
        item = self.later_close(f.START,missing_only=True)
        self.assertEqual(item["slots"]["missing"],item["slots"]["expected"])
        self.assertEqual(item["slots"]["withheld"],0)
        night = log.record_night(**self.args)
        result = log.verify_night(**dict(self.args,anchor=night["anchor"]),night=night)
        self.assertIn("NO_OBSERVED_SLOTS",result["reasons"])
        self.assertEqual(result["status"],"NO_PREDICTION")
        self.assertEqual(result["day_credit"],0)

    def test_no_replacement_draft_even_if_individually_valid(self):
        self.src.append("registration",f.draft())
        self.args["anchor"] = self.src.args["anchor"]
        self.later_close(f.START)
        with self.assertRaisesRegex(ValueError,"NIGHT_REGISTRY"):
            log.record_night(**self.args)
