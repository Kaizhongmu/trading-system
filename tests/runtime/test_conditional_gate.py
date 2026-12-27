"""One independently reviewed conditional table from training to a settled six-minute issue."""
from contextlib import contextmanager
from functools import lru_cache
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from trading_system import conditional_gate as gate, kernel
from trading_system.runtime import (
    approved_view,
    approved_feedback,
    learn,
    signal_kernel,
    signal_training as train,
)
from trading_system.runtime.book import Book
from trading_system.runtime import approved_settlement, approved_shadow
from trading_system.runtime.outcomes import bind

if __package__:
    from . import approved_slot_fixture as sf, test_learn as learning
else:
    import approved_slot_fixture as sf, test_learn as learning

DAY = sf.DAY


def fitted(key="range_bound"):
    r = {"range_bound": 0.6, "trend": 0.3, "event": 0.1}
    if key == "trend_strong":
        r.update(range_bound=0.2, trend=0.7)
    if key == "no_dominant":
        r = dict.fromkeys(r, 1 / 3)
    series = [
        dict(
            day=f"2026-01-0{i}",
            win=SimpleNamespace(sigma_bps=12.0),
            drift=1.0,
            z={"spread_bps": float(i)},
            y=4.0 * i,
            probs=r,
            key=key,
        )
        for i in range(1, 7)
    ]
    return train.fit_model(series, ["spread_bps"], train.parameters({}), gated=True)["gate"]


@contextmanager
def extreme_day():
    """Rebuild M2 from 252 preceding observations, including the empirical cutoff."""
    source = sf.qa.qa.source

    def history():
        data = source()
        for row in data["sigma_history"][:227]:
            row["sigma_day_bps"] = 1
        return data

    with patch.object(sf.qa.qa, "source", side_effect=history):
        raw = sf.dump(**sf.qa.package(symbol="AA", event="current"))
    d = sf.qa.read(raw, symbol="AA")
    assert d["prior"]["q_sigma"] == 227 / 252, d["prior"]["q_sigma"]

    @lru_cache(maxsize=6)
    def local(i, event):
        return sf.qa._slot_inputs(d, i, rising=True)

    with patch.object(sf, "daily", return_value=(raw, d)), patch.object(
        sf, "original", side_effect=local
    ):
        yield d


def package(model=None, *, table=None, mutate=None):
    daily = sf.daily("current")[1]
    m = deepcopy(model or sf.original(0, "current")[0])
    review, training = m["factor_review"], m["model"]
    m["table"] = table if table is not None else fitted()
    grant = dict(
        mode="LOOKUP",
        table_version=gate.VERSION,
        table_ref=bind(m["table"]),
        validation_ref=review["evaluation"]["review_ref"],
    )
    training["g"] = grant
    if mutate:
        mutate(m)
    first = [daily["prior"], daily["session"], training, m["table"], m["as_of"], 2, m["threshold"]]
    review["input_hash"] = bind([*first, daily["clock"]])
    review["training_digest"] = bind([training, review["evaluation"], review["family"], review["t22"]])
    m["gate_evidence"][-2:] = [
        grant["table_ref"],
        grant["validation_ref"],
        review["training_digest"],
        bind(review),
    ]
    m["verified_digest"] = bind([*first, m["gate_evidence"], daily["clock"], review])
    return m


def open_day(b, model):
    with patch.object(sf, "original", return_value=(model, None, None)):
        s = sf.Sample(b, event="current")
    return s, s.activate()


def deliver(s, model, index):
    _, signal, ev = deepcopy(sf.original(index, "current"))
    ev["receipt"] = sf.witnessed(model, vars(signal), ev, ev["approved_refs"])
    s.deliver(index, source=(model, signal, ev))
    return s.slot(index)


def settled(b, model):
    s, day = open_day(b, model)
    assert day["slot_ready"], day["gaps"]
    records = {}
    for i in (0, 3):
        if i:
            s.reopen(b)
        records[i] = deliver(s, model, i)
        assert records[i]["forecast"]["kind"] == "PREDICTION", records[i]["forecast"]
    s.e.execute(s.jobs["review", ""])
    s.e.execute(s.jobs["prepare", "v1"])
    x = approved_view.project(b, sf.et(DAY, "23:59:01").isoformat(), symbol="AA", day=DAY, slot=0)
    return s, day, records, x


