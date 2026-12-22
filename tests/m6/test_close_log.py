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
