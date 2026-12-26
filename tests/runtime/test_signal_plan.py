"""RT18. Synthetic trading clocks and closed-minute prefixes, no external book."""
from copy import deepcopy
from datetime import timedelta
from unittest import TestCase, skipUnless

from trading_system.core import instant
from trading_system.runtime import book, signal
from trading_system.runtime.signal_checks import GAINS, planned, run_trial
from trading_system.runtime.signal_factors import pin
from trading_system.runtime.signal_plan import first_slot, frozen_plan
from trading_system.runtime.signal_review import _shadow_day
from trading_system.runtime.signal_training import DEFAULTS, collect, eligible
from trading_system.runtime.study_map import CONFIRM
from trading_system.slots import MINUTE

if __package__:
    from .test_signal import calendar, minutes, prior
    from .test_signal_review import HAS_TEST_DEPS, example
else:
    from test_signal import calendar, minutes, prior
    from test_signal_review import HAS_TEST_DEPS, example

MOM = "momentum_5m"
MEAN = "c2_doji_body_ratio_x_ma10_distance"


def seal(record):
    record["digest"] = pin({k: v for k, v in record.items() if k != "digest"})
    return record


def fit(names):
    return dict(
        factors=list(names),
        gate={},
        regimes={k: dict.fromkeys(names, 0.2) for k in ("trend", "range", "event")} if names else {},
    )


