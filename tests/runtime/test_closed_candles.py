"""Full R02 exchange for reviewed candles using only generated anonymous bars."""
from copy import deepcopy
from datetime import timedelta
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, decode, digest, instant
from trading_system.factor_delivery import series_ref, DECISION, inspect_minutes, checked_values
from trading_system.runtime import approved_view
from trading_system.runtime.book import Book
from trading_system.runtime.feature_producer import PRODUCER
from trading_system.runtime.outcomes import bind
from trading_system.seasonality import normalize_seasonal

if __package__:
    from . import approved_slot_fixture as sf
else:
    import approved_slot_fixture as sf

PROFILE = "closed-candles/1"
FACTORS = ("c12_upper_long", "c2_close_pos", "c6_body_ratio")


def exercise_model(factors=FACTORS, profile=PROFILE, indices=(6, 9)):
    m, signal, ev = deepcopy(sf.original(0, "current"))
    model, review = m["model"], m["factor_review"]
    saved = sf.daily("current")[1]
    coeff = [
        dict(factor_id=k, weight_bps=round(1 / (j + 1), 4), uncertainty_ref="u")
        for j, k in enumerate(sorted(factors))
    ]
    model["coefficients"] = {k: coeff for k in model["coefficients"]}
    initial = [saved["prior"], saved["session"], model, m["table"], m["as_of"], 2, m["threshold"]]
    clock = saved["clock"]
    if profile is not None:
        review["feature_set"] = profile
    review["input_hash"] = bind(initial + [clock])
    review["training_digest"] = bind([model, review["evaluation"], review["family"], 0.05])
    review["history"] = {k: {} for k in factors}
    panels = {}
    for i in indices:
        offset = 2 * i % 30
        group = panels[offset] = {}
        for name in factors:
            ref = series_ref("AA", name, review["feeds"])
            history = sf.qa._panel(review["feeds"], ref, offset)
            if name in ("c12_upper_long", "c2_near"):
                history = [
                    dict(row, value=bool(row["value"] % 2))
                    for j, row in enumerate(history)
                    if j % 252 >= 232
                ]
            group[name] = history
            review["history"][name][str(offset)] = bind(history)
    gates = m["gate_evidence"]
    gates[-2:] = [review["training_digest"], bind(review)]
    m["verified_digest"] = bind(initial + [gates, clock, review])
    return m, panels


