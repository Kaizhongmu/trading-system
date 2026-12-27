"""Separate permissions, events, values and clocks for D289 and D244. Generated inputs only."""
from copy import deepcopy
from datetime import timedelta
from functools import lru_cache
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, digest, instant
from trading_system.runtime import approved_view
from trading_system.runtime.book import Book
from trading_system.runtime.outcomes import bind
from trading_system.runtime.inputs import utc
from trading_system.seasonality import normalize_seasonal

if __package__:
    from .test_closed_candles import exercise_model, sf, PRODUCER
    from .test_slot_residual import signed
    from .test_approved_flow import ROUTES
else:
    from test_closed_candles import exercise_model, sf, PRODUCER
    from test_slot_residual import signed
    from test_approved_flow import ROUTES

NAME = "signed_volume"
DAY = sf.DAY
METHOD = "reviewed-tick-rule/1"
PLAN = dict(method="reviewed-opening-drift/1", starts={NAME: 1}, first_factor_slot=1)
STEP = timedelta(minutes=2)


OFI = "primary_ofi"
BOOK = "reviewed-best-quotes/1"


def evidence(end, *, quantity=12, dual=True, skip=False, quotes=False):
    def row(kind, seq, **fields):
        stamp = (end - STEP + timedelta(seconds=(-1, 11, 41)[seq])).isoformat()
        venue, src = ROUTES[kind]
        return canonical(
            dict(
                kind=kind,
                sequence=seq + 1 + int(skip and seq == 1),
                exchange_at=stamp,
                available_at=stamp,
                instrument_id="AA",
                venue_scope=venue,
                source_ref=src,
                **fields
            )
        )

    records = dict(
        instrument_id="AA",
        slot_end=end.isoformat(),
        verified_ref="tape-" + str(end),
        manifests={},
        available_at=end.isoformat(),
    )

    def add(kind, field, rows):
        records[field] = [q.decode() for q in rows]
        records["manifests"][kind] = [*ROUTES[kind], list(map(digest, rows))]

    if quotes:
        # Independent expected value. With unchanged prices bid depth
        # grows by 8, then ask depth moves by 8-quantity.
        add(
            "best_quotes",
            "quotes",
            [
                row("best_quotes", 0, bid_price=101, bid_size=40, ask_price=103, ask_size=50),
                row("best_quotes", 1, bid_price=101, bid_size=48, ask_price=103, ask_size=50),
                row("best_quotes", 2, bid_price=101, bid_size=48, ask_price=103, ask_size=58 - quantity),
            ],
        )
        if not dual:
            return records
        quantity = -12
    elif dual:
        add(
            "best_quotes",
            "quotes",
            [
                row("best_quotes", i, bid_price=101, bid_size=v, ask_price=103, ask_size=30)
                for i, v in enumerate((4, 7, 9))
            ],
        )
    ticks = [row("trade", 0, price=102, size=1, proxy_method="tick_rule")]
    up = quantity > 0
    ticks.append(
        row(
            "trade",
            1,
            price=102.2 if up else 101.8,
            size=(abs(quantity) - 4 if quantity else 4) if dual else abs(quantity),
            proxy_method="tick_rule",
        )
    )
    if dual:
        ticks.append(
            row(
                "trade", 2, price=102.2 if up or not quantity else 101.8, size=4, proxy_method="tick_rule"
            )
        )
    add("trade", "trades", ticks)
    return records


