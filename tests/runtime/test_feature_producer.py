"""Closed minutes to proposed R02, review and the original M3 slot."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system.core import canonical, instant
from trading_system.runtime.approved_view import current, project
from trading_system.runtime.feature_producer import produce, PRODUCER
from trading_system.runtime.book import Book
from trading_system.shadow_exchange import private_read, store_new

if __package__:
    from .approved_slot_fixture import Sample, original, propose, DAY, SETTINGS, et
else:
    from approved_slot_fixture import Sample, original, propose, DAY, SETTINGS, et


class Producer(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.b = Book(self.home / "fixture", "fixture")
        self.addCleanup(lambda: self.b.close())
        self.s = Sample(self.b, alter=dict(producer=PRODUCER))
        self.assertTrue(self.s.activate()["slot_ready"])

    def test_close_waits_for_the_last_leg_before_reopening_history(self):
        from unittest.mock import patch

        s = self.s
        replay = s.e.restored_minutes
        with patch.object(replay, "gap", wraps=replay.gap) as check:
            s.e.shadow.prime(s.e, et(DAY, "09:32:01"))
            check.assert_not_called()
            self.assertFalse((s.delivery / "0.json").exists())
            propose(s, 0)
            self.assertIsNotNone(s.e.shadow.prepared)
            self.assertTrue(
                any(
                    x.kwargs.get("preview") and not x.kwargs.get("arithmetic")
                    for x in check.call_args_list
                )
            )
            count = check.call_count
            s.e.shadow.prime(s.e, et(DAY, "09:32:07"))
            self.assertEqual(count, check.call_count)
            issued = s.slot(0)
            self.assertEqual(issued["forecast"]["kind"], "PREDICTION")
            self.assertGreater(check.call_count, count)
            self.assertFalse(check.call_args.kwargs.get("preview"))

    def test_factor_output_rechecks_every_minute_before_delivery(self):
        from unittest.mock import patch
        from trading_system.runtime import feature_producer as producer

        s = self.s
        calculate = producer._factors

        def withdraw(*args, **kwargs):
            factors = calculate(*args, **kwargs)
            p = sorted(s.root.glob("*.receipt"))[0]
            self.assertFalse((s.delivery / "0.json").exists())
            p.rename(p.with_suffix(".held"))
            return factors

        with patch.object(producer, "_factors", side_effect=withdraw):
            propose(s, 0, verify=False)
        self.assertFalse((s.delivery / "0.json").exists())
        self.assertIsNone(s.e.shadow.delivery)
        issued = s.slot(0)["forecast"]
        self.assertIn("MARKET_MINUTE_EVIDENCE", issued["reason_codes"])

    def test_checked_earlier_bar_is_reopened_in_the_next_prefix(self):
        s = self.s
        propose(s, 0)
        first = s.slot(0)
        path = next(s.root.glob("*.bar"))
        hidden = path.with_suffix(".held")
        # Deliver the new pair before removing the old shared input.
        calculate = s.e.shadow.prime
        from unittest.mock import patch

        def withdraw(e, now):
            path.rename(hidden)
            return calculate(e, now)

        with patch.object(s.e.shadow, "prime", side_effect=withdraw):
            propose(s, 1, verify=False)
        self.assertFalse((s.delivery / "1.json").exists())
        stopped = s.slot(1)["forecast"]
        self.assertIn("MARKET_MINUTE_EVIDENCE", stopped["reason_codes"])
        self.assertEqual(first, self.b.read("approved_forecast", DAY + "/0"))
        self.assertEqual(
            project(self.b, et(DAY, "09:34:09").isoformat(), symbol="AA", day=DAY, slot=1)["uses"], 1
        )

    def test_proposed_only_then_verified_reload_and_maturity(self):
        s = self.s
        s.e.shadow.prime(s.e, et(DAY, "09:32:01"))
        self.assertFalse((s.delivery / "0.json").exists())
        propose(s, 0)
        pending = s.slot(0)
        self.assertEqual(pending["forecast"]["kind"], "PREDICTION", pending["forecast"])
        self.assertAlmostEqual(pending["forecast"]["r_hat_bps"], -0.761849565, places=8)
        self.assertEqual(pending["feature_delivery"]["payload"], pending["proof"]["payload"])
        self.assertEqual(pending["forecast"]["cost"]["direction"], "NONE")
        self.b.close()
        self.b = Book(self.home / "fixture", "fixture")
        s.reopen(self.b)
        previous = sorted(s.verifier.iterdir())
        proposed = propose(s, 1, verify=False)
        self.assertEqual(proposed[1]["status"], "AWAITING_REVIEW")
        self.assertIsNone(proposed[1]["receipt"])
        self.assertEqual(previous, sorted(s.verifier.iterdir()))
        self.assertEqual(s.slot(1)["forecast"]["reason_codes"], ["NO_SLOT_REVIEW"])
        propose(s, 3)
        self.assertEqual(s.slot(3)["forecast"]["kind"], "PREDICTION")
        x = project(self.b, et(DAY, "09:38:08").isoformat(), symbol="AA", day=DAY, slot=0)
        self.assertAlmostEqual(x["label"]["actual_bps"], 58.651194524)
        self.assertEqual(x["issue"]["forecast"], pending["forecast"])
        self.assertEqual(x["uses"], 2)
        self.assertEqual(self.b.verify()["labels"], 1)

    def test_withdrawn_history_removes_live_result_but_preserves_original(self):
        s = self.s
        propose(s, 0)
        rec = s.slot(0)
        at = et(DAY, "09:32:10").isoformat()
        path = s.delivery / "r02-0.json"
        hidden = path.with_suffix(".held")
        view = lambda: current(self.b, at, enabled=True)
        self.assertEqual(view()["live"]["forecast"], rec["forecast"])
        path.chmod(0o644)
        self.assertEqual(view()["gaps"], ["PRIVATE_INPUT"])
        path.chmod(0o600)
        path.rename(hidden)
        self.assertNotIn("live", view())
        self.b.close()
        self.b = Book(self.home / "fixture", "fixture")
        self.assertEqual(view()["gaps"], ["R02_MISSING_PANEL"])
        self.assertNotIn("live", view())
        historical = project(self.b, at, symbol="AA", day=DAY, slot=0)
        self.assertEqual(historical["issue"]["forecast"], rec["forecast"])
        hidden.rename(path)
        self.assertEqual(view()["live"]["forecast"], rec["forecast"])
        self.b.verify()

    def test_missing_frozen_history_and_expired_window_never_write(self):
        s = self.s
        state = propose(s, 0, verify=False, with_panel=False)
        self.assertEqual(state[1]["reason"], "R02_MISSING_PANEL")
        self.assertFalse((s.delivery / "0.json").exists())
        self.assertEqual(s.slot(0)["forecast"]["reason_codes"], ["R02_MISSING_PANEL"])
        before = private_read(s.verifier / "opening.json")
        e = s.e
        with self.assertRaisesRegex(ValueError, "FEATURE_TIME"):
            produce(
                e,
                e.shadow.loaded[1],
                SETTINGS,
                0,
                instant(original(0, False)[1].slot_end),
                et(DAY, "09:32:08").isoformat(),
            )
        self.assertEqual(private_read(s.verifier / "opening.json"), before)
        self.assertFalse((s.delivery / "0.json").exists())
        store_new(s.delivery / "r02-2.json", canonical(original(0, False)[2]["delivery"]["history"]))
        self.assertEqual(propose(s, 1, verify=False, with_panel=False)[1]["reason"], "R02_PANEL_PIN")
        self.assertFalse((s.delivery / "1.json").exists())
        self.assertEqual(s.slot(1)["forecast"]["reason_codes"], ["R02_PANEL_PIN"])

    def test_received_proposal_immutable_before_decision(self):
        s = self.s
        propose(s, 0)
        with (s.delivery / "0.json").open("ab") as f:
            f.write(b" ")
        self.assertEqual(s.slot(0)["forecast"]["reason_codes"], ["FEATURE_CHANGED"])
        with self.assertRaisesRegex(ValueError, "FEATURE_TIME"):
            produce(
                s.e,
                s.e.shadow.loaded[1],
                SETTINGS,
                0,
                instant(original(0, False)[1].slot_end),
                (et(DAY, "09:32") + timedelta(seconds=2)).isoformat(),
            )

    def test_prepared_panel_is_reopened_and_checked_again_at_release(self):
        from unittest.mock import patch
        from trading_system.runtime import approved_shadow as shadow

        s = self.s
        propose(s, 0)
        path = s.delivery / "r02-0.json"
        with path.open("ab") as out:
            out.write(b" ")
        self.assertEqual(s.slot(0)["forecast"]["reason_codes"], ["R02_PANEL_PIN"])
        propose(s, 1)
        path = s.delivery / "r02-2.json"
        before = shadow._message

        def remove_during_send(*args, **kw):
            data = before(*args, **kw)
            if path.exists():
                path.rename(s.delivery / "withdrawn.original")
            return data

        with patch.object(shadow, "_message", side_effect=remove_during_send):
            self.assertEqual(s.slot(1)["forecast"]["reason_codes"], ["R02_MISSING_PANEL"])
        self.b.verify()

    def test_two_phases_same_slot_only(self):
        from trading_system import core
        from unittest.mock import patch
        from concurrent.futures import ThreadPoolExecutor
        from copy import deepcopy

        session = self.s.e.dates[DAY]
        kind = "markets.session"
        seen = []
        checker = core._validator(kind)

        class Record:
            def iter_errors(self, data):
                seen.append(data)
                return checker.iter_errors(data)

        key = DAY + "/0"
        phase = core._slot_validation(key)

        def check():
            with phase(key, final=True):
                core.validate(kind, session)

        with patch.object(core, "_validator", return_value=Record()):
            with phase(key):
                core.validate(kind, session)
            self.assertIsNone(core._ACTIVE.get())
            with self.assertRaisesRegex(ValueError, "SLOT_VALIDATION_SCOPE"):
                with phase(DAY + "/1"):
                    self.fail("wrong slot")
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(check).result()
            self.assertEqual(len(seen), 2)
            with phase(key, final=True):
                core.validate(kind, deepcopy(session))
                self.assertEqual(len(seen), 2)
                with self.assertRaises(ValueError):
                    core.validate(kind, dict(session, open_at="bad"))
            check()
            self.assertEqual(len(seen), 4)
        self.assertIsNone(core._ACTIVE.get())
