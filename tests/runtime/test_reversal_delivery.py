"""Anonymous OHLC input, independent proposal, historical labels and timing for S29."""
from copy import deepcopy
from functools import lru_cache
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system import slot_reversal as rev
from trading_system.core import instant, canonical, decode
from trading_system.factor_delivery import series_ref
from trading_system.runtime import approved_view, approved_feedback, approved_settlement
from trading_system.runtime.outcomes import bind
from trading_system.runtime.book import Book
from trading_system.runtime.signal_plan import first_slot
from trading_system.seasonality import normalize_seasonal
from trading_system.slots import MINUTE

if __package__:
    from .test_closed_candles import exercise_model, sf, opened
    from .test_slot_residual import signed
else:
    from test_closed_candles import exercise_model, sf, opened
    from test_slot_residual import signed


DAY = sf.DAY
WEAK = "c2_weak_flag_hammer"
CONFIRM = "c2_confirmed_flag_hammer"
METHOD = "reviewed-reversals/1"


def candle(i, *, pattern=True, breakout=True, flat=True):
    if not pattern or i < 14:
        level = 10000 - 20 * i
        return [level / 100, (level + 5) / 100, (level - 25) / 100, (level - 20) / 100]
    if i == 14:
        return [97.2, 97.32, 96.9, 97.3]
    if i == 15:
        return [97.3, 97.56, 97.28, 97.5 if breakout else 97.32]
    if i == 16 and flat:
        return [97.5, 97.58, 97.4, 97.5]
    v = 9750 + 10 * (i - 17)
    return [v / 100, (v + 14) / 100, (v - 5) / 100, (v + 10) / 100]


def series(n, day, feed, *, hit=True):
    return [
        candle(i, pattern=hit, flat=False) + [bind([feed, (day + 2 * (i + 1) * MINUTE).isoformat()])]
        for i in range(n)
    ]


def plan(name):
    first = 14 if name == WEAK else 16
    return dict(method="reviewed-opening-drift/1", starts={name: first}, first_factor_slot=first)