class Conditional(TestCase):
    def test_same_version_for_research_and_approved_high_volatility_and_events(self):
        p = dict(trend=0.7, range_bound=0.2, event=0.1)
        table = fitted("trend_strong")
        gate.check_table(table, bind(table))
        self.assertAlmostEqual(table["extreme_trend_strong"], 1.2)
        cases = (
            (0.89, False, "trend_strong"),
            (0.9, False, "extreme_trend_strong"),
            (0.91, True, "event"),
        )
        for q, news, key in cases:
            prior = dict(q_sigma=q, mu_id=85.0, sigma_day=100.0)
            self.assertEqual(signal_kernel.branch(prior, p, news), key)
            self.assertEqual(
                gate.branch(p, major_news=news, q_sigma=q, mu_id_bps=85, sigma_day_bps=100), key
            )
        self.assertEqual(
            kernel.gate_branch(p, major_news=False, q_sigma=0.90, mu_id_bps=85, sigma_day_bps=100),
            "extreme",
        )
        self.assertEqual(table["range_bound"], 1.0)
        self.assertEqual(table["extreme_range_bound"], 1.0)
        for edit, why in (
            (dict(extreme_trend_strong=1.5), "GATE_EXTREME"),
            (dict(range_bound=0.99), "GATE_VALUE"),
            (dict(event=False), "GATE_VALUE"),
            (dict(extra=1), "UNMAPPED_GATE"),
        ):
            bad = dict(table, **edit)
            with self.assertRaisesRegex(ValueError, why):
                gate.check_table(bad, bind(bad))

    def test_learning_key_binds_exact_pseudocount_and_fallback(self):
        calendar = learning.create_calendar()
        at = "2026-12-21T23:59:00-05:00"
        args = dict(at=at, previous=None, calendar=calendar, sources=[learning.evidence("gate_lookup")])
        m = dict(sf.SETTINGS, signal=dict(gate_pseudocount=3))
        a = learn.propose(settings=sf.SETTINGS, **args)[0]
        b = learn.propose(settings=m, **args)[0]
        self.assertNotEqual(a["rule_key"], b["rule_key"])
        self.assertIn("a=3.0", b["formula"])
        self.assertIn("unclassified use g=1", b["formula"])
        valid, bad = learn.review_candidates([a, b], learn._dates(calendar, at), at, {}, settings=m)
        self.assertEqual(valid, [b])
        self.assertEqual(len(bad), 1)

    def test_unreachable_branch_or_unverified_table_blocks_slot_but_keeps_prior(self):
        bad = fitted()
        del bad["extreme_trend_strong"]
        for m, code in (
            (package(table=bad), "UNMAPPED_GATE"),
            (package(mutate=lambda m: m["model"]["g"].update(table_ref="a" * 64)), "GATE_TABLE_PIN"),
            (package(mutate=lambda m: m["model"]["g"].update(validation_ref="other")), "GATE_VALIDATION"),
        ):
            with self.subTest(reason=code), TemporaryDirectory() as tmp:
                b = Book(Path(tmp).resolve() / "fixture", "fixture")
                try:
                    s, row = open_day(b, m)
                    self.assertTrue(row["issued"])
                    self.assertFalse(row["slot_ready"])
                    self.assertIn(code, row["gaps"])
                finally:
                    b.close()

    def test_extreme_card_from_252_days_reaches_actual_m3_and_label(self):
        with TemporaryDirectory() as temp, extreme_day() as d:
            b = Book(Path(temp).resolve() / "fixture", "fixture")
            try:
                m = package(table=fitted("no_dominant"))
                _, day, rows, x = settled(b, m)
                f = rows[0]["forecast"]
                prior = d["prior"]
                self.assertEqual(prior["prior_card_id"], f["prior_card_id"])
                self.assertEqual(f["g_branch"], "extreme_no_dominant")
                self.assertAlmostEqual(f["g"], m["table"]["no_dominant"] * 0.8)
                self.assertEqual(day["frozen_model"]["news"], ["event", 1.0])
                self.assertEqual(x["issue"]["forecast"], f)
                self.assertAlmostEqual(x["label"]["actual_bps"] - f["r_hat_bps"], x["label"]["error_bps"])
                self.assertEqual(x["review"]["metrics"]["n"], 1)
                self.assertEqual(b.verify()["pending"], 0)
            finally:
                b.close()

    def test_approved_prediction_label_and_review_use_the_same_frozen_table(self):
        with TemporaryDirectory() as temp:
            b = Book(Path(temp).resolve() / "fixture", "fixture")
            try:
                m = package()
                s, day, rows, x = settled(b, m)
                f = rows[0]["forecast"]
                self.assertEqual(x["status"], "mature")
                self.assertEqual(f["g_branch"], "range_bound")
                self.assertEqual(f["g"], m["table"]["range_bound"])
                self.assertLess(f["g"], 1.0)
                raw = rows[0]["features"]["factors"][0]["value"]["z"]
                self.assertAlmostEqual(f["r_hat_bps"], f["drift_bps"] + f["g"] * raw)
                self.assertEqual(x["issue"]["forecast"], f)
                self.assertEqual(x["daily"]["conditional"]["table"], m["table"])
                self.assertEqual(x["daily"]["model_digest"], m["verified_digest"])
                self.assertAlmostEqual(x["label"]["actual_bps"] - f["r_hat_bps"], x["label"]["error_bps"])
                self.assertGreaterEqual(x["review"]["metrics"]["n"], 1)
                self.assertEqual(x["training"][0]["decision"], "RETAIN")
                self.assertEqual(b.verify()["pending"], 0)
                changed = deepcopy(rows[0])
                changed["forecast"]["g"] = 1.0
                changed["envelope"] = approved_shadow._message(day, changed, code=day["code"])
                with self.assertRaisesRegex(ValueError, "SHADOW_FIT_CHANGED"):
                    approved_settlement.checked(day, changed)
                day["frozen_model"]["normal"][1] = 1
                with self.assertRaisesRegex(ValueError, "SHADOW_FIT_CHANGED"):
                    approved_feedback._frozen(day, s.e.dates[DAY])
            finally:
                b.close()