def evidence(model, panels, index, *, ready=True, supplied=None, waiting=()):
    """Rebuild normalized inputs from raw minute OHLC, without the feature producer."""
    from fractions import Fraction

    _, signal, ev = deepcopy(sf.original(index, "current"))
    history = panels[2 * index % 30]
    original = ev["delivery"]
    original["history"] = history
    f = ev["features"]
    ev["approved_refs"].discard(f["transform_audit_ref"])
    f["transform_audit_ref"] = digest(canonical(original))
    ev["approved_refs"].add(f["transform_audit_ref"])
    if not ready:
        return model, signal, ev
    minutes = [decode(row["raw"].encode()) for row in original["minutes"]["equity"]]
    rows = [{key: Fraction(str(r[key])) for key in ("open", "high", "low", "close")} for r in minutes]
    saved = sf.daily("current")[1]
    review = model["factor_review"]
    end = instant(f["slot_end"])
    factors = []
    for name in sorted(history):
        if name in waiting:
            ev["approved_refs"].add(series_ref("AA", name, review["feeds"]))
            factors.append(
                dict(
                    factor_id=name,
                    source_bar_end=f["slot_end"],
                    effective_from=f["slot_end"],
                    value=dict(transform="MISSING", reason="RT18_CLOCK_WARMUP"),
                )
            )
            continue
        other = supplied and name in supplied
        width = 2 if other else int(name[1 : name.index("_")])
        stop = len(rows) // width * width
        bars = rows[stop - width : stop]
        a, z = bars[0]["open"], bars[-1]["close"]
        h, l = max(x["high"] for x in bars), min(x["low"] for x in bars)
        if other:
            value, reference = supplied[name]
            ev["approved_refs"].add(reference)
        elif name == "c2_close_pos":
            value = float((z - l) / (h - l))
        elif name == "c2_near":
            before = rows[stop - 12 : stop - 2]
            assert len(before) == 10
            spans = [
                max(x["high"] for x in before[j : j + 2]) - min(x["low"] for x in before[j : j + 2])
                for j in range(0, 10, 2)
            ]
            value = 25 * abs(a - before[-1]["close"]) <= sum(spans)
        elif name == "c12_upper_long":
            value = h - max(z, a) > abs(z - a)
        elif name == "c6_marubozu_x_high_distance":
            body = abs(a - z)
            self_upper, self_lower = h - max(a, z), min(a, z) - l
            active = 10 * body >= 9 * (h - l) and 20 * max(self_upper, self_lower) <= h - l
            now, high = float(rows[-1]["close"]), float(max(row["high"] for row in rows))
            value = int(active) * (now - high) / now * 10000 / saved["prior"]["sigma_day_bps"]
        else:
            assert name == "c6_body_ratio"
            value = float(abs(a - z) / (h - l))
        ref = series_ref("AA", name, review["feeds"])
        target = dict(
            session_date=sf.DAY,
            series_ref=ref,
            slot_minutes=2,
            slot_end=f["slot_end"],
            available_at=f["slot_end"],
            value=value,
        )
        result = normalize_seasonal(
            target,
            history[name],
            sessions=saved["clock"]["sessions"],
            fit_at=review["fit_at"],
            series_ref=ref,
            binary=type(value) is bool,
        )
        assert not result["reason"], result
        measured = dict(raw=value, reference_ref=ref)
        if type(value) is bool:
            measured.update(transform="CENTER_BINARY", centered=result["value"])
        else:
            measured.update(transform="WINSOR_Z", z=result["value"], r02_decision_ref=DECISION)
        closed = end if "_x_" in name else end - timedelta(minutes=len(rows) - stop)
        factors.append(
            dict(
                factor_id=name,
                source_bar_end=closed.isoformat(),
                effective_from=f["slot_end"],
                value=measured,
            )
        )
        ev["approved_refs"].add(ref)
    f["factors"] = factors
    return model, signal, ev


def opened(book, model):
    with patch.object(sf, "original", return_value=(model, None, None)):
        return sf.Sample(book, event="current", alter=dict(producer=PRODUCER))


