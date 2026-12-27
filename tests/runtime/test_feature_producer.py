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

    def _idle(self, index=0, at="09:30:20", *, supply=True):
        if __package__:
            from .approved_slot_fixture import deliver_panel
        else:
            from approved_slot_fixture import deliver_panel

        s = self.s
        if supply:
            deliver_panel(s, original(index, s.event)[2], index)
        s.e.shadow.prepare_history(s.e, s.jobs["slot", str(index)], et(DAY, at))
        self.assertIsNone(s.e.shadow.delivery)
        self.assertIsNone(s.e.shadow.prepared)
        self.assertFalse((s.delivery / (str(index) + ".json")).exists())

    def test_idle_before_first_price_then_independent_read_and_fresh_target(self):
        from unittest.mock import patch
        from trading_system import factor_delivery

        s = self.s
        factor_delivery._historical.cache_clear()
        with patch.object(factor_delivery, "seasonal_fit", wraps=factor_delivery.seasonal_fit) as fit:
            self._idle(at="09:05:20")
            self._idle(at="09:30:06")
            self._idle(at="09:31:55")
            fit.assert_not_called()
            self._idle()
            fit.assert_called_once()
            target = fit.call_args.args[0]
            self.assertEqual(set(target), {"slot_end", "session_date", "slot_minutes"})
            self.assertEqual(instant(target["slot_end"]), instant(et(DAY, "09:32").isoformat()))
            propose(s, 0)
            self.assertEqual(s.slot(0)["forecast"]["kind"], "PREDICTION")
            fit.assert_called_once()
            propose(s, 1)
            self.assertEqual(s.slot(1)["forecast"]["kind"], "PREDICTION")
            self.assertEqual(fit.call_count, 2)

    def test_idle_missing_early_allows_next_minute_but_cannot_skip_reopening(self):
        from unittest.mock import patch
        from trading_system.runtime import feature_producer as producer

        s = self.s
        with patch.object(producer, "panel", wraps=producer.panel) as opened:
            self._idle(supply=False)
            self._idle(at="09:30:21", supply=False)
            self.assertEqual(opened.call_count, 1)
            self._idle(at="09:31:17")
            self._idle(at="09:31:18")
            self.assertEqual(opened.call_count, 2)
            (s.delivery / "r02-0.json").chmod(0o644)
            self.assertEqual(propose(s, 0, verify=False)[1]["reason"], "PRIVATE_INPUT")
            self.assertFalse((s.delivery / "0.json").exists())

    def test_original_rewritten_during_factors_is_not_submitted(self):
        from unittest.mock import patch
        from trading_system.runtime import feature_producer as producer

        s = self.s
        self._idle()
        calculate = producer._factors

        def change(*args):
            result = calculate(*args)
            with (s.delivery / "r02-0.json").open("ab") as stream:
                stream.write(b" ")
            return result

        with patch.object(producer, "_factors", side_effect=change):
            self.assertEqual(propose(s, 0, verify=False)[1]["reason"], "R02_PANEL_PIN")
        self.assertFalse((s.delivery / "0.json").exists())
        self.assertEqual(s.slot(0)["forecast"]["reason_codes"], ["R02_PANEL_PIN"])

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

    def test_whole_prefix_checks_the_first_import_duplicate_digest_and_originals(self):
        from trading_system.runtime import approved_source as source
        from trading_system.runtime.inputs import utc

        s = self.s
        propose(s, 1)
        start = instant(et(DAY, "09:30").isoformat())
        stop = instant(et(DAY, "09:34").isoformat())
        stamp = et(DAY, "09:34:08").isoformat()

        def read():
            return source.checked_prefix(s.e.feed, SETTINGS, s.pin, DAY, start, stop, stamp)

        queries = []
        self.b.conn.set_trace_callback(queries.append)
        try:
            rows = read()
        finally:
            self.b.conn.set_trace_callback(None)
        self.assertEqual([len(x) for x in rows.values()], [4] * 3)
        self.assertEqual(sum(" FROM imports " in q for q in queries), 1)
        first = utc(et(DAY, "09:31").isoformat())
        for sql, args, code in (
            (
                "UPDATE imports SET count=2 WHERE rowid=(SELECT MIN(rowid) FROM imports WHERE kind='minute')",
                (),
                "SHADOW_MINUTE_IMPORT",
            ),
            (
                "UPDATE inputs SET data=? WHERE stop=? AND symbol='SC'",
                (b"{}", first),
                "SHADOW_MINUTE_CONFLICT",
            ),
            (
                "INSERT INTO inputs SELECT 'second',kind,symbol,day,stop,?,data FROM inputs WHERE kind='minute' "
                "AND symbol='AA' AND stop=?",
                (utc(stamp), first),
                "SHADOW_MINUTE_CONFLICT",
            ),
        ):
            # Only mutate this isolated fixture inside a rolled-back savepoint.
            with self.subTest(reason=code):
                self.b.conn.execute("SAVEPOINT check_bad_batch")
                try:
                    self.assertEqual(self.b.conn.execute(sql, args).rowcount, 1)
                    with self.assertRaisesRegex(ValueError, code):
                        read()
                finally:
                    self.b.conn.execute("ROLLBACK TO check_bad_batch")
                    self.b.conn.execute("RELEASE check_bad_batch")
        self.assertEqual(read(), rows)
        self.assertEqual(s.slot(1)["forecast"]["kind"], "PREDICTION")
        self.b.verify()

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

    def _previous_bars(self):
        if __package__:
            from .approved_slot_fixture import deliver_panel
        else:
            from approved_slot_fixture import deliver_panel
        s = self.s
        propose(s, 0)
        first = s.slot(0)
        deliver_panel(s, original(1, s.event)[2], 1)
        s.e.shadow.prepare_history(s.e, s.jobs["slot", "1"], et(DAY, "09:32:22"))
        ref, _, warm = s.e.shadow._bar_phase
        self.assertEqual((ref, warm[0]), (DAY + "/1", 2))
        self.assertFalse((s.delivery / "1.json").exists())
        return first, warm

    def test_saved_tape_is_only_a_closed_prefix_and_does_not_advance(self):
        from unittest.mock import patch
        from trading_system.intraday import MinuteTape
        from trading_system.core import decode

        s = self.s
        first, warm = self._previous_bars()
        observed = []

        def save(tape, raw, **kw):
            observed.append((tape.kind, tape.cursor))
            return append(tape, raw, **kw)

        if __package__:
            from .approved_slot_fixture import stocks
        else:
            from approved_slot_fixture import stocks
        evaluation = original(1, s.event)[2]
        stocks.deliver(s.root, s.pin, s.e.feed, SETTINGS, evaluation)
        append = MinuteTape.append
        with patch.object(MinuteTape, "append", new=save):
            s.e.shadow.prime(s.e, s.jobs["slot", "1"].when - timedelta(seconds=6))
        self.assertEqual(s.e.shadow.delivery[1]["status"], "AWAITING_REVIEW")
        self.assertEqual(len(observed), 6)
        self.assertTrue(
            all(cursor >= instant(original(0, s.event)[1].slot_end) for _, cursor in observed)
        )
        self.assertEqual([len(v) for v in warm[-1].values()], [2, 2, 2])
        self.assertTrue(all(t.cursor == instant(original(0, s.event)[1].slot_end) for t in warm[2]))
        inputs = decode(private_read(s.delivery / "1.json"))["inputs"]
        self.assertEqual(inputs["delivery"]["minutes"], evaluation["delivery"]["minutes"])
        self.assertEqual(self.b.read("approved_forecast", DAY + "/0"), first)
        self.assertIsNone(self.b.read("approved_forecast", DAY + "/1"))

    def test_checked_earlier_bar_is_reopened_in_the_next_prefix(self):
        s = self.s
        first, _ = self._previous_bars()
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


