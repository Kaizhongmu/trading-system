"""Anonymous prefix tests for the frozen residual reversal study."""
from copy import deepcopy
from datetime import timedelta
from math import log
from pathlib import Path
from statistics import NormalDist
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import instant
from trading_system.runtime import candle_signal, signal
from trading_system.runtime.book import Book, selection
from trading_system.runtime.engine import Engine
from trading_system.runtime.minute_residual import residual_comparison
from trading_system.runtime.signal_factors import pin
from trading_system.runtime.signal_kernel import finish_issue
from trading_system.slots import HORIZON, MINUTE
from test_application import FIRST, LAST, SETTINGS, fill
from test_recovery import stamp
from test_signal import calendar, minutes, prior


def issue(size=90, *, width=2, rank=0.2, shock=0):
    cal = calendar()
    session = next(row for row in cal if row["session_date"] == FIRST)
    settings = selection("TEST", "MKT", "SEC", minutes=width)
    card = prior(FIRST, 210, width)
    card.update(q_sigma=rank, day_slot=dict(parameters=candle_signal.parameters(settings)))
    model = signal.train(
        settings=settings,
        at="2026-11-26T23:59:00-05:00",
        samples=[],
        calendar=cal,
        previous=None,
        mode="fixture",
        weekly=True,
        candidates=[],
    )
    end = instant(session["open_at"]) + size * MINUTE
    at = (end + timedelta(seconds=8)).isoformat()
    data = minutes(session, size)
    bar = data["TEST"][-1]
    bar.update(close=bar["close"] + shock, low=bar["low"] - abs(shock), high=bar["high"] + abs(shock))
    kwargs = dict(settings=settings, at=at, session=session, model=model, card=card)
    f = signal.features(minutes=data, **kwargs)
    p = signal.predict(features=f, slot=size // width - 1, **kwargs)
    f, p = finish_issue(f, p, at)
    return p, card, f, data


def reseal(packet):
    packet["digest"] = pin({k: v for k, v in packet.items() if k != "digest"})


class MinuteResidual(TestCase):
    def test_closed_prices_all_widths_same_horizon_and_unmodified_candles(self):
        for width in (1, 2, 3, 6):
            with self.subTest(width=width):
                p, card, f, data = issue(150, width=width)
                before = deepcopy((p, card, f))
                trial = residual_comparison("replay", p, card, f, at=p["issued_at"])
                self.assertEqual(before, (p, card, f))
                self.assertIsNone(p["controls"]["ofi"])
                self.assertNotIn("ofi", trial)
                self.assertEqual(instant(p["horizon_end"]) - instant(p["slot_end"]), HORIZON)
                self.assertEqual(trial["phase"], "close")
                self.assertEqual(trial["sigma_bps"], p["sigma_bps"])
                self.assertEqual(trial["primary"], p["digest"])
                stock, market, sector = (
                    10000 * log(rows[-1]["close"] / rows[-1 - width]["close"])
                    for rows in (data["TEST"], data["MKT"], data["SEC"])
                )
                residual = stock - 1.5 * market - 0.5 * sector
                self.assertAlmostEqual(trial["residual_bps"], residual)
                mean = p["candle_bps"] - 0.125 * residual
                self.assertAlmostEqual(trial["mean_bps"], mean)
                self.assertAlmostEqual(trial["p_up"], NormalDist().cdf(mean / p["sigma_bps"]))

    def test_phase_rank_and_both_caps(self):
        for size, rank, phase, state, fraction in (
            (88, 0.49, "open", "low", 0.125),
            (90, 0.49, "middle", "low", 0.25),
            (148, 0.5, "middle", "high", 0.125),
            (150, None, "close", "unknown", 0.0625),
        ):
            p, card, f, _ = issue(size, rank=rank)
            trial = residual_comparison("fixture", p, card, f, at=p["issued_at"])
            self.assertEqual(
                (trial["phase"], trial["risk_state"], trial["reversal_fraction"]),
                (phase, state, fraction),
            )
        for sign in (1, -1):
            p, card, f, _ = issue(shock=2 * sign)
            trial = residual_comparison("fixture", p, card, f, at=p["issued_at"])
            self.assertEqual(trial["drift"], -sign * p["sigma_bps"] / 2)

    def test_local_warmup_wrong_card_bad_clocks_and_missing_or_rewritten_inputs(self):
        p, card, f, _ = issue()
        at = p["issued_at"]
        self.assertIsNone(residual_comparison("local", p, card, f, at=at))
        self.assertIsNone(residual_comparison("fixture", p, dict(card, beta_sector=2), f, at=at))
        for changes in (
            dict(model_used="WARMUP_DRIFT"),
            dict(mean_bps=None),
            dict(production=True),
            dict(horizon_end=at),
            dict(issued_at=stamp(t="11:00:11")),
        ):
            bad = dict(p, **changes)
            reseal(bad)
            self.assertIsNone(residual_comparison("fixture", bad, card, f, at=bad["issued_at"]))
        for key in ("sector", "market", "symbol", "residual"):
            changed = deepcopy(f)
            feeds = changed["quality"]["feeds"]
            if key == "sector":
                del feeds[key]
            elif key == "market":
                feeds[key]["available_at"] = stamp(t="11:00:09")
            elif key == "symbol":
                feeds[key]["end"] = stamp(t="11:01")
            else:
                changed["raw"]["residual_bps"] *= -1
            reseal(changed)
            bad = dict(p, features_digest=changed["digest"])
            reseal(bad)
            self.assertIsNone(residual_comparison("fixture", bad, card, changed, at=at))

    def test_missing_trial_parameters_never_cancel_an_issue_or_its_mature_label(self):
        from trading_system.runtime import result

        path = Path.read_bytes
        spec = "minute-residual-v1.json"

        def read(file):
            if file.name == spec:
                raise FileNotFoundError()
            return path(file)

        with TemporaryDirectory() as tmp:
            book = Book(Path(tmp) / "fixture", "fixture")
            try:
                book.select(stamp(), **SETTINGS)
                engine = Engine(book, FIRST, LAST)
                fill(engine, n=12)
                at = stamp(t="09:44:09")
                with patch.object(Path, "read_bytes", read):
                    engine.run(through=at)
                row = book.read("slot", FIRST + "/2")
                self.assertNotIn("residual_comparison", row)
                self.assertEqual(row["residual_gap"], "RESIDUAL_SPEC_UNAVAILABLE")
                view = result.project(book, at, symbol=SETTINGS["symbol"], day=FIRST, slot=2)
                self.assertEqual(view["status"], "mature")
                self.assertEqual(view["residual_gap"], row["residual_gap"])
                self.assertNotIn("residual_comparison", view)
            finally:
                book.close()

    def test_restart_uses_issued_parameters_but_a_new_activation_rechecks_the_file(self):
        from trading_system.runtime import evaluation, metrics, minute_residual, result

        path = Path.read_bytes

        def changed(file):
            raw = path(file)
            if file.name == "minute-residual-v1.json":
                return raw.replace(b'"reversal_fraction": 0.25', b'"reversal_fraction": 0.11')
            return raw

        def start(folder):
            b = Book(folder, "fixture")
            b.select(stamp(), **SETTINGS)
            e = Engine(b, FIRST, LAST)
            fill(e, n=14)
            e.run(through=stamp(t="09:44:09"))
            return b

        at = stamp(t="09:44:09")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = start(root / "fixture")
            try:
                original = metrics.report(first, FIRST, FIRST, at)
                self.assertEqual(original["accuracy"]["six_minutes"]["residual_comparison"]["issued"], 7)
            finally:
                first.close()
            with patch.object(Path, "read_bytes", changed):
                resumed = Book(root / "fixture", "fixture")
                try:
                    self.assertEqual(original, metrics.report(resumed, FIRST, FIRST, at))
                    self.assertEqual(
                        evaluation.audit(resumed, original)["accuracy"], original["accuracy"]
                    )
                    slot = resumed.read("slot", FIRST + "/2")
                    daily = resumed.read("daily", FIRST)
                    daily["minute_residual_parameters"]["reversal_fraction"] = 0.11
                    with self.assertRaises(minute_residual.MissingSpecification):
                        minute_residual.recorded("fixture", slot, daily)
                finally:
                    resumed.close()
                other = start(root / "second" / "fixture")
                try:
                    view = result.project(other, at, symbol=SETTINGS["symbol"], day=FIRST, slot=2)
                    self.assertEqual(view["status"], "mature")
                    self.assertEqual(view["residual_gap"], "RESIDUAL_SPEC_UNAVAILABLE")
                    fresh = metrics.report(other, FIRST, FIRST, at)["accuracy"]["six_minutes"]
                    self.assertNotIn("residual_comparison", fresh)
                    self.assertEqual(fresh["issued"], 7)
                finally:
                    other.close()

    def test_same_application_issue_before_labels_ignores_late_revision(self):
        def prefix(revision):
            with TemporaryDirectory() as tmp:
                book = Book(Path(tmp) / "fixture", "fixture")
                try:
                    book.select(stamp(), **SETTINGS)
                    engine = Engine(book, FIRST, LAST)
                    fill(engine, n=12)
                    at = stamp(t="09:36:08")
                    if revision:
                        bar = engine.feed.price("AAA", FIRST, at, end=stamp(t="09:36"))
                        engine.feed.put(dict(bar, available_at=stamp(t="09:36:30"), high=82, close=81))
                    engine.run(through=at)
                    self.assertFalse(list(book.rows("slot", at, labeled=True)))
                    row = book.read("slot", FIRST + "/2")
                    card = book.read("daily", FIRST)["card"]
                    trial = residual_comparison(
                        book.mode, row["prediction"], card, row["features"], at=at
                    )
                    self.assertEqual(row["residual_comparison"], trial)
                    self.assertEqual(trial["version"], "SV133-R1")
                    self.assertEqual(trial["risk_state"], "unknown")
                    self.assertEqual(trial["issued_at"], at)
                    self.assertEqual(row, book.read("slot", FIRST + "/2"))
                    return trial
                finally:
                    book.close()

        self.assertEqual(prefix(False), prefix(True))
