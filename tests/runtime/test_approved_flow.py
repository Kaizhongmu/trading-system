"""Anonymous quote/trade controls, independent of M3 factor selection."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from math import log

from trading_system.core import instant, canonical, digest
from trading_system.runtime import approved_flow as flow, approved_view
from trading_system.runtime.book import Book
from trading_system.runtime.outcomes import bind
from trading_system.runtime.signal_plan import first_slot
from trading_system.runtime.signal_training import parameters
from trading_system.shadow_exchange import store_new
from trading_system.slots import MINUTE

if __package__:
    from .approved_slot_fixture import DAY, SETTINGS, Sample, original
else:
    from approved_slot_fixture import DAY, SETTINGS, Sample, original

ROUTES = dict(best_quotes=["venue", "quotes"], trade=["venue", "transactions"])


def deliver(s, i, *, delay=6, source=None, proof=True, skip=False, trade=False, withdraw=False):
    s.deliver(i)
    _, sig, ev = original(i, s.event)
    received = flow_packet(s, i, sig, ev, delay=delay, source=source, proof=proof, skip=skip, trade=trade)
    s.e.shadow.prime(s.e, received)
    if withdraw:
        (s.verifier / ("flow-" + str(i) + ".json")).rename(s.verifier / "withdrawn.snapshot")
    return s.slot(i)


def flow_packet(
    s, i, sig, ev, *, delay=6, source=None, proof=True, skip=False, trade=False, continuous=False
):
    end = instant(sig.slot_end)
    received = end + timedelta(seconds=delay)
    seen = received.isoformat()
    kind = "trade" if trade else "best_quotes"
    venue, origin = ROUTES[kind]
    rows = []
    for n in (0, 1):
        t = (end - (3 - n) * MINUTE).isoformat()
        fields = (
            dict(price=2 + n, size=5, proxy_method="tick_rule")
            if trade
            else dict(
                bid_price=2,
                ask_price=3,
                bid_size=100 + (2 * (i - 1) + n if continuous else n) * 5,
                ask_size=200,
            )
        )
        row = dict(
            instrument_id="AA",
            kind=kind,
            exchange_at=t,
            available_at=t,
            sequence=1 + (2 * (i - 1) if continuous else 0) + n * (2 if skip else 1),
            venue_scope=venue,
            source_ref=source or origin,
            **fields
        )
        rows.append(canonical(row))
    evidence = dict(
        instrument_id="AA",
        slot_end=sig.slot_end,
        available_at=end.isoformat(),
        verified_ref="flow/" + str(i),
        manifests={kind: [venue, source or origin, list(map(digest, rows))]},
    )
    evidence["trades" if trade else "quotes"] = [r.decode() for r in rows]
    packet = dict(record=evidence, minute_ref=ev["delivery"]["minutes"]["equity"][-1]["sha256"])
    s.e.feed.put(dict(fixture=True, kind="flow_evidence", available_at=seen, **packet))
    if proof:
        receipt = dict(
            schema="reviewed-control/1",
            fixture=True,
            kind="flow",
            reviewer=s.plan["reviewer"],
            opening_pin=s.op,
            day=DAY,
            symbol="AA",
            slot=i,
            complete=True,
            review_ref=evidence["verified_ref"],
            payload=bind(packet),
            verified_at=seen,
        )
        store_new(s.verifier / ("flow-" + str(i) + ".json"), canonical(receipt))
    return received


def trained(book, s, *, full=False):
    """Unit-level historical panel for the normalization and fit, no assumption of live authority."""
    model = original(0, False)[0]
    row = dict(
        controls=ROUTES,
        settings=SETTINGS,
        symbol="AA",
        day=DAY,
        feeds=model["factor_review"]["feeds"],
        rule_version=model["model"]["rule_version"],
    )
    ref = flow.series(row, "best_quotes")
    dates = {k: v for k, v in s.e.dates.items() if k < DAY and v["session_type"] == "regular"}
    history = list(dates)[-252:]
    assert len(history) == 252
    # Three complete half-hour phases at the same offset, with nonconstant samples.
    for i, day in enumerate(history):
        op = instant(dates[day]["open_at"])

        def add():
            for j in range(1, 192) if full else (1, 16, 31):
                end = op + (j + 1) * 2 * MINUTE
                obs = dict(
                    slot=j,
                    symbol="AA",
                    day=day,
                    at=end.isoformat(),
                    end=end.isoformat(),
                    raw=(i % 11) - 6 + j % 3,
                    mode="TRUE_OFI",
                    series=ref,
                    kind="best_quotes",
                )
                obs["version"] = bind(obs)
                book.send(flow._topic(row, j), day + "/" + str(j), obs)
                flow.retain(book, row, obs)

        book.once("raw/" + day, dates[day]["close_at"], add)
    friday = max(d for d in dates if instant(dates[d]["close_at"]).weekday() == 4)
    last = [d for d in dates if d <= friday][-61:]
    data = {}
    for day in last:
        session = dates[day]
        stamp = instant(session["close_at"])
        data[day] = [
            dict(
                day=day,
                slot=i,
                ready=stamp,
                z={"ofi": 1},
                comparison_mode=flow.TRUE,
                comparison_ref=bind([day, i]),
                row=dict(
                    features=dict(
                        ofi_mode="MISSING", scope=["AA", "MB", "SC", 2], duration=390, quality={}
                    )
                ),
                y=2,
            )
            for i in range(192)
        ]
    # This is Friday's anonymous held-back row. Neither its extreme value nor
    # the leading anchor gap can influence the next eligible estimate.
    data[last[-1]][1]["y"] = 10000
    from trading_system.runtime.clock import et

    fit_at = et(friday, "23:59").isoformat()
    model = {}

    def fit():
        model.update(flow.refit(book, row, last, data, parameters(SETTINGS), fit_at=fit_at, target=DAY))

    book.once("isolated-fit", fit_at, fit)
    return model


class Flow(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "fixture"
        self.b = Book(self.path, "fixture")
        self.addCleanup(lambda: self.b.close())
        self.s = Sample(self.b, alter=dict(controls=ROUTES))

    def test_flow_capture_rechecks_originals_even_after_a_preview(self):
        from unittest.mock import patch

        s = self.s
        row = s.activate()
        s.deliver(1)
        _, sig, ev = original(1, s.event)
        received = flow_packet(s, 1, sig, ev)
        end = instant(sig.slot_end)
        ctx = s.e.shadow.loaded[1]
        topic, key = flow._topic(row, 1), flow._key(row, 1)
        with patch.object(s.e.restored_minutes, "gap", return_value="MARKET_MINUTE_EVIDENCE") as reread:
            self.assertEqual(
                flow.capture(s.e, ctx, row, 1, end, received.isoformat()), "MARKET_MINUTE_EVIDENCE"
            )
            reread.assert_called_once_with(row["settings"], received.isoformat(), DAY, end, preview=True)
            self.assertIsNone(self.b.read(topic, key))
        self.assertIsNone(flow.capture(s.e, ctx, row, 1, end, received.isoformat()))
        self.assertEqual(self.b.read(topic, key)["raw"], 5)

    def test_receipt_lost_during_flow_calculation_is_not_registered(self):
        from unittest.mock import patch

        s = self.s
        row = s.activate()
        s.deliver(1)
        _, sig, ev = original(1, s.event)
        received = flow_packet(s, 1, sig, ev)
        end = instant(sig.slot_end)
        args = (s.e, s.e.shadow.loaded[1], row, 1, end, received.isoformat())
        path = sorted(s.root.glob("*.receipt"))[-1]
        hidden = path.with_suffix(".held")
        calculate = flow.flow.choose_flow

        def withdraw(*a, **kw):
            result = calculate(*a, **kw)
            path.rename(hidden)
            return result

        self.assertIsNone(s.e.restored_minutes.gap(row["settings"], args[-1], DAY, end))
        with patch.object(flow.flow, "choose_flow", side_effect=withdraw):
            self.assertEqual(flow.capture(*args), "MARKET_MINUTE_EVIDENCE")
        topic, key = flow._topic(row, 1), flow._key(row, 1)
        self.assertIsNone(self.b.read(topic, key))
        hidden.rename(path)
        self.assertIsNone(flow.capture(*args))
        self.assertEqual(self.b.read(topic, key)["raw"], 5)

    def test_quote_deadline_counts_the_final_receipt_scan(self):
        from unittest.mock import patch

        s = self.s
        row = s.activate()
        s.deliver(1)
        _, sig, ev = original(1, s.event)
        received = flow_packet(s, 1, sig, ev)
        end = instant(sig.slot_end)
        moment = received
        s.e.clock = lambda: moment
        args = (s.e, s.e.shadow.loaded[1], row, 1, end, received.isoformat())
        original_gap = s.e.restored_minutes.gap

        def cross(*args, **kwargs):
            nonlocal moment
            result = original_gap(*args, **kwargs)
            moment = end + timedelta(seconds=7, microseconds=1)
            return result

        with patch.object(s.e.restored_minutes, "gap", side_effect=cross):
            self.assertEqual(flow.capture(*args), "FLOW_LATE")
        self.assertIsNone(self.b.read(flow._topic(row, 1), flow._key(row, 1)))

    def test_true_order_flow_review_and_signed_proxy(self):
        s = self.s
        self.assertTrue(s.activate()["slot_ready"])
        s.deliver(0)
        self.assertEqual(s.slot(0)["ofi_control"]["reason"], "FLOW_NO_ANCHOR")
        row = deliver(s, 1, delay=7)
        self.assertEqual(row["forecast"]["ofi_mode"], "MISSING")
        z = row["ofi_control"]
        self.assertEqual(z["mode"], "TRUE_OFI", z)
        self.assertEqual(z["raw"]["raw"], 5)
        self.assertIsNone(z["mean_bps"])
        self.assertEqual(z["reason"], "MISSING_OR_WARMUP")
        self.assertEqual(z["norm"]["observations"], 0)
        for i, kw in enumerate(
            [dict(delay=7.000001), dict(source="other"), dict(proof=False), dict(skip=True)], 2
        ):
            rec = deliver(s, i, **kw)
            self.assertEqual(rec["forecast"]["kind"], "PREDICTION")
            self.assertEqual(rec["ofi_control"]["mode"], "MISSING")
        withdrawn = deliver(s, 6, withdraw=True)
        self.assertEqual(withdrawn["forecast"]["kind"], "PREDICTION")
        self.assertEqual(withdrawn["ofi_control"]["reason"], "NO_CONTROL_REVIEW")
        order = deliver(s, 7, trade=True)["ofi_control"]
        self.assertEqual(order["mode"], "SIGNED_VOLUME_PROXY", order)
        self.assertIsNone(order["mean_bps"])
        self.assertEqual(order["raw"]["raw"], 5)
        self.assertEqual(
            (first_slot("ofi", 2), first_slot("ofi", 2, 4), first_slot("ofi", 2, 5)), (1, 3, 3)
        )
        self.b.verify()

    def test_frozen_forecast_comparison_and_mature_slot(self):
        s = self.s
        fit = trained(self.b, s)
        self.assertEqual((fit["train_days"], fit["observations"]), (60, 60 * 191))
        self.assertAlmostEqual(fit["beta"], 2 / 1.1)
        row = s.activate()
        self.assertEqual(row["ofi_model"], fit)
        r = deliver(s, 1)
        c = r["ofi_control"]
        self.assertEqual(c["mode"], "TRUE_OFI", c)
        self.assertEqual(c["norm"]["observations"], 252)
        self.assertEqual(c["norm"]["buckets"], [0, 1, 2])
        self.assertAlmostEqual(c["mean_bps"], c["norm"]["value"] * 2 / 1.1)
        self.assertEqual(c["forecast"], r["forecast"]["forecast_id"])
        self.assertEqual(r["forecast"]["ofi_mode"], "MISSING")
        self.assertNotIn("ofi", [x["factor_id"] for x in r["forecast"]["contributions"]])
        self.b.close()
        self.b = Book(self.path, "fixture")
        s.reopen(self.b)
        receipt = s.verifier / "flow-1.json"
        live = lambda: approved_view.current(self.b, r["at"], enabled=True)["live"]
        self.assertEqual(live()["ofi_control"], c)
        hidden = receipt.with_suffix(".held")
        receipt.rename(hidden)
        try:
            visible = live()
            self.assertEqual(visible["forecast"], r["forecast"])
            self.assertEqual(
                visible["ofi_control"], dict(mode="MISSING", mean_bps=None, reason="NO_CONTROL_REVIEW")
            )
            stored = approved_view.project(self.b, r["at"], symbol="AA", day=DAY, slot=1)
            self.assertEqual(stored["issue"]["ofi_control"], c)
        finally:
            hidden.rename(receipt)
        self.assertEqual(live()["ofi_control"], c)
        s.deliver(4)
        last = s.slot(4)
        out = approved_view.project(self.b, last["at"], symbol="AA", day=DAY, slot=1)
        self.assertEqual(out["issue"]["ofi_control"], c)
        self.assertAlmostEqual(
            out["label"]["controls"]["ofi"]["error_bps"], 1e4 * log(102.8 / 102.2) - c["mean_bps"]
        )
        s.e.execute(s.jobs["review", ""])
        self.assertEqual(self.b.read("approved_review", DAY)["pairs"]["ofi"]["n"], 1)
        self.b.verify()

    def test_only_a_quote_conflict_known_by_review_loses_the_comparator(self):
        from trading_system.runtime.clock import et

        s = self.s
        trained(self.b, s)
        s.activate()
        rec = deliver(s, 1)
        _, sig, ev = original(1, s.event)
        self.assertIsNotNone(rec["ofi_control"]["mean_bps"])
        s.deliver(4)
        last = s.slot(4)
        first = approved_view.project(self.b, last["at"], symbol="AA", day=DAY, slot=1)
        stamp = et(DAY, "16:01")
        flow_packet(
            s,
            1,
            sig,
            ev,
            delay=(stamp - instant(sig.slot_end)).total_seconds(),
            proof=False,
            source="changed",
        )
        # Moving only the review clock determines whether the correction is visible.
        from trading_system.runtime.approved_feedback import review

        row = self.b.read("approved_day", DAY)
        early = review(s.e, row, (stamp - timedelta(milliseconds=1)).isoformat(), [])
        self.assertEqual(early["pairs"]["ofi"]["n"], 1)
        s.e.execute(s.jobs["review", ""])
        view = approved_view.project(self.b, stamp.isoformat(), symbol="AA", day=DAY, slot=1)
        self.assertEqual(view["issue"], first["issue"])
        self.assertEqual(view["label"], first["label"])
        now = view["review"]
        self.assertEqual(now["disputed_quotes"], 1)
        self.assertEqual(now["metrics"], early["metrics"])
        self.assertEqual(now["pairs"]["market"], early["pairs"]["market"])
        self.assertEqual(now["pairs"]["ofi"]["n"], 0)
        self.b.verify()

    def test_withdrawal_between_computing_and_publication(self):
        from unittest.mock import patch
        from trading_system.runtime import approved_shadow

        s = self.s
        row = s.activate()
        old = approved_shadow._message
        path = s.verifier / "flow-1.json"

        def transit(*args, **kwargs):
            data = old(*args, **kwargs)
            if path.exists():
                path.rename(s.verifier / "withdrawn.snapshot")
                s.e.clock = lambda: s.jobs["slot", "1"].when + timedelta(milliseconds=2)
            return data

        with patch.object(approved_shadow, "_message", side_effect=transit):
            r = deliver(s, 1)
        self.assertEqual(r["forecast"]["kind"], "PREDICTION")
        self.assertEqual(r["ofi_control"]["reason"], "NO_CONTROL_REVIEW")
        self.assertFalse(list(self.b.rows(flow._topic(row, 1), r["at"], labeled=True)))
        self.b.verify()

    def test_conflicting_quote_at_issue_does_not_enter_the_control_or_training(self):
        from unittest.mock import patch
        from trading_system.runtime import restrictions

        s = self.s
        when = s.jobs["slot", "1"].when
        later = when + timedelta(milliseconds=500)
        now = [when]
        original_check = restrictions.next_veto_clock

        def slow(*a, **kw):
            result = original_check(*a, **kw)
            now[0] = later
            return result

        row = s.activate()
        s.deliver(1)
        _, sig, ev = original(1, s.event)
        received = flow_packet(s, 1, sig, ev)
        s.e.shadow.prime(s.e, received)
        flow_packet(s, 1, sig, ev, delay=8.5, proof=False, source="other")
        s.e.clock = lambda: now[0]
        with patch.object(restrictions, "next_veto_clock", side_effect=slow):
            r = s.slot(1)
        self.assertEqual(r["forecast"]["kind"], "PREDICTION", r)
        self.assertEqual(instant(r["at"]), later)
        self.assertEqual(r["ofi_control"]["mode"], "MISSING")
        self.assertEqual(r["ofi_control"]["reason"], "FLOW_CHANGED")
        self.assertFalse(list(self.b.rows(flow._topic(row, 1), r["at"], labeled=True)))
        self.b.verify()

    def test_quote_history_on_a_stopped_primary_uses_the_actual_refusal_time(self):
        from unittest.mock import patch
        from trading_system.runtime import approved_source

        s = self.s
        day = s.activate()
        original_slot = approved_source.Opening.slot
        for i, source, delay, accepted in (
            (1, "other", 8.500, False),
            (2, None, 8.500, True),
            (3, "other", 8.501, True),
        ):
            with self.subTest(slot=i):
                s.e.clock = None
                s.deliver(i, review=False)
                _, sig, ev = original(i, s.event)
                now = flow_packet(s, i, sig, ev)
                s.e.shadow.prime(s.e, now)
                flow_packet(s, i, sig, ev, delay=delay, proof=False, source=source)
                when = s.jobs["slot", str(i)].when
                stamp = when + timedelta(milliseconds=500)
                seen = [when]
                s.e.clock = lambda: seen[0]

                def late(*args, **kwargs):
                    seen[0] = stamp
                    return original_slot(*args, **kwargs)

                with patch.object(approved_source.Opening, "slot", new=late):
                    rec = s.slot(i)
                self.assertEqual(rec["forecast"]["reason_codes"], ["NO_SLOT_REVIEW"])
                self.assertEqual(instant(rec["at"]), stamp)
                self.assertEqual(instant(rec["forecast"]["observed_at"]), stamp)
                retained = list(self.b.rows(flow._topic(day, i), rec["at"], labeled=True))
                self.assertEqual(bool(retained), accepted)
        self.b.verify()

    def test_conflict_after_release_changes_current_and_later_fit_only(self):
        from trading_system.runtime.clock import et
        from trading_system.runtime.engine import Engine
        from trading_system.runtime.approved_training import _current_inputs
        from copy import deepcopy

        s = self.s
        row = s.activate()
        runs = {}
        for i in (1, 2, 3):
            r = runs[i] = deliver(s, i)
            _, sig, ev = original(i, s.event)
            if i == 3:
                ev = deepcopy(ev)
                ev["delivery"]["minutes"]["equity"][-1]["sha256"] = "0" * 64
            flow_packet(s, i, sig, ev, delay=8.001, proof=False, source=None if i == 2 else "other")
        self.b.close()
        self.b = Book(self.path, "fixture")
        s.reopen(self.b)
        nxt = "2026-04-01"
        engine = Engine(self.b, nxt, nxt)
        fit = et(nxt, "09:00").isoformat()
        for i, r in runs.items():
            after = (instant(r["at"]) + timedelta(milliseconds=1)).isoformat()
            for at, is_valid in ((r["at"], True), (after, i != 1)):
                current = approved_view.current(self.b, at, enabled=True)["live"]
                self.assertEqual(current["forecast"], r["forecast"])
                self.assertEqual(current["ofi_control"]["mode"], "TRUE_OFI" if is_valid else "MISSING")
                historical = approved_view.project(self.b, at, day=DAY, symbol="AA", slot=i)
                self.assertEqual(historical["issue"]["ofi_control"], r["ofi_control"])
                obs = deepcopy(r["ofi_control"])
                obs["norm"]["value"] = 1.5
                points = [dict(z={}, row=dict(prediction=r["forecast"]))]
                _current_inputs(
                    s.e.feed, row, dict(points=[dict(flow=obs)]), points, at, obs["raw"]["series"]
                )
                self.assertEqual("ofi" in points[0]["z"], is_valid)
            old = self.b.read(flow._topic(row, i), DAY + "/" + str(i))
            end = et(nxt, "09:30") + 2 * (i + 1) * MINUTE
            newer = dict(old, day=nxt, at=(end + timedelta(seconds=6)).isoformat(), end=end.isoformat())
            norm = flow._normalize(engine, dict(row, day=nxt, at=fit), newer)
            self.assertEqual(norm["observations"], int(i != 1))
        self.b.verify()

    def test_only_rechecked_quotes_warm_future_days(self):
        from trading_system.runtime.engine import Engine
        from trading_system.runtime.clock import et

        s = self.s
        trained(self.b, s)
        row = s.activate()
        self.assertEqual(deliver(s, 1, withdraw=True)["ofi_control"]["reason"], "NO_CONTROL_REVIEW")
        s.deliver(2, review=False)
        _, sig, ev = original(2, s.event)
        seen = flow_packet(s, 2, sig, ev)
        s.e.shadow.prime(s.e, seen)
        self.assertEqual(s.slot(2)["forecast"]["kind"], "NO_PREDICTION")
        self.b.close()
        self.b = Book(self.path, "fixture")
        nxt = "2026-04-01"
        engine = Engine(self.b, nxt, nxt)
        current = dict(row, day=nxt, at=et(nxt, "09:00").isoformat())
        for i, expected in ((1, 251), (2, 1)):
            old = self.b.read(flow._topic(row, i), DAY + "/" + str(i))
            end = et(nxt, "09:30") + (i + 1) * 2 * MINUTE
            newer = dict(old, day=nxt, at=(end + timedelta(seconds=6)).isoformat(), end=end.isoformat())
            norm = flow._normalize(engine, current, newer)
            self.assertEqual(norm["observations"], expected)
            self.assertIsNone(norm["value"])
            self.assertEqual(norm["reason"], "MISSING_OR_WARMUP")
        # Legacy accepted quotes can predate a veto discovered by a later
        # comparison. Keep the earlier fit and original label unchanged.
        from trading_system.runtime.inputs import utc

        noticed = et(nxt, "09:00:01").isoformat()
        self.b.once(
            "late-notice",
            current["at"],
            lambda: self.b.send(
                "minute_veto",
                utc(old["end"]),
                dict(end=old["end"], at=noticed, reason="MARKET_MINUTE_CONFLICT"),
            ),
        )
        self.assertEqual(flow._normalize(engine, current, newer)["observations"], 1)
        after = flow._normalize(engine, dict(current, at=noticed), newer)
        self.assertEqual((after["observations"], after["value"]), (0, None))
        self.assertEqual(len(list(self.b.rows(flow._topic(row, 2), noticed, labeled=True))), 1)
        self.b.verify()

    def test_predeclared_model_uses_the_same_fit_and_comparison_window(self):
        from trading_system import slot_opening
        from trading_system.runtime.clock import et
        from trading_system.trading_clock import calendar_rows
        from datetime import date

        plan = slot_opening.plan(("c6_body_ratio",))
        root = dict(
            opening_plan=plan,
            controls=ROUTES,
            settings=SETTINGS,
            symbol="AA",
            day=DAY,
            feeds={"equity": dict(source_ref="sample")},
            rule_version="test",
        )
        sessions = calendar_rows(
            date(2025, 11, 1), date(2026, 3, 31), available_at="2025-09-14T00:00:00Z"
        )
        by_date = {s["session_date"]: s for s in sessions if s["session_type"] == "regular"}
        friday = max(d for d, s in by_date.items() if instant(s["close_at"]).weekday() == 4)
        dates = [d for d in by_date if d <= friday][-61:]
        at = et(friday, "23:59").isoformat()
        data = {}
        for day in dates:
            ready = instant(by_date[day]["close_at"])
            data[day] = [
                dict(
                    day=day,
                    slot=i,
                    ready=ready,
                    comparison_mode=flow.TRUE,
                    comparison_ref=day + "/" + str(i),
                    z={"ofi": 1, "c6_body_ratio": 0.1} if i >= 2 else {"ofi": 1},
                    row=dict(
                        features=dict(
                            ofi_mode="MISSING", scope=["AA", "MB", "SC", 2], duration=390, quality={}
                        ),
                        prediction=dict(model_used="VALIDATED" if i >= 2 else "WARMUP_DRIFT"),
                    ),
                    y=2 if i >= 2 and day != friday else 1e6,
                )
                for i in range(192)
            ]
        with TemporaryDirectory() as directory:
            b = Book(Path(directory).resolve() / "fixture", "fixture")
            try:

                def fit():
                    return flow.refit(b, root, dates, data, parameters(SETTINGS), fit_at=at, target=DAY)

                model = {}
                b.once("fit", at, lambda: model.update(fit()))
                self.assertEqual((model["train_days"], model["observations"]), (60, 11400))
                self.assertAlmostEqual(model["beta"], 2 / 1.1)
                self.assertEqual(flow.load_model(b, root, at), model)
                changed = dict(root, opening_plan=slot_opening.plan(("c12_upper_long",)))
                self.assertIsNone(flow.load_model(b, changed, at))
                self.assertFalse(flow._applicable(root, 1))
                self.assertTrue(flow._applicable(root, 2))
                del data[dates[0]][2]["z"]["ofi"]
                rejected = fit()
                self.assertEqual((rejected["train_days"], rejected["reason"]), (59, "NO_OFI_MODEL"))
            finally:
                b.close()
