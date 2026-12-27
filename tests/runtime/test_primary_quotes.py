"""The true best-book model needs a distinct pre-open and per-slot grant."""
from copy import deepcopy
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system import slot_flow
from trading_system.core import instant, decode, canonical, digest
from trading_system.runtime import approved_view, approved_feedback, approved_flow
from trading_system.runtime.book import Book

if __package__:
    from . import test_primary_flow as tape
else:
    import test_primary_flow as tape


DAY = tape.DAY
OFI = tape.OFI
KEYS = {"best_quotes": tape.ROUTES["best_quotes"]}


class PrimaryQuotes(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "fixture"
        self.b = Book(self.root, "fixture")
        self.addCleanup(lambda: self.b.close())

    def _active(self, **changes):
        m, p = tape.fixture(quotes=True)
        s = tape.opened(self.b, m, **changes)
        row = s.activate()
        self.assertTrue(row["slot_ready"], row.get("gaps"))
        return s, m, p, row

    def test_best_quotes_drive_the_forecast_without_becoming_the_control(self):
        s, r = tape.run_sample(self.b, quotes=True)
        self.assertEqual(r[0]["application"]["waiting"], [OFI])
        self.assertEqual(r[0]["forecast"]["ofi_mode"], "MISSING")
        self.assertNotIn("primary_flow", r[0])
        self.b.close()
        self.b = Book(self.root, "fixture")
        s.reopen(self.b)
        day = self.b.read("approved_day", DAY)
        view = approved_view.project(
            self.b, tape.sf.et(DAY, "23:59:01").isoformat(), symbol="AA", day=DAY, slot=1
        )
        self.assertEqual(view["status"], "mature", view.get("reason"))
        x = view["issue"]
        self.assertEqual(x["primary_flow"], r[1]["primary_flow"])
        q = x["primary_flow"]
        self.assertEqual(q["mode"], "TRUE_OFI")
        self.assertEqual(q["method"], tape.BOOK)
        self.assertEqual(q["updates"], 2)
        self.assertNotIn("trades", q)
        self.assertNotIn("volume", q)
        self.assertEqual(q["raw"], (48 - 40) - (46 - 50))
        # quantity 12, independently processed comparison, no accepted fit yet.
        self.assertEqual(x["ofi_control"]["raw"]["raw"], 12)
        self.assertNotEqual(x["ofi_control"]["raw"]["series"], q["series"])
        self.assertIsNone(x["ofi_control"]["mean_bps"])
        f = x["forecast"]
        self.assertEqual(f["ofi_mode"], "TRUE_OFI")
        self.assertEqual(f["contributions"][0]["factor_id"], OFI)
        self.assertEqual(
            f["contributions"][0]["contribution_bps"], x["features"]["factors"][0]["value"]["z"]
        )
        self.assertEqual(f["r_hat_bps"], f["drift_bps"] + f["contributions"][0]["contribution_bps"])
        self.assertIn(tape.bind(q), x["envelope"]["input_snapshot_refs"])
        self.assertAlmostEqual(view["label"]["actual_bps"], 10000 * log(102.8 / 102.2))
        self.assertNotIn("ofi", view["label"]["controls"])
        self.assertEqual(view["training"][0]["decision"], "RETAIN")
        self.assertEqual(self.b.verify()["pending"], 0)
        session = s.e.dates[DAY]
        point = approved_feedback._point(
            day, r[1], view["label"], session, approved_feedback._frozen(day, session)
        )
        self.assertEqual(point["z"], {OFI: x["features"]["factors"][0]["value"]["z"]})
        self.assertEqual(point["primary_flow_ref"], q["reference"])

    def test_best_quotes_without_independent_permission_never_score_a_baseline(self):
        s, m, p, day = self._active(controls={})
        x = tape.issue(s, m, p, 1, dual=False, quantity=-10, delay=7)
        self.assertEqual(x["forecast"]["kind"], "PREDICTION", x["forecast"])
        self.assertEqual(x["primary_flow"]["raw"], -10)
        self.assertEqual(x["primary_flow"]["updates"], 2)
        self.assertNotIn("ofi_control", x)
        self.assertEqual(
            slot_flow.panel_identity(day), {"primary_ofi_series": x["primary_flow"]["series"]}
        )
        self.assertFalse(slot_flow.matches_panel(day, {"trade_series": x["primary_flow"]["series"]}))
        live = approved_view.current(self.b, x["at"], enabled=True)
        self.assertEqual(live["live"]["forecast"], x["forecast"])
        (s.verifier / "primary-flow-1.json").rename(s.verifier / "withdrawn")
        expired = approved_view.current(self.b, tape.sf.et(DAY, "09:34:10").isoformat(), enabled=True)
        self.assertFalse(expired.get("live"))

    def test_a_flat_book_is_observed_and_not_filled_with_negative_trades(self):
        s, m, p, _ = self._active()
        x = tape.issue(s, m, p, 1, quantity=0, review_delay=4)
        self.assertEqual(x["forecast"]["kind"], "PREDICTION", x["forecast"])
        self.assertEqual(x["primary_flow"]["raw"], 0)
        self.assertEqual(x["features"]["factors"][0]["value"]["raw"], 0)
        self.assertEqual(x["ofi_control"]["mode"], "TRUE_OFI")
        self.assertEqual(x["forecast"]["ofi_mode"], "TRUE_OFI")

    def test_an_independent_quote_receipt_does_not_approve_the_model(self):
        s, m, p, _ = self._active()
        rec = tape.issue(s, m, p, 1, approval=False)
        self.assertEqual(rec["forecast"]["reason_codes"], ["R02_FLOW_REVIEW"])
        self.assertNotIn("primary_flow", rec)

    def test_a_late_or_broken_book_cannot_switch_to_signed_volume(self):
        s, m, p, _ = self._active()
        for i, options, reason in (
            (1, dict(skip=True), "R02_FLOW_TAPE"),
            (4, dict(delay=7.001), "R02_FLOW_CLOCK"),
        ):
            rec = tape.issue(s, m, p, i, **options)
            self.assertEqual(rec["forecast"]["reason_codes"], [reason])
            self.assertNotIn("primary_flow", rec)

    def test_control_grant_alone_cannot_activate_quote_weights(self):
        m, _ = tape.fixture(quotes=True)
        s = tape.opened(self.b, m, authority=False, controls=KEYS)
        day = s.activate()
        self.assertTrue(day["issued"])
        self.assertFalse(day["slot_ready"])
        self.assertIn("R02_FLOW_AUTHORITY", day["gaps"])

    def test_history_requires_complete_quotes_before_the_endpoint_and_a_strict_prior(self):
        m, panels = tape.fixture(quotes=True)
        profile = m["factor_review"]["flow_profile"]
        point = panels[2][OFI][0]
        prior = point["flow"]
        start = instant(prior["valid_from"])
        slot_flow.historical(point, profile, start)
        for case in ("anchor", "late", "gap", "cross", "changed", "scope"):
            item = deepcopy(point)
            flow = item["flow"]
            q = flow["evidence"]
            j = dict(anchor=0, late=2, gap=1, cross=0, changed=2, scope=1)[case]
            tick = decode(q["quotes"][j].encode())
            end = instant(item["slot_end"])
            if case == "anchor":
                tick["exchange_at"] = (end - tape.STEP).isoformat()
                tick["available_at"] = tick["exchange_at"]
            if case == "late":
                tick["exchange_at"] = tick["available_at"] = end.isoformat()
            if case == "gap":
                tick["sequence"] += 1
            if case == "cross":
                tick["bid_price"] = 104
            if case == "changed":
                tick["ask_size"] += 3
            if case == "scope":
                tick["venue_scope"] = "other"
            raw = canonical(tick)
            q["quotes"][j] = raw.decode()
            q["manifests"]["best_quotes"][2][j] = digest(raw)
            flow["review"] = tape.bind([tape.BOOK, profile["series_ref"], flow["valid_from"], q])
            with self.subTest(case=case), self.assertRaisesRegex(
                ValueError, "R02_FLOW_TAPE|R02_FLOW_HISTORY"
            ):
                slot_flow.historical(item, profile, start)

    def test_independent_comparator_can_only_be_added_through_its_own_normalized_receipt(self):
        point = dict(z={OFI: 1.4}, row=dict(prediction=dict(forecast_id="f")))
        q = dict(
            forecast="f", mode="TRUE_OFI", raw=dict(series="q"), norm=dict(value=-0.2), issue_ref="r"
        )
        approved_flow.link(point, q, "unrelated")
        self.assertEqual(point["z"], {OFI: 1.4})
        approved_flow.link(point, q, "q")
        self.assertEqual(point["z"], {OFI: 1.4, "ofi": -0.2})
        self.assertEqual(point["comparison_ref"], "r")

    def test_a_market_residual_and_order_flow_require_the_same_stock_restart_without_candles(self):
        from trading_system.factor_delivery import _history

        if __package__:
            from . import test_slot_residual as rs
        else:
            import test_slot_residual as rs
        from trading_system.slots import MINUTE

        base, _, residual = rs.fixture((1,))
        r = rs.NAME
        calendar = tape.sf.daily("current")[1]["clock"]["sessions"]
        for use_quotes in (False, True):
            model, p = tape.fixture((1,), quotes=use_quotes)
            review = deepcopy(model["factor_review"])
            self.assertNotIn("reversal_profile", review)
            review["residual_profile"] = base["factor_review"]["residual_profile"]
            key = OFI if use_quotes else tape.NAME
            # Same stock, day and last minute, with an anchor one second
            # before the alleged restart. Each panel passes by itself.
            index = next(
                j
                for j, item in enumerate(p[2][key])
                if instant(item["slot_end"]) - instant(item["flow"]["valid_from"]) == 34 * MINUTE
            )
            a = deepcopy(residual[2][r][index])
            b = p[2][key][index]
            self.assertEqual(a["sources"], b["sources"])
            end = instant(a["slot_end"])
            for changed in (False, True):
                if changed:
                    a["residual"]["reset"] = 32
                    for role, leg in a["residual"]["legs"].items():
                        leg.update(
                            start_kind="open",
                            start_hash=tape.bind([review["feeds"][role], (end - MINUTE).isoformat()]),
                        )
                for pair in ((a, b), (b, a)):
                    traces = {}
                    for j, point in enumerate(pair):
                        name = key if point is b else r
                        group = [point]
                        review["history"][name] = {"2": tape.bind(group)}
                        args = (group, review, name, point["series_ref"], 2, traces, calendar)
                        if changed and j:
                            with self.assertRaisesRegex(ValueError, "R02_RESTART_HISTORY"):
                                _history(*args)
                        else:
                            _history(*args)