@lru_cache(maxsize=2)
def fixture(indices=(0, 1, 4), *, quotes=False):
    key, kind, method = (OFI, "best_quotes", BOOK) if quotes else (NAME, "trade", METHOD)
    model, panels = exercise_model((key,), None, indices)
    d = sf.daily("current")[1]
    r = model["factor_review"]
    feeds = r["feeds"]
    venue, src = ROUTES[kind]
    series = bind([method, key, kind, "AA", venue, src, feeds, 2])
    r["flow_profile"] = dict(
        method=method,
        purpose="M3_FACTOR",
        factor_id=key,
        instrument_id="AA",
        venue_scope=venue,
        source_ref=src,
        permission=bind(["research", src]),
        series_ref=series,
        training_ref=bind([method, series, r["training_digest"]]),
    )
    r["opening_plan"] = dict(PLAN, starts={key: 1})
    clocks = {s["session_date"]: s["open_at"] for s in d["clock"]["sessions"]}
    for offset, group in panels.items():
        for j, p in enumerate(group[key]):
            end = instant(p["slot_end"])
            start = clocks[p["session_date"]]
            p.update(flow=None, value=None, series_ref=series)
            if end == instant(start) + STEP:
                continue
            v = (1 if j % 2 else -1) * (j % 16 + 1)
            raw = dict(
                evidence(end, quantity=v, dual=False, quotes=quotes),
                minute_ref=p["sources"]["equity"]["sha256"],
                transport_at=p["available_at"],
            )
            prior = dict(evidence=raw, valid_from=start, review=bind([method, series, start, raw]))
            p.update(flow=prior, value=v)
        r["history"][key][str(offset)] = bind(group[key])
    signed(model, r, d)
    return model, panels


def opened(book, model, *, authority=True, primary=None, controls=ROUTES):
    alter = dict(producer=PRODUCER, controls=controls)
    if authority:
        alter["primary_flow"] = primary or model["factor_review"]["flow_profile"]
    with patch.object(sf, "original", return_value=(model, None, None)):
        return sf.Sample(book, event="current", alter=alter)


def source(
    s, i, end, ev, *, delay=3, approval=True, skip=False, dual=True, quantity=12, review_delay=None
):
    record = evidence(
        end, skip=skip, dual=dual, quantity=quantity, quotes=s.plan["primary_flow"]["factor_id"] == OFI
    )
    minute = ev["delivery"]["minutes"]["equity"][-1]["sha256"]
    payload = dict(record=record, minute_ref=minute)
    at = (end + timedelta(seconds=delay)).isoformat()
    s.e.feed.put(dict(fixture=True, kind="flow_evidence", available_at=at, **payload))
    receipt = dict(
        fixture=True,
        slot=i,
        symbol="AA",
        day=DAY,
        opening_pin=s.op,
        reviewer=s.plan["reviewer"],
        complete=True,
        review_ref=record["verified_ref"],
        verified_at=at,
        payload=bind(payload),
    )
    control = dict(receipt, schema="reviewed-control/1", kind="flow")
    sf.store_new(s.verifier / ("flow-" + str(i) + ".json"), canonical(control))
    if not approval:
        return
    proof = dict(
        receipt,
        schema="reviewed-flow-factor/1",
        purpose="M3_FACTOR",
        series_ref=s.plan["primary_flow"]["series_ref"],
    )
    if review_delay is not None:
        proof["verified_at"] = (end + timedelta(seconds=review_delay)).isoformat()
    sf.store_new(s.verifier / ("primary-flow-" + str(i) + ".json"), canonical(proof))
    packet = dict(evidence=dict(record, minute_ref=minute, transport_at=utc(at)), proof=proof)
    ev["delivery"]["flow"] = packet