@lru_cache(maxsize=2)
def fixture(name):
    m, _ = exercise_model((name,), None, ())
    review = m["factor_review"]
    review["opening_plan"] = plan(name)
    review["reversal_profile"] = dict(
        method=METHOD, decision="S29", weak_scale=0.25, periods=[2], factors=[name]
    )
    d = sf.daily("current")[1]
    panels = {}
    ref = series_ref("AA", name, review["feeds"])
    days = [r for r in sf.qa.qa.days[:-1] if r["session_type"] == "regular"][-20:]
    for i in (0, 13, 14, 15, 16, 17, 18, 19, 20):
        offset = i * 2 % 30
        if offset in panels:
            continue
        history = []
        for j, day in enumerate(days):
            # Only the first two time buckets are needed for this exchange.
            for slot in (offset // 2, 15 + offset // 2):
                if slot < plan(name)["first_factor_slot"]:
                    continue
                n = slot + int(name == WEAK)
                part = series(n, instant(day["open_at"]), review["feeds"]["equity"], hit=j % 2 == 0)
                observed = (n == (15 if name == WEAK else 16)) and j % 2 == 0
                p = sf.qa.slot.point(
                    sf.qa._shift(day, offset), slot // 15, ref, review["feeds"], observed
                )
                p["reversal"] = dict(reset=0, bars=part)
                history.append(p)
        review["history"][name][str(offset)] = bind(history)
        panels[offset] = {name: history}
    signed(m, review, d)
    return m, panels


def evidence(m, panels, i, *, breakout=True, flat=True, approved=True):
    review = m["factor_review"]
    name = next(iter(review["history"]))
    _, signal, ev = deepcopy(sf.original(i, "current"))
    end = instant(signal.slot_end)
    delivery = ev["delivery"]
    history = panels[i * 2 % 30]
    delivery["history"] = history
    prices = delivery["minutes"]["equity"]
    confirmed = name == CONFIRM
    index = i - int(confirmed)
    bars = []
    for j in range(i + 1):
        o, h, l, c = candle(j, breakout=breakout, flat=flat)
        mid = round((o + c) / 2, 5)
        for k, (op, close) in enumerate(((o, mid), (mid, c))):
            point = prices[2 * j + k]
            row = decode(point["raw"].encode())
            row.update(open=op, close=close, high=h, low=l, vwap=round((op + close) / 2, 5))
            point.update(raw=canonical(row).decode(), sha256=bind(row))
        if j <= index:
            bars.append([o, h, l, c, prices[2 * j + 1]["sha256"]])
    f = ev["features"]
    f.update(
        market_snapshot_ref=bind(delivery["minutes"]),
        transform_audit_ref=bind(delivery),
        r_sofar_bps=10000 * (log(c) - log(100)),
    )
    ref = series_ref("AA", name, review["feeds"])
    refs = ev["approved_refs"] = {"o", f["market_snapshot_ref"], f["transform_audit_ref"], ref}
    first = plan(name)["first_factor_slot"]
    waiting = i < first
    state = dict(
        model_used="WARMUP_DRIFT" if waiting else "VALIDATED",
        waiting=[name] if waiting else [],
        first_factor_slot=first,
        plan_digest=bind(plan(name)),
    )
    refs.add(bind([plan(name)["method"], f["prior_card_id"], end.isoformat(), state]))
    source = end
    converted = dict(transform="MISSING", reason="RT18_CLOCK_WARMUP")
    if not waiting:
        source = end - int(confirmed) * 2 * MINUTE
        active = i == first and (not confirmed or breakout)
        target = dict(
            session_date=DAY,
            series_ref=ref,
            slot_minutes=2,
            slot_end=signal.slot_end,
            available_at=signal.slot_end,
            value=active,
        )
        norm = normalize_seasonal(
            target,
            history[name],
            sessions=sf.daily("current")[1]["clock"]["sessions"],
            fit_at=review["fit_at"],
            series_ref=ref,
            binary=True,
        )
        assert not norm["reason"], norm
        converted = dict(transform="CENTER_BINARY", centered=norm["value"], raw=active, reference_ref=ref)
        obs = dict(
            method=METHOD,
            key=name,
            day=DAY,
            symbol="AA",
            prior_card_id=f["prior_card_id"],
            period=2,
            pattern="hammer",
            phase="confirmation" if confirmed else "weak",
            multiplier=1 if confirmed else 0.25,
            direction=1,
            reset=0,
            formed_at=(source - int(confirmed) * 2 * MINUTE).isoformat(),
            source_bar_end=source.isoformat(),
            effective_from=end.isoformat(),
            due=True,
            active=active,
            boundary=bars[-1 - int(confirmed)][1],
            confirmation_close=bars[-1][3] if confirmed else None,
            history=bind(history[name]),
            original=bars[-1][4],
            prefix=bind(bars),
        )
        if approved:
            refs.add(bind(obs))
    f["factors"] = [
        dict(
            factor_id=name,
            value=converted,
            source_bar_end=source.isoformat(),
            effective_from=f["slot_end"],
        )
    ]
    return m, signal, ev


def run_sample(b, name=CONFIRM):
    m, p = fixture(name)
    s = opened(b, m)
    day = s.activate()
    assert day["slot_ready"], day.get("gaps")
    first = plan(name)["first_factor_slot"]
    out = {}
    for i in sorted({0, first - 1, first, 14}):
        sf.propose(s, i, precomputed=evidence(m, p, i))
        r = out[i] = s.slot(i)
        assert r["forecast"]["kind"] == "PREDICTION", r["forecast"]
    # The next available pair after maturity also has a missing prior body.
    # It must not be admitted merely to make the ledger look complete.
    i = first + 3
    sf.propose(s, i, verify=False, precomputed=evidence(m, p, i))
    out[i] = s.slot(i)
    s.e.execute(s.jobs["review", ""])
    s.e.execute(s.jobs["prepare", "v1"])
    return s, day, out


def read(b, i):
    return approved_view.project(b, sf.et(DAY, "23:59:01").isoformat(), symbol="AA", day=DAY, slot=i)


def score():
    # Twenty comparable closed sessions, first, third, ... active.
    w = [2 ** (-j / 10) for j in reversed(range(20))]
    return 1 - sum(w[::2]) / sum(w)


class ReversalDelivery(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "fixture"
        self.b = Book(self.path, "fixture")
        self.addCleanup(lambda: self.b.close())

    def _check(self, name):
        s, day, records = run_sample(self.b, name)
        i = plan(name)["first_factor_slot"]
        self.assertEqual(records[i - 1]["application"]["waiting"], [name])
        self.assertFalse(records[i - 1]["forecast"]["contributions"])
        self.assertNotIn("reversals", records[i - 1])
        self.assertEqual(records[i + 3]["forecast"]["reason_codes"], ["R02_REVERSAL_BACKGROUND"])
        self.b.close()
        self.b = Book(self.path, "fixture")
        s.reopen(self.b)
        data = read(self.b, i)
        self.assertEqual(data["status"], "mature", data.keys())
        actual = data["label"]["actual_bps"]
        expect = 10000 * log(candle(i + 3)[3] / candle(i)[3])
        self.assertAlmostEqual(actual, expect, 8)
        r = data["issue"]
        self.assertEqual(r["reversals"], records[i]["reversals"])
        obs = r["reversals"][name]
        self.assertIs(obs["active"], True)
        self.assertEqual(obs["boundary"], 97.32)
        self.assertEqual(instant(obs["formed_at"]), sf.et(DAY, "10:00"))
        self.assertEqual(
            instant(obs["effective_from"]), sf.et(DAY, "10:04" if name == CONFIRM else "10:00")
        )
        self.assertEqual(
            instant(obs["source_bar_end"]), sf.et(DAY, "10:02" if name == CONFIRM else "10:00")
        )
        self.assertIn(bind(r["reversals"]), r["envelope"]["input_snapshot_refs"])
        delta = score() * (1 if name == CONFIRM else 0.25)
        forecast = r["forecast"]
        self.assertAlmostEqual(forecast["contributions"][0]["contribution_bps"], delta, 12)
        self.assertAlmostEqual(forecast["r_hat_bps"], forecast["drift_bps"] + delta, 12)
        self.assertAlmostEqual(data["label"]["error_bps"], expect - forecast["r_hat_bps"], 8)
        session = s.e.dates[DAY]
        point = approved_feedback._point(
            day, records[i], data["label"], session, approved_feedback._frozen(day, session)
        )
        self.assertAlmostEqual(point["z"][name], delta, 12)
        self.assertEqual(point["reversal_refs"][name], obs["reference"])
        self.assertEqual(data["training"][0]["decision"], "RETAIN")
        self.assertEqual(data["review"]["metrics"]["n"], len(records) - 1)
        self.assertEqual(self.b.verify()["pending"], 0)
        return records[i], day

    def test_a_later_panel_cannot_shift_the_origin_and_drop_the_opening_wick(self):
        model, panels = deepcopy(fixture(WEAK))
        review = model["factor_review"]
        points = panels[28][WEAK]
        a, b = points[-2:]
        opening = instant(a["slot_end"]) - 30 * MINUTE
        same = series(30, opening, review["feeds"]["equity"], hit=False)
        same[0][1] = 400
        same[-1][:4] = [94.2, 94.32, 93.9, 94.30]
        a.update(value=False, reversal=dict(reset=0, bars=same[:15]))
        b.update(value=True, reversal=dict(reset=2, bars=same[1:]))
        for earlier, later in ((a, b), (b, a)):
            traces = {}
            rev.historical(earlier, WEAK, opening, traces)
            with self.assertRaisesRegex(ValueError, "R02_RESTART_HISTORY"):
                rev.historical(later, WEAK, opening, traces)
        review["history"][WEAK]["28"] = bind(points)
        signed(model, review, sf.daily("current")[1])
        s = opened(self.b, model)
        self.assertTrue(s.activate()["slot_ready"])
        sf.propose(s, 14, verify=False, precomputed=evidence(model, panels, 14, flat=False))
        self.assertEqual(s.slot(14)["forecast"]["reason_codes"], ["R02_RESTART_HISTORY"])

    def test_time_aligned_restart_checks_allow_only_real_intervening_gaps(self):
        from trading_system.slot_opening import historical_restart

        opening = sf.et(DAY, "09:30")
        a, b = opening + 30 * MINUTE, opening + 90 * MINUTE
        for when, reset, valid in (
            (a, 0, True),
            (a, 2, False),
            (b, 0, True),
            (b, 30, False),
            (b, 31, True),
        ):
            pair = [(a, 0), (when, reset)]
            for (one, x), (two, y) in (pair, pair[::-1]):
                traces = {}
                historical_restart(traces, opening, one, x)
                if valid:
                    historical_restart(traces, opening, two, y)
                else:
                    with self.assertRaisesRegex(ValueError, "R02_RESTART_HISTORY"):
                        historical_restart(traces, opening, two, y)

    def test_reversal_requires_the_reviewed_opening_plan_before_activation(self):
        model = deepcopy(fixture(WEAK)[0])
        review = model["factor_review"]
        del review["opening_plan"]
        signed(model, review, sf.daily("current")[1])
        s = opened(self.b, model)
        day = s.activate()
        self.assertTrue(day["issued"])
        self.assertFalse(day["slot_ready"])
        self.assertIn("R02_OPENING_PLAN", day["gaps"])
        self.assertFalse((s.delivery / "0.json").exists())

    def test_formation_uses_the_reviewed_weak_scale_after_centering(self):
        issued, _ = self._check(WEAK)
        self.assertIsNone(issued["reversals"][WEAK]["confirmation_close"])

    def test_delayed_confirmation_survives_an_unrelated_flat_body_and_reload(self):
        r, day = self._check(CONFIRM)
        self.assertEqual(r["reversals"][CONFIRM]["confirmation_close"], 97.5)
        bad = deepcopy(r)
        bad["reversals"][CONFIRM]["boundary"] = 97.30
        with self.assertRaises(ValueError):
            approved_settlement.checked(day, bad)

    def test_unreviewed_breakout_and_invalid_body_cannot_issue(self):
        m, p = fixture(CONFIRM)
        s = opened(self.b, m)
        self.assertTrue(s.activate()["slot_ready"])
        for i, expected in ((16, "R02_REVERSAL_REFERENCE"), (18, "R02_REVERSAL_GEOMETRY")):
            sf.propose(s, i, verify=i == 16, precomputed=evidence(m, p, i, approved=False))
            result = s.slot(i)
            self.assertEqual(result["forecast"]["reason_codes"], [expected])
            self.assertNotIn("reversals", result)
        self.assertFalse(read(self.b, 18).get("label"))

    def test_wick_only_is_a_genuine_zero_and_not_an_unavailable_observation(self):
        m, p = fixture(CONFIRM)
        s = opened(self.b, m)
        self.assertTrue(s.activate()["slot_ready"])
        sf.propose(s, 16, precomputed=evidence(m, p, 16, breakout=False))
        rec = s.slot(16)
        self.assertIs(rec["reversals"][CONFIRM]["active"], False)
        self.assertAlmostEqual(rec["forecast"]["contributions"][0]["contribution_bps"], score() - 1, 12)


class MultiPeriodReversal(TestCase):
    def setUp(self):
        self.opening = sf.et(DAY, "09:30")

    def test_all_delays_open_reset_and_early_close(self):
        for period, weak, confirmed in ((2, 14, 16), (6, 44, 48), (12, 89, 96)):
            for shape, extra in (
                ("hammer", 0),
                ("morning_star", period // 2),
                ("bullish_engulfing", period // 2),
            ):
                for phase, index in (("weak", weak), ("confirmed", confirmed)):
                    key = f"c{period}_{phase}_flag_{shape}"
                    for reset in (0, 1, 7, 12):
                        i = index + extra + ((reset + period - 1) // period) * period // 2
                        self.assertEqual(first_slot(key, 2, reset), i)
                        end = self.opening + (i + 1) * 2 * MINUTE
                        with self.assertRaisesRegex(ValueError, "R02_REVERSAL_WARMUP"):
                            rev._clock(rev.definition(key), self.opening, end - 2 * MINUTE, reset)
                        _, closed = rev._clock(rev.definition(key), self.opening, end, reset)
                        self.assertEqual(closed, end - (2 if phase == "confirmed" else 0) * MINUTE)
                    review = dict(reversal_profile=rev.profile([key]))
                    session = dict(
                        open_at=self.opening.isoformat(), close_at=sf.et(DAY, "13:00").isoformat()
                    )
                    if index + extra >= 102:
                        with self.assertRaisesRegex(ValueError, "R02_REVERSAL_SESSION"):
                            rev.validate(review, [key], session)
                    else:
                        self.assertTrue(rev.validate(review, [key], session))
        self.assertIsNone(rev.definition("c2_confirmed_flag_evening_star"))
        self.assertIsNone(rev.definition("c2_confirmed_hammer"))
        with self.assertRaisesRegex(ValueError, "R02_REVERSAL_PROFILE"):
            rev.validate({}, [WEAK], session)

    def test_all_nine_shapes_and_only_the_first_slot_after_a_real_breakout(self):
        # Mirror the descending trend in price, keeping high and low in order.
        def mirror(b):
            o, h, l, c = b
            return [round(200 - x, 3) for x in (o, l, h, c)]

        background = [candle(i) for i in range(14)]
        assemblies = {
            "hammer": [candle(14)],
            "dragonfly_doji": [[97.2, 97.22, 96.9, 97.21]],
            "inverted_hammer": [[97.04, 97.5, 97.03, 97.14]],
            "bullish_engulfing": [[97.2, 97.21, 96.98, 97], [96.97, 97.24, 96.88, 97.22]],
            "morning_star": [
                [97.4, 97.42, 96.9, 96.95],
                [96.93, 96.99, 96.86, 96.96],
                [96.97, 97.37, 96.91, 97.25],
            ],
        }
        for bear, bull in (
            ("shooting_star", "hammer"),
            ("hanging_man", "inverted_hammer"),
            ("gravestone_doji", "dragonfly_doji"),
            ("bearish_engulfing", "bullish_engulfing"),
        ):
            assemblies[bear] = [mirror(x) for x in assemblies[bull]]
        self.assertEqual(set(assemblies), set(rev.DIRECTIONS))
        for name, segment in assemblies.items():
            direction = rev.DIRECTIONS[name][0]
            raw = (background if direction == 1 else list(map(mirror, background))) + segment
            shapes = list(map(rev._shape, raw))
            end = self.opening + len(raw) * 6 * MINUTE
            weak = rev.definition("c6_weak_flag_" + name)
            confirmed = rev.definition("c6_confirmed_flag_" + name)
            self.assertEqual(weak.multiplier, direction / 4)
            self.assertEqual(confirmed.multiplier, direction)
            self.assertTrue(rev._detect(weak, shapes, end, end), name)
            boundary = max(r[1] for r in segment) if direction == 1 else min(r[2] for r in segment)
            stamp = end + 6 * MINUTE
            for diff, body, expect in (
                (0.01, 0.025, True),
                (0.01, 0, False),
                (0, 0.025, False),
                (-0.01, 0.025, False),
            ):
                close = round(boundary + direction * diff, 4)
                last = rev._shape([close - body, boundary + 0.09, boundary - 0.09, close])
                for delay in (0, 2, 4, 6):
                    self.assertIs(
                        rev._detect(confirmed, shapes + [last], stamp, stamp + delay * MINUTE),
                        expect and delay == 2,
                        (name, diff, body, delay),
                    )

    def test_6_and_12_minute_confirmations_expire_before_the_next_candle(self):
        for period in (6, 12):
            key = f"c{period}_confirmed_flag_hammer"
            n = 16 * period
            rows = []
            hashes = []
            for i in range(n + 4):
                o, h, l, c = candle(i // period)
                rows.append(dict(open=o, high=h, low=l, close=c))
                hashes.append(bind(i))
            prior = dict(
                variance_shares=[dict(bucket_start=self.opening.isoformat())],
                instrument_id="AA",
                target_session=DAY,
                prior_card_id=bind("card"),
            )
            for delay in (2, 4):
                size = n + delay
                end = self.opening + size * MINUTE
                reading = rev.readings(
                    [key],
                    {key: {str((size - 2) % 30): bind("ref")}},
                    prior,
                    rows[:size],
                    hashes[:size],
                    0,
                    end,
                )[key]
                self.assertIs(reading["active"], delay == 2)
                self.assertIs(reading["due"], delay == 2)
                self.assertEqual(reading["original"], hashes[n - 1])
                self.assertEqual(reading["boundary"], 97.32)
                self.assertEqual(instant(reading["formed_at"]), self.opening + (n - period) * MINUTE)

    def test_history_cannot_relabel_a_touch_or_append_a_future_close(self):
        p = dict(
            slot_end=sf.et(DAY, "10:04").isoformat(),
            value=True,
            reversal=dict(reset=0, bars=series(16, self.opening, "AA")),
        )
        rev.historical(p, CONFIRM, self.opening, {})
        for violation in ("value", "extra", "touch", "reuse"):
            v = deepcopy(p)
            bars = v["reversal"]["bars"]
            if violation == "value":
                v["value"] = 1
            elif violation == "extra":
                bars.append(bars[0])
            elif violation == "touch":
                bars[-1][3] = 97.32
            else:
                bars[-1][4] = bars[0][4]
            with self.assertRaisesRegex(ValueError, "R02_REVERSAL_HISTORY"):
                rev.historical(v, CONFIRM, self.opening, {})

    def test_separately_reviewed_timeframes_cannot_invent_highs_or_disagree_on_opens(self):
        parts = [candle(i) + [bind(i)] for i in range(3)]
        joined = [100, 100.05, 99.35, 99.4, parts[2][4]]

        def exchange(trace, x):
            rev._agree(trace, self.opening, 0, 6, x)

        for reverse in (False, True):
            for j, p in ((0, 100.01), (1, 100.06), (2, 99.37), (3, 99.41), (None, None)):
                row = list(joined)
                if j is not None:
                    row[j] = p
                traces = {}

                def both():
                    if reverse:
                        exchange(traces, row)
                    for i, item in enumerate(parts):
                        rev._agree(traces, self.opening, i * 2, 2, item)
                    if not reverse:
                        exchange(traces, row)

                if j is None:
                    both()
                else:
                    with self.assertRaisesRegex(ValueError, "R02_REVERSAL_HISTORY"):
                        both()