class ClockPlan(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cal = calendar()
        cls.day = "2026-12-21"
        cls.session = next(d for d in cls.cal if d["session_date"] == cls.day)
        cls.start = instant(cls.session["open_at"])
        cls.close = instant(cls.session["close_at"])
        cls.at = "2026-12-21T23:59:00-05:00"
        cls.data = minutes(cls.session, 390)
        cls.models = {}
        cls.prefixes = {}
        cls.tapes = {}

    def context(self, width=2):
        if width not in self.models:
            settings = book.selection("TEST", "MKT", "SEC", minutes=width)
            model = signal.train(
                settings=settings,
                at="2026-12-20T23:59:00-05:00",
                calendar=self.cal,
                previous=None,
                weekly=False,
                samples=[],
                candidates=[],
                mode="fixture",
            )
            self.models[width] = dict(
                settings=settings, card=prior(self.day, 390, width), session=self.session, model=model
            )
        return self.models[width]

    def model(self, names, *, width=2, shadow=None, active=True):
        model = deepcopy(self.context(width)["model"])
        control = fit(names)
        model["active" if active else "study"] = control
        if shadow is not None:
            model["shadow"] = dict(
                incumbent=control,
                fit=fit(shadow),
                candidate_id="new",
                version="trial",
                started_at=model["fit_at"],
            )
        model["factor_pool"] = list(dict.fromkeys([*names, *(shadow or [])]))
        model["warmup_plan"] = frozen_plan(control, model["shadow"], width)
        stats = {
            name: ([0, 1, None, None] if name == "c2_upper_long" else [0, 1, -1000, 1000])
            for name in model["factor_pool"]
        }
        model["seasonal"]["390"] = dict(
            slots={str(i): dict(stats) for i in range(384 // width)}, volumes={}
        )
        model["seasonal_version"] = pin(model["seasonal"])
        model["version"] = pin(control)
        return seal(model)

    def prefix(self, slot, width=2):
        if (width, slot) not in self.prefixes:
            n = (slot + 1) * width
            features = signal.features(
                **self.context(width),
                at=(self.start + n * MINUTE + timedelta(seconds=8)).isoformat(),
                minutes={k: v[:n] for k, v in self.data.items()},
            )
            self.assertFalse(features["gaps"])
            self.prefixes[width, slot] = features
        return self.prefixes[width, slot]

    def issue(self, model, slot, *, features=None):
        width = model["scope"][3]
        f = features or self.prefix(slot, width)
        return signal.predict(
            **dict(self.context(width), model=model), slot=slot, features=f, at=f["available_at"]
        )

    def tape(self, name):
        if name not in self.tapes:
            model = self.model([name])
            rows = []
            for slot in range(192):
                f = self.prefix(slot)
                pred = self.issue(model, slot)
                self.assertIsNotNone(pred["mean_bps"], (name, slot, pred["gaps"]))
                rows.append(
                    dict(
                        day=self.day,
                        slot=slot,
                        card=self.context()["card"],
                        features=f,
                        prediction=pred,
                        actual_bps=1.0,
                        matured_at=(
                            instant(f["slot_end"]) + 6 * MINUTE + timedelta(seconds=8)
                        ).isoformat(),
                        cost_bps=None,
                    )
                )
            self.tapes[name] = rows
        return self.tapes[name]

    def collect(self, rows):
        _, _, groups, errors = collect(rows, self.cal, self.context()["settings"], self.at)
        return list(groups[self.day].values()), errors

    def test_full_day_has_192_labels_but_only_190_or_183_applicable_slots(self):
        for name, start in ((MOM, 2), (MEAN, 9)):
            with self.subTest(factor=name):
                rows = self.tape(name)
                group, errors = self.collect(rows)
                self.assertEqual(errors, {})
                self.assertEqual(len(group), 192)
                self.assertEqual(sum(planned(p, [name]) for p in group), 192 - start)
                for p in group:
                    pred = p["row"]["prediction"]
                    self.assertEqual(pred["first_factor_slot"], start)
                    self.assertEqual(pred["factor_applicable"], p["slot"] >= start)
                    if p["slot"] < start:
                        self.assertEqual(pred["model_used"], "WARMUP_DRIFT")
                        self.assertEqual(pred["warmup_factors"], [name])
                        self.assertEqual(pred["status"], "RESEARCH_DRIFT")
                        self.assertEqual(pred["mean_bps"], p["drift"])
                        self.assertFalse(pred["contributions"])
                    else:
                        self.assertEqual(pred["model_used"], "VALIDATED")
                        self.assertEqual(set(pred["contributions"]), {name})
                    p["z"] = {name: 1.0}  # Even an available numeric placeholder cannot shrink warm-up.
                self.assertEqual(len(eligible({self.day: group}, [self.day], [name])), 192 - start)
                for lost in (0, 78):
                    damaged = rows[:lost] + rows[lost + 1 :]
                    incomplete, errors = self.collect(damaged)
                    self.assertFalse(incomplete)
                    self.assertIn("INCOMPLETE_OR_MIXED_DAY", errors)
                fake = dict(rows[80]["prediction"], model_used="WARMUP_DRIFT", factor_applicable=False)
                bad = [*rows[:80], dict(rows[80], prediction=seal(fake)), *rows[81:]]
                self.assertFalse(self.collect(bad)[0])

    def test_time_boundaries_widths_confirmation_and_interaction_operands(self):
        for width in (1, 2, 3, 6):
            for name, minute in [
                (MOM, 5),
                (MEAN, 10 * width),
                ("c2_doji_body_ratio_x_momentum_15m", 15),
                *[(key, 33 if size == 1 else 35) for key, (size, _, _) in CONFIRM.items()],
            ]:
                with self.subTest(width=width, name=name):
                    start = (minute - 1) // width
                    self.assertEqual(first_slot(name, width), start)
                    model = self.model([name], width=width, active=False)
                    if start:
                        pre = self.issue(model, start - 1)
                        self.assertEqual(pre.get("model_used"), "WARMUP_DRIFT", pre)
                    ready = self.issue(model, start)
                    self.assertEqual(ready.get("model_used"), "STUDY", ready)
                    self.assertEqual(ready["warmup_factors"], [])

    def test_nightly_refresh_preserves_complete_ledger_and_next_plan(self):
        for name, start in ((MOM, 2), (MEAN, 9)):
            rows = self.tape(name)
            previous = self.model([name])
            refreshed = signal.train(
                settings=self.context()["settings"],
                at=self.at,
                calendar=self.cal,
                samples=rows,
                observed=(r["features"] for r in rows),
                previous=previous,
                weekly=False,
                candidates=[],
                mode="fixture",
            )
            info = refreshed["training"]
            self.assertEqual(info["observations"], 192)
            self.assertEqual(info["warmup_observations"], start)
            self.assertEqual(info["complete_sessions"], 1)
            self.assertEqual(info["live_day_credit"], 0)
            self.assertEqual(refreshed["warmup_plan"], previous["warmup_plan"])

    def test_unplanned_gaps_and_restarts_stop_instead_of_becoming_drift(self):
        model = self.model([MOM, "c2_upper_long"])
        self.assertEqual(self.issue(model, 0)["model_used"], "WARMUP_DRIFT")
        del model["seasonal"]["390"]["slots"]["0"]["c2_upper_long"]
        self.assertEqual(self.issue(seal(model), 0)["gaps"], ["FACTOR_NOT_READY"])
        interaction = self.model([MEAN])
        for key in ("market_bps", "sector_bps", "c2_doji_body_ratio"):
            f = deepcopy(self.prefix(0))
            f["raw"][key] = None
            self.assertEqual(self.issue(interaction, 0, features=seal(f))["status"], "NO_PREDICTION")
        f = deepcopy(self.prefix(4))
        f["quality"]["restart_minute"] = 6
        self.assertEqual(self.issue(interaction, 4, features=seal(f))["gaps"], ["INTERRUPTION"])
        f = deepcopy(self.prefix(4))
        del f["quality"]["feeds"]["market"]
        self.assertEqual(self.issue(interaction, 4, features=seal(f))["gaps"], ["WARMUP_INPUTS"])
        f = deepcopy(self.prefix(40))
        f["raw"]["ma10_distance"] = None
        self.assertEqual(self.issue(interaction, 40, features=seal(f))["gaps"], ["FACTOR_NOT_READY"])
        f = deepcopy(self.prefix(1))
        f["available_at"] = (instant(f["slot_end"]) + timedelta(seconds=11)).isoformat()
        self.assertEqual(self.issue(interaction, 1, features=seal(f))["status"], "NO_PREDICTION")
        model = self.model([MOM])
        model["warmup_plan"]["first_factor_slot"] = 8
        self.assertEqual(self.issue(seal(model), 0)["gaps"], ["MODEL_WARMUP_PLAN"])

    def test_shadow_waits_for_slower_side_without_suppressing_the_control(self):
        for control, trial in ((MOM, MEAN), (MEAN, MOM)):
            model = self.model([control], shadow=[trial])
            for slot in (0, 2, 8, 9):
                p = self.issue(model, slot)
                self.assertEqual(p["first_pair_slot"], 9)
                self.assertEqual(p["pair_applicable"], slot >= 9)
                self.assertEqual(p["shadow"] is not None, slot >= 9)
                self.assertEqual(p["model_used"] == "WARMUP_DRIFT", slot < first_slot(control, 2))

    def restarted(self, slot, width=2, reset=5):
        length = (slot + 1) * width
        rows = {k: list(v[:length]) for k, v in self.data.items()}
        for i, status in ((reset - 2, "halted"), (reset - 1, "resumed")):
            if i < length:
                rows["TEST"][i] = dict(rows["TEST"][i], halt_status=status)
        return signal.features(
            **self.context(width),
            at=(self.start + length * MINUTE + timedelta(seconds=8)).isoformat(),
            minutes=rows,
        )

    def test_rt25_resume_the_same_fit_but_never_credit_the_interrupted_day(self):
        model = self.model([MOM], shadow=[MOM])
        for reset in (4, 5):
            for slot in (2, 3, 4, 5, 191):
                with self.subTest(slot=slot, reset=reset):
                    f = self.restarted(slot, reset=reset)
                    p = self.issue(model, slot, features=f)
                    if slot < 4:
                        self.assertEqual(p["status"], "NO_PREDICTION")
                        cause = "SYMBOL_HALTED_OR_WARMUP" if 2 * slot < reset else "INTERRUPTION"
                        self.assertEqual(p["gaps"], [cause])
                        continue
                    self.assertEqual(f["quality"]["restart_minute"], reset)
                    self.assertEqual(p["model_used"], "VALIDATED")
                    self.assertEqual(p["model_version"], model["version"])
                    self.assertEqual(set(p["contributions"]), {MOM})
                    self.assertEqual(p["first_factor_slot"], 2)
                    self.assertIsNone(p["shadow"])
                    self.assertIn("SHADOW_INTERRUPTION", p["limitations"])
        f = self.restarted(4)
        rows = list(self.tape(MOM))
        plain = self.model([MOM])
        rows[4] = dict(rows[4], features=f, prediction=self.issue(plain, 4, features=f))
        group, errors = self.collect(rows)
        self.assertFalse(group)
        self.assertIn("INTERRUPTION", errors)
        f["raw"][MOM] = None
        self.assertEqual(self.issue(plain, 4, features=seal(f))["gaps"], ["FACTOR_NOT_READY"])

    def test_rt25_fresh_candles_align_to_open_and_wait_through_confirmation(self):
        for width in (1, 2, 3, 6):
            first_whole = ((5 + width - 1) // width) * width
            for name, minute in [
                (MOM, 5 + 5),
                (MEAN, first_whole + 10 * width),
                ("c2_doji_body_ratio_x_momentum_15m", 5 + 15),
                *[(key, 6 + (33 if size == 1 else 35)) for key, (size, _, _) in CONFIRM.items()],
            ]:
                with self.subTest(width=width, name=name):
                    slot = (minute - 1) // width
                    self.assertEqual(first_slot(name, width, 5), slot)
                    model = self.model([name], width=width, active=False)
                    early = self.issue(model, slot - 1, features=self.restarted(slot - 1, width))
                    self.assertEqual(early["status"], "NO_PREDICTION")
                    ready = self.issue(model, slot, features=self.restarted(slot, width))
                    self.assertEqual(ready.get("model_used"), "STUDY", ready)
                    self.assertEqual(ready["warmup_factors"], [])
        # Complete-session levels cannot be reconstructed across a halt.
        for name in ("vwap_distance", "c2_upper_long_x_high_distance"):
            self.assertEqual(
                self.issue(self.model([name]), 191, features=self.restarted(191))["gaps"],
                ["FACTOR_NOT_READY"],
            )

    def prepared_trial(self, name):
        from datetime import date
        from trading_system.trading_clock import calendar_rows

        calendar_days = calendar_rows(
            date(2025, 1, 1), date(2026, 12, 21), available_at="2024-12-31T00:00:00Z"
        )
        days = {d["session_date"]: d for d in calendar_days if d["open_at"]}
        train = list(days)[-62:-2]
        panel = {}
        for j, day in enumerate(train):
            p = example(day, days[day], j)
            p["slot"] = 9
            p["z"].update({MOM: p["z"]["x"], MEAN: float(j % 3 - 1)})
            panel[day] = [p]
        group, errors = self.collect(self.tape(name))
        self.assertFalse(errors)
        panel[self.day] = group
        for p in group:
            p["z"] = {MOM: 0.1, MEAN: 0.2, "ofi": 0.1}
        part = dict(
            train_dates=train,
            test_dates=[self.day],
            train_keys={(d, 9) for d in train},
            fit_at=self.start - 300 * MINUTE,
            purged=0,
            embargoed=0,
            deferred=0,
        )
        return panel, days, part

    def test_t15_and_s34_folds_never_count_warmup_as_an_improvement(self):
        for name, n in ((MOM, 190), (MEAN, 183)):
            panel, days, part = self.prepared_trial(name)
            control = panel[self.day][-1]["row"]["prediction"]["model_version"]
            spec = dict(before=[name], after=[], base_gate=False, gate=False, allowed_models=[control])
            trial = run_trial(spec, days, panel, [part], DEFAULTS, instant(self.at), ablation_only=True)
            self.assertEqual(len(trial["daily"][self.day]), n)
            joint = dict(before=[name], after=[MOM, MEAN], base_gate=False, gate=False)
            trial = run_trial(joint, days, panel, [part], DEFAULTS, instant(self.at))
            self.assertEqual(trial["folds"][0]["test_observations"], 183)
            self.assertIsNone(trial["daily"][self.day]["net"])
            del panel[self.day][75]["z"][MEAN]
            self.assertFalse(run_trial(joint, days, panel, [part], DEFAULTS, instant(self.at))["daily"])
            del panel[self.day][75]
            self.assertFalse(
                run_trial(spec, days, panel, [part], DEFAULTS, instant(self.at), ablation_only=True)[
                    "daily"
                ]
            )

    @skipUnless(HAS_TEST_DEPS, "Requires cost schema validators")
    def test_shadow_receipt_binds_183_common_slots_and_requires_the_full_ledger(self):
        model = self.model([MOM], shadow=[MEAN])
        panel, days, _ = self.prepared_trial(MOM)
        group = panel[self.day]
        # Provide executable synthetic pairs only in the planned overlap.
        for p in group:
            i = p["slot"]
            pred = self.issue(model, i)
            row = p["row"] = dict(p["row"], prediction=pred)
            if i < 9:
                self.assertIsNone(pred["shadow"])
                continue
            tape = example(self.day, days[self.day], i)["row"]["execution"]
            tape["slot"] = i
            for x in [*tape["costs"], *tape["samples"]]:
                x["time_bucket"] = str(i)
            issued = instant(pred["issued_at"])
            for pt, delta in zip(tape["points"], (0, 6)):
                pt["at"] = (issued + delta * MINUTE + timedelta(seconds=1)).isoformat()
            tape["available_at"] = tape["complete_through"] = tape["points"][-1]["at"]
            row["execution"] = tape
            f = row["features"] = deepcopy(row["features"])
            f["quality"]["cost_receipt"] = dict(digest=pin([tape["costs"], tape["samples"]]))
            p["cost"] = f["cost_bps"] = pred["cost_bps"] = 0.3
            pred["ofi_mode"] = f["ofi_mode"] = "TRUE_OFI"
            pred["controls"]["ofi"] = 0.1
            pred["features_digest"] = seal(f)["digest"]
            seal(pred)
        result = _shadow_day(group, model["shadow"], self.close, instant(self.at))
        self.assertEqual(result["observations"], 183)
        self.assertEqual(set(result["deltas"]), set(GAINS))
        self.assertIsNone(_shadow_day(group[1:], model["shadow"], self.close, instant(self.at)))
        # Even an interruption in a slot outside the common comparison plan
        # invalidates the day. Do not silently keep the 183 later pairs.
        mixed = list(group)
        mixed[4] = dict(group[4], row=dict(group[4]["row"], features=self.restarted(4)))
        self.assertIsNone(_shadow_day(mixed, model["shadow"], self.close, instant(self.at)))
        bad = group[90]["row"]["prediction"]
        bad["shadow"] = None
        seal(bad)
        self.assertIsNone(_shadow_day(group, model["shadow"], self.close, instant(self.at)))