def issue(
    s,
    m,
    panels,
    i,
    *,
    approval=True,
    skip=False,
    dual=True,
    quantity=12,
    delay=3,
    withdraw=False,
    review_delay=None
):
    d = sf.daily("current")[1]
    _, sig, ev = deepcopy(sf.original(i, "current"))
    end = instant(sig.slot_end)
    f = ev["features"]
    offset = i * 2 % 30
    history = panels[offset]
    ev["delivery"]["history"] = history
    sf.deliver_panel(s, ev, i)
    sf.stocks.deliver(s.root, s.pin, s.e.feed, sf.SETTINGS, ev)
    # A poll before the trade tape must not permanently disable this slot.
    s.e.shadow.prime(s.e, end + timedelta(seconds=2))
    series = m["factor_review"]["flow_profile"]["series_ref"]
    key = m["factor_review"]["flow_profile"]["factor_id"]
    plan = dict(PLAN, starts={key: 1})
    refs = ev["approved_refs"]
    refs.discard(f["transform_audit_ref"])
    state = dict(
        model_used="VALIDATED" if i else "WARMUP_DRIFT",
        waiting=[] if i else [key],
        first_factor_slot=1,
        plan_digest=bind(plan),
    )
    refs.update([bind([PLAN["method"], f["prior_card_id"], end.isoformat(), state]), series])
    value = dict(transform="MISSING", reason="RT18_CLOCK_WARMUP")
    if i:
        assert not (s.delivery / (str(i) + ".json")).exists()
        source(
            s,
            i,
            end,
            ev,
            approval=approval,
            skip=skip,
            dual=dual,
            quantity=quantity,
            delay=delay,
            review_delay=review_delay,
        )
        s.e.shadow.prime(s.e, end + timedelta(seconds=delay))
        if review_delay is not None:
            assert not (s.delivery / (str(i) + ".json")).exists()
            delay = review_delay
            s.e.shadow.prime(s.e, end + timedelta(seconds=delay))
        if not approval or skip or delay > 7:
            return s.slot(i)
        target = dict(
            session_date=DAY,
            series_ref=series,
            slot_minutes=2,
            slot_end=sig.slot_end,
            available_at=sig.slot_end,
            value=quantity,
        )
        z = normalize_seasonal(
            target,
            history[key],
            sessions=d["clock"]["sessions"],
            fit_at=m["factor_review"]["fit_at"],
            series_ref=series,
            binary=False,
        )
        assert not z["reason"], z
        value = dict(
            raw=float(quantity),
            transform="WINSOR_Z",
            reference_ref=series,
            r02_decision_ref="LIVE-01/R02",
            z=z["value"],
        )
    f["transform_audit_ref"] = bind(ev["delivery"])
    refs.add(f["transform_audit_ref"])
    f["factors"] = [
        dict(factor_id=key, value=value, source_bar_end=sig.slot_end, effective_from=sig.slot_end)
    ]
    assert s.e.shadow.delivery[1]["status"] == "AWAITING_REVIEW", s.e.shadow.delivery
    sf.witness_proposal(s, i, m, ev, time=max(delay, 5))
    s.e.shadow.prime(s.e, end + timedelta(seconds=max(6, delay)))
    assert s.e.shadow.prepared, s.e.shadow.delivery
    if withdraw:
        (s.verifier / ("primary-flow-" + str(i) + ".json")).rename(s.verifier / ("withdrawn-" + str(i)))
    return s.slot(i)


def run_sample(b, *, quotes=False):
    m, panels = fixture(quotes=quotes)
    s = opened(b, m)
    row = s.activate()
    assert row["slot_ready"], row.get("gaps")
    records = {}
    for i in (0, 1, 4):
        rec = issue(s, m, panels, i)
        assert rec["forecast"]["kind"] == "PREDICTION", rec["forecast"]
        records[i] = rec
    s.e.execute(s.jobs["review", ""])
    s.e.execute(s.jobs["prepare", "v1"])
    return s, records