class MovingAverage(TestCase):
    def test_same_model_waits_nine_bars_then_uses_all_ten_closes(self):
        from copy import deepcopy
        from math import fsum
        from unittest.mock import patch

        from trading_system.core import decode
        from trading_system.factor_delivery import series_ref
        from trading_system.runtime.outcomes import bind
        from trading_system.seasonality import normalize_seasonal

        if __package__:
            from . import approved_slot_fixture as fixture
        else:
            import approved_slot_fixture as fixture

        daily = fixture.daily("current")[1]
        prior, clock = daily["prior"], daily["clock"]
        cases = {i: deepcopy(original(i, "current")) for i in (8, 9)}
        args = cases[8][0]
        model, review = args["model"], args["factor_review"]
        key = "ma10_distance"
        term = dict(factor_id=key, weight_bps=0.25, uncertainty_ref="u")
        model["coefficients"] = {k: [term, *rows] for k, rows in model["coefficients"].items()}
        ref = series_ref("AA", key, review["feeds"])
        review["history"][key] = {}
        for i, (_, _, values) in cases.items():
            history = values["delivery"]["history"]
            points = [dict(p, series_ref=ref) for p in history["spread_bps"]]
            history[key] = points
            review["history"][key][str(i * 2)] = bind(points)
        base = [prior, daily["session"], model, args["table"], args["as_of"], 2, args["threshold"]]
        review["input_hash"] = bind(base + [clock])
        review["training_digest"] = bind([model, review["evaluation"], review["family"], review["t22"]])
        gates = args["gate_evidence"]
        gates[-2:] = [review["training_digest"], bind(review)]
        args["verified_digest"] = bind(base + [gates, clock, review])

        # Rebuild the later receipt from independent closes and the original full panel method.
        ev = cases[9][2]
        rows = ev["delivery"]["minutes"]["equity"]
        closes = [decode(row["raw"].encode())["close"] for row in rows[1::2]]
        self.assertEqual(len(closes), 10)
        raw = (closes[-1] - fsum(closes) / 10) / closes[-1] * 10000 / prior["sigma_day_bps"]
        features = ev["features"]
        end = features["slot_end"]
        current_row = dict(
            session_date=DAY, slot_end=end, slot_minutes=2, series_ref=ref, value=raw, available_at=end
        )
        z = normalize_seasonal(
            current_row,
            ev["delivery"]["history"][key],
            sessions=clock["sessions"],
            fit_at=review["fit_at"],
            series_ref=ref,
            binary=False,
        )["value"]
        features["factors"].insert(
            0,
            dict(
                factor_id=key,
                source_bar_end=end,
                effective_from=end,
                value=dict(
                    transform="WINSOR_Z", raw=raw, z=z, reference_ref=ref, r02_decision_ref="LIVE-01/R02"
                ),
            ),
        )
        ev["approved_refs"].discard(features["transform_audit_ref"])
        features["transform_audit_ref"] = bind(ev["delivery"])
        ev["approved_refs"].update([ref, features["transform_audit_ref"]])

        with TemporaryDirectory() as temp:
            home = Path(temp).resolve() / "fixture"
            b = Book(home, "fixture")
            try:
                with patch.object(fixture, "original", return_value=cases[8]):
                    s = Sample(b, event="current", alter=dict(producer=PRODUCER))
                active = s.activate()
                self.assertTrue(active["slot_ready"], active["gaps"])
                for i in (8, 9):
                    fixture.deliver_panel(s, cases[i][2], i)
                    job = s.jobs["slot", str(i)]
                    s.e.shadow.prepare_history(s.e, job, job.when - timedelta(seconds=48))
                    propose(s, i, precomputed=(args, *cases[i][1:]), verify=i == 9)
                    rec = s.slot(i)
                    if i == 8:
                        self.assertFalse((s.delivery / "8.json").exists())
                        self.assertEqual(rec["forecast"]["reason_codes"], ["R02_MA10_WARMUP"])
                self.assertEqual(rec["forecast"]["kind"], "PREDICTION")
                self.assertEqual(rec["features"]["factors"], features["factors"])
                self.assertEqual(rec["forecast"]["cost"]["direction"], "NONE")
            finally:
                b.close()
            b = Book(home, "fixture")
            try:
                page = project(b, job.when.isoformat(), day=DAY, symbol="AA", slot=9)
                self.assertEqual((page["uses"], page["first_issue"]["slot"]), (1, 9))
                self.assertEqual(page["issue"]["forecast"], rec["forecast"])
                self.assertEqual(b.verify()["pending"], 0)
            finally:
                b.close()