class ClosedCandleDelivery(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.book = Book(self.root / "fixture", "fixture")
        self.addCleanup(lambda: self.book.close())

    def test_inputs_from_three_closed_periods_reach_the_same_model(self):
        model, panels = exercise_model()
        sample = opened(self.book, model)
        locked = sample.activate()
        self.assertTrue(locked["slot_ready"], locked.get("gaps"))
        for index in (6, 9):
            sf.propose(sample, index, precomputed=evidence(model, panels, index))
            row = sample.slot(index)
            self.assertEqual(row["forecast"]["kind"], "PREDICTION", row["forecast"])
            self.assertEqual(row["forecast"]["prior_card_id"], locked["prior"]["prior_card_id"])
            self.assertEqual({x["factor_id"] for x in row["forecast"]["contributions"]}, set(FACTORS))
            self.assertEqual(row["forecast"]["cost"]["direction"], "NONE")
        self.book.close()
        self.book = Book(self.root / "fixture", "fixture")
        sample.reopen(self.book)
        result = approved_view.project(
            self.book, sf.et(sf.DAY, "09:50:09").isoformat(), symbol="AA", day=sf.DAY, slot=6
        )
        self.assertEqual(result["status"], "mature")
        self.assertEqual(result["uses"], 2)
        issue = result["issue"]
        expected = 10000 * log(103.80 / 103.20)
        self.assertAlmostEqual(result["label"]["actual_bps"], expected)
        self.assertAlmostEqual(result["label"]["error_bps"], expected - issue["forecast"]["r_hat_bps"])
        self.assertEqual(self.book.verify()["pending"], 0)

    def test_clock_values_and_location_are_recomputed_on_the_receiving_side(self):
        key = "c6_marubozu_x_high_distance"
        model, panels = exercise_model(FACTORS + (key,), indices=(6,))
        saved = sf.daily("current")[1]
        frozen = canonical(
            dict(
                review=model["factor_review"],
                session=saved["session"],
                prior=saved["prior"],
                as_of=model["as_of"],
                sessions=saved["clock"]["sessions"],
            )
        )
        _, _, ev = evidence(model, panels, 6)
        delivery, f = ev["delivery"], ev["features"]
        _, tapes = inspect_minutes(frozen, delivery["minutes"], health=ev["health"])

        def receive(features):
            return checked_values(
                frozen, delivery, features=features, tapes=tapes, approved_refs=ev["approved_refs"]
            )

        scores = receive(f)
        by_id = {row["factor_id"]: row for row in f["factors"]}
        self.assertEqual(set(scores), set(by_id))
        self.assertLess(by_id[key]["value"]["raw"], 0)
        self.assertEqual(by_id[key]["source_bar_end"], f["slot_end"])
        self.assertNotEqual(instant(by_id["c12_upper_long"]["source_bar_end"]), instant(f["slot_end"]))
        for factor, field, wrong in (
            ("c12_upper_long", "source_bar_end", "09:44"),
            ("c6_body_ratio", "source_bar_end", "09:36"),
            ("c2_close_pos", "source_bar_end", "09:46"),
            ("c6_body_ratio", "effective_from", "09:42"),
            (key, "source_bar_end", "09:42"),
            (key, "raw", 0),
            ("c12_upper_long", "raw", True),
            ("c2_close_pos", "z", 42),
        ):
            with self.subTest(factor=factor, field=field, wrong=wrong):
                altered = deepcopy(f)
                item = next(row for row in altered["factors"] if row["factor_id"] == factor)
                if field in {"source_bar_end", "effective_from"}:
                    item[field] = sf.et(sf.DAY, wrong).isoformat()
                else:
                    item["value"][field] = wrong
                with self.assertRaisesRegex(ValueError, "R02_MISMATCH"):
                    receive(altered)
        sample = opened(self.book, model)
        self.assertTrue(sample.activate()["slot_ready"])
        sf.propose(sample, 6, precomputed=evidence(model, panels, 6))
        issued = sample.slot(6)
        self.assertEqual(issued["forecast"]["kind"], "PREDICTION", issued)
        self.assertIn(key, {term["factor_id"] for term in issued["forecast"]["contributions"]})

    def test_missing_profile_or_forged_period_cannot_replace_a_review(self):
        for factors, profile, reason in (
            (("c6_body_ratio",), None, "R02_UNSUPPORTED"),
            (("c6_body_ratio",), "closed-candles/2", "R02_FEATURE_SET"),
            (("c8_body_ratio",), PROFILE, "R02_UNSUPPORTED"),
            (("c6_future_label",), PROFILE, "R02_UNSUPPORTED"),
            (("c6_body_ratio_x_high_distance",), PROFILE, "R02_UNSUPPORTED"),
        ):
            with self.subTest(case=factors), TemporaryDirectory() as temp:
                b = Book(Path(temp).resolve() / "fixture", "fixture")
                try:
                    model, _ = exercise_model(factors, profile, indices=())
                    locked = opened(b, model).activate()
                    self.assertFalse(locked["slot_ready"])
                    self.assertIn(reason, locked["gaps"])
                finally:
                    b.close()

    def test_open_period_stays_unavailable_and_next_close_is_not_backdated(self):
        model, panels = exercise_model(("c12_upper_long",), indices=(4, 5))
        sample = opened(self.book, model)
        self.assertTrue(sample.activate()["slot_ready"])
        first = evidence(model, panels, 4, ready=False)
        out = sf.propose(sample, 4, precomputed=first, verify=False)
        self.assertEqual(out[1]["reason"], "R02_CANDLE_12M_WARMUP", out)
        self.assertFalse((sample.delivery / "4.json").exists())
        early = sample.slot(4)
        self.assertIn("R02_CANDLE_12M_WARMUP", early["forecast"]["reason_codes"])
        sf.propose(sample, 5, precomputed=evidence(model, panels, 5))
        row = sample.slot(5)
        self.assertEqual(row["forecast"]["kind"], "PREDICTION")
        self.assertEqual(instant(row["features"]["factors"][0]["source_bar_end"]), sf.et(sf.DAY, "09:42"))
        self.assertEqual(self.book.read("approved_forecast", sf.DAY + "/4"), early)