class PrimaryTrades(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "fixture"
        self.b = Book(self.root, "fixture")
        self.addCleanup(lambda: self.b.close())

    def test_price_ticks_and_quote_updates_stay_separate_through_restart(self):
        s, r = run_sample(self.b)
        self.assertEqual(r[0]["forecast"]["ofi_mode"], "MISSING")
        self.assertEqual(r[0]["application"]["waiting"], [NAME])
        self.assertEqual(r[0]["forecast"]["contributions"], [])
        self.b.close()
        self.b = Book(self.root, "fixture")
        s.reopen(self.b)
        view = approved_view.project(
            self.b, sf.et(DAY, "23:59:01").isoformat(), symbol="AA", day=DAY, slot=1
        )
        self.assertEqual(view["status"], "mature")
        x = view["issue"]
        self.assertEqual(x["primary_flow"], r[1]["primary_flow"])
        self.assertEqual(x["primary_flow"]["raw"], 12)
        self.assertEqual(x["primary_flow"]["trades"], 2)
        self.assertEqual(x["primary_flow"]["volume"], 12)
        self.assertEqual(x["ofi_control"]["mode"], "TRUE_OFI")
        self.assertEqual(x["ofi_control"]["raw"]["raw"], 5)
        self.assertNotEqual(x["ofi_control"]["raw"]["series"], x["primary_flow"]["series"])
        self.assertIsNone(x["ofi_control"]["mean_bps"])
        f = x["forecast"]
        self.assertEqual(f["ofi_mode"], "SIGNED_VOLUME_PROXY")
        self.assertEqual(f["contributions"][0]["factor_id"], NAME)
        self.assertEqual(
            f["contributions"][0]["contribution_bps"], x["features"]["factors"][0]["value"]["z"]
        )
        self.assertEqual(f["r_hat_bps"], f["drift_bps"] + f["contributions"][0]["contribution_bps"])
        self.assertIn(bind(x["primary_flow"]), x["envelope"]["input_snapshot_refs"])
        self.assertAlmostEqual(view["label"]["actual_bps"], 10000 * log(102.8 / 102.2))
        self.assertNotIn("ofi", view["label"]["controls"])
        self.assertEqual(view["training"][0]["decision"], "RETAIN")
        self.assertEqual(self.b.verify()["pending"], 0)

    def _active(self):
        m, panels = fixture()
        s = opened(self.b, m)
        row = s.activate()
        self.assertTrue(row["slot_ready"])
        return s, m, panels

    def test_delayed_review_can_prime_after_a_poll_with_only_quotes_as_control(self):
        m, panels = fixture()
        s = opened(self.b, m, controls={"best_quotes": ROUTES["best_quotes"]})
        self.assertTrue(s.activate()["slot_ready"])
        r = issue(s, m, panels, 1, review_delay=4)
        self.assertEqual(r["forecast"]["kind"], "PREDICTION")
        self.assertEqual(r["primary_flow"]["raw"], 12)
        self.assertEqual(r["ofi_control"]["mode"], "TRUE_OFI")
        self.assertEqual(r["ofi_control"]["raw"]["raw"], 5)
        view = approved_view.current(self.b, r["at"], enabled=True)
        self.assertEqual(view["live"]["forecast"], r["forecast"])

    def test_final_conflict_includes_equal_timestamp_and_allows_retransmission(self):
        from trading_system.runtime import approved_source as src

        m, panels = fixture()
        for ms, amount, valid in (
            (400, -12, True),
            (500, -12, False),
            (501, -12, False),
            (501, 12, True),
        ):
            with self.subTest(ms=ms, amount=amount), TemporaryDirectory() as folder:
                b = Book(Path(folder).resolve() / "fixture", "fixture")
                try:
                    s = opened(b, m)
                    self.assertTrue(s.activate()["slot_ready"])
                    release = s.slot

                    def before(i):
                        when = s.jobs["slot", str(i)].when
                        end = instant(when.isoformat()) - timedelta(seconds=8)
                        minute = sf.original(i, "current")[2]["delivery"]["minutes"]["equity"][-1][
                            "sha256"
                        ]
                        s.e.feed.put(
                            dict(
                                fixture=True,
                                kind="flow_evidence",
                                available_at=(when + timedelta(milliseconds=500)).isoformat(),
                                minute_ref=minute,
                                record=evidence(end, quantity=amount),
                            )
                        )
                        now = [when]
                        s.e.clock = lambda: now[0]
                        check = src.checked_trade

                        def slow(*a, **kw):
                            result = check(*a, **kw)
                            now[0] = when + timedelta(milliseconds=ms)
                            return result

                        with patch.object(src, "checked_trade", side_effect=slow):
                            return release(i)

                    s.slot = before
                    r = issue(s, m, panels, 1)
                    self.assertEqual(r["forecast"]["kind"], "PREDICTION" if valid else "NO_PREDICTION")
                    v = approved_view.current(b, r["at"], enabled=True)
                    self.assertEqual(bool(v.get("live")), valid)
                    if valid:
                        self.assertEqual(r["primary_flow"]["raw"], 12)
                        self.assertEqual(r["ofi_control"]["raw"]["raw"], 5)
                        from trading_system.runtime.approved_training import _current_inputs

                        doc = dict(
                            points=[
                                dict(
                                    primary_flow_ref=r["primary_flow"]["reference"],
                                    end=r["end"],
                                    issued=r["at"],
                                )
                            ]
                        )
                        _current_inputs(s.e.feed, s.plan, doc, [{}], r["at"], None)
                        stamp = sf.et(DAY, "23:59").isoformat()
                        if amount < 0:
                            with self.assertRaisesRegex(ValueError, "R02_FLOW_CHANGED"):
                                _current_inputs(s.e.feed, s.plan, doc, [{}], stamp, None)
                        else:
                            _current_inputs(s.e.feed, s.plan, doc, [{}], stamp, None)
                    else:
                        self.assertEqual(r["forecast"]["reason_codes"], ["R02_FLOW_CHANGED"])
                        self.assertFalse(r.get("features") or r.get("primary_flow"))
                    self.assertEqual(b.verify()["pending"], 0)
                finally:
                    b.close()

    def test_poll_waits_for_required_tape_before_building_the_price_features(self):
        from trading_system.runtime import feature_producer

        s, m, h = self._active()
        with patch.object(feature_producer, "_prefix", wraps=feature_producer._prefix) as rebuild:
            result = issue(s, m, h, 1, delay=4)
        self.assertEqual(rebuild.call_count, 1)
        self.assertEqual(result["forecast"]["kind"], "PREDICTION")
        self.assertEqual(result["primary_flow"]["raw"], 12)
        self.assertEqual(result["ofi_control"]["raw"]["raw"], 5)

    def test_primary_flow_requires_the_reviewed_opening_plan_before_activation(self):
        model = deepcopy(fixture()[0])
        review = model["factor_review"]
        del review["opening_plan"]
        signed(model, review, sf.daily("current")[1])
        s = opened(self.b, model)
        day = s.activate()
        self.assertTrue(day["issued"])
        self.assertFalse(day["slot_ready"])
        self.assertIn("R02_OPENING_PLAN", day["gaps"])
        self.assertFalse((s.delivery / "0.json").exists())

    def test_control_permission_alone_does_not_admit_a_primary_factor(self):
        m, _ = fixture()
        s = opened(self.b, m, authority=False)
        day = s.activate()
        self.assertTrue(day["issued"])
        self.assertFalse(day["slot_ready"])
        self.assertIn("R02_FLOW_AUTHORITY", day["gaps"])

    def test_quote_comparison_receipt_cannot_supply_trade_proof(self):
        rec = issue(*self._active(), 1, approval=False)
        self.assertEqual(rec["forecast"]["reason_codes"], ["R02_FLOW_REVIEW"])
        self.assertNotIn("primary_flow", rec)

    def test_valid_quote_receipt_does_not_cover_an_incomplete_tape(self):
        rec = issue(*self._active(), 1, skip=True)
        self.assertEqual(rec["forecast"]["reason_codes"], ["R02_FLOW_TAPE"])

    def test_equal_opposite_prints_are_observed_and_later_phase_zero_is_usable(self):
        s, m, panels = self._active()
        first = issue(s, m, panels, 0)
        self.assertEqual(first["forecast"]["ofi_mode"], "MISSING")
        self.assertIsNone(panels[0][NAME][0]["value"])
        later = issue(s, m, panels, 15, quantity=0)
        self.assertEqual(later["forecast"]["kind"], "PREDICTION", later["forecast"])
        self.assertEqual(later["primary_flow"]["raw"], 0)
        self.assertEqual(later["primary_flow"]["volume"], 8)
        self.assertEqual(later["features"]["factors"][0]["value"]["raw"], 0)
        self.assertEqual(later["forecast"]["ofi_mode"], "SIGNED_VOLUME_PROXY")
        self.assertEqual(later["ofi_control"]["raw"]["raw"], 5)

    def test_primary_source_rejects_a_different_venue_after_resealing(self):
        model, _ = fixture()
        m = deepcopy(model)
        r = m["factor_review"]
        r["flow_profile"]["venue_scope"] = "other"
        signed(m, r, sf.daily("current")[1])
        row = opened(self.b, m).activate()
        self.assertFalse(row["slot_ready"])
        self.assertTrue(row["issued"])
        self.assertIn("R02_FLOW_AUTHORITY", row["gaps"])

    def test_late_tape_does_not_rescue_the_slot(self):
        rec = issue(*self._active(), 1, delay=7.001)
        self.assertEqual(rec["forecast"]["reason_codes"], ["R02_FLOW_CLOCK"])

    def test_last_usable_trade_packet_is_not_a_quote_control(self):
        s, m, panels = self._active()
        rec = issue(s, m, panels, 1, delay=7, dual=False, quantity=-10)
        self.assertEqual(rec["forecast"]["kind"], "PREDICTION", rec["forecast"])
        self.assertEqual(rec["primary_flow"]["raw"], -10)
        self.assertEqual(rec["ofi_control"]["mode"], "SIGNED_VOLUME_PROXY")
        self.assertEqual(rec["ofi_control"]["reason"], "PROXY_ONLY")
        self.assertIsNone(rec["ofi_control"]["mean_bps"])
        now = sf.et(DAY, "09:34:09").isoformat()
        self.assertEqual(
            approved_view.current(self.b, now, enabled=True)["live"]["primary_flow"], rec["primary_flow"]
        )
        (s.verifier / "primary-flow-1.json").rename(s.verifier / "removed")
        withdrawn = approved_view.current(self.b, now, enabled=True)
        self.assertFalse(withdrawn.get("live"))
        self.assertIn("R02_FLOW_REVIEW", withdrawn["gaps"])
        historical = approved_view.project(self.b, now, day=DAY, symbol="AA", slot=1)
        self.assertEqual(historical["issue"]["primary_flow"], rec["primary_flow"])

    def test_withdrawal_during_final_checks_vetoes_release(self):
        from trading_system.runtime import approved_source as src

        s, m, panels = self._active()
        confirm = src.confirm_slot

        def revoke(*args, **kwargs):
            confirm(*args, **kwargs)
            (s.verifier / "primary-flow-1.json").rename(s.verifier / "withdrawn")

        with patch.object(src, "confirm_slot", side_effect=revoke):
            rec = issue(s, m, panels, 1)
        self.assertEqual(rec["forecast"]["reason_codes"], ["R02_FLOW_REVIEW"])
        self.assertFalse(rec.get("primary_flow") or rec.get("features"))
        self.assertEqual(self.b.verify()["pending"], 0)

    def test_later_primary_dispute_excludes_review_without_rewriting_price_label(self):
        s, m, p = self._active()
        r = issue(s, m, p, 1)
        last = issue(s, m, p, 4)
        first = approved_view.project(self.b, last["at"], day=DAY, symbol="AA", slot=1)
        self.assertEqual(first["status"], "mature")
        minute = r["anchors"]["equity"]["bar_hash"]
        s.e.feed.put(
            dict(
                fixture=True,
                kind="flow_evidence",
                minute_ref=minute,
                available_at=sf.et(DAY, "12:30").isoformat(),
                record=evidence(instant(r["end"]), quantity=-12),
            )
        )
        s.e.execute(s.jobs["review", ""])
        view = approved_view.project(
            self.b, sf.et(DAY, "16:02").isoformat(), day=DAY, symbol="AA", slot=1
        )
        self.assertEqual(view["issue"], first["issue"])
        self.assertEqual(view["label"], first["label"])
        review = view["review"]
        self.assertEqual(review["issued"], 2)
        self.assertEqual(review["missing"]["R02_FLOW_CHANGED"], 1)
        self.assertEqual(review["metrics"]["n"], 0)
        self.assertTrue(all(pair["n"] == 0 for pair in review["pairs"].values()))
        self.b.verify()

    def test_original_source_and_trade_sequence_are_required_in_historical_fit(self):
        from trading_system.factor_delivery import _history

        m, panels = fixture()
        ref = m["factor_review"]["flow_profile"]["series_ref"]
        calendar = sf.daily("current")[1]["clock"]["sessions"]
        p = deepcopy(panels[2][NAME][0])

        def verify(point):
            review = deepcopy(m["factor_review"])
            group = [point]
            review["history"][NAME]["2"] = bind(group)
            _history(group, review, NAME, ref, 2, {}, calendar)

        verify(p)
        p["value"] = -p["value"]
        with self.assertRaisesRegex(ValueError, "R02_FLOW_HISTORY"):
            verify(p)
        p["value"] = -p["value"]
        flow = p["flow"]
        flow["evidence"]["manifests"]["trade"][1] = "alternate"
        flow["review"] = bind([METHOD, ref, flow["valid_from"], flow["evidence"]])
        with self.assertRaisesRegex(ValueError, "R02_FLOW_SOURCE"):
            verify(p)
        first = deepcopy(panels[0][NAME][0])
        self.assertIsNone(first["value"])
        first["value"] = 0
        with self.assertRaisesRegex(ValueError, "R02_FLOW_HISTORY"):
            verify(first)
