"""D210. The three-way result uses M2 and individually witnessed two-minute prices."""
from copy import deepcopy
from datetime import timedelta
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import instant, decode, canonical
from trading_system.runtime import approved_view, approved_settlement, approved_daily
from trading_system.runtime.book import Book
from trading_system.runtime.outcomes import bind
from trading_system.seasonality import normalize_seasonal
from trading_system.factor_delivery import series_ref

if __package__:
    from .test_closed_candles import exercise_model, sf, PRODUCER
else:
    from test_closed_candles import exercise_model, sf, PRODUCER

NAME = "residual_bps"
METHOD = "cohort-overnight-residual/1"
ROLES = ("equity", "market", "sector")
DAY = sf.DAY


def signed(m, review, d):
    gates = m["gate_evidence"]
    gates[-1] = bind(review)
    m["verified_digest"] = bind(
        [
            d["prior"],
            d["session"],
            m["model"],
            m["table"],
            m["as_of"],
            2,
            m["threshold"],
            gates,
            d["clock"],
            review,
        ]
    )


def fixture(indices=(0, 1, 3, 4), *, corrupt=False):
    m, panels = exercise_model((NAME,), None, indices)
    d = sf.daily("current")[1]
    r = m["factor_review"]
    feeds = r["feeds"]
    b = d["weekly"]["baseline"]
    sources = d["sources"]
    mapping = dict(
        panel_ref=sources["panel_ref"],
        list_version=b["list_version"],
        evidence=bind(["original", sources["panel_ref"]]),
        known_at=sources["baseline"]["as_of"],
        reviewed_at=r["reviewed_at"],
        market=dict(
            instrument_id="MB", kind="market_index", price_basis="index_points", source_ref="day-index"
        ),
        sector=dict(
            instrument_id="SC", kind="sector_index", price_basis="index_points", source_ref="day-sector"
        ),
    )
    basis = dict(
        method=METHOD,
        prior_card_id=d["prior"]["prior_card_id"],
        baseline_id=b["baseline_id"],
        beta_market=b["beta_market"],
        beta_sector=b["beta_sector"],
        source=sources["baseline"],
        mapping=deepcopy(mapping),
        weekly_receipt=d["weekly_receipt"],
        panel_ref=sources["panel_ref"],
        cohort_digest=sources["cohort_digest"],
        weekly_input_digest=sources["weekly_input_digest"],
        feeds=bind(feeds),
        roster=bind(r["roster"]),
    )
    calendar = {row["session_date"]: row for row in d["clock"]["sessions"]}
    old = {}
    scope = bind([METHOD, feeds])
    for offset, history in panels.items():
        for j, row in enumerate(history[NAME]):
            day = row["session_date"]
            session = calendar[day]
            start = instant(session["open_at"])
            end = instant(row["slot_end"])
            available = (start - timedelta(minutes=20)).isoformat()
            stamp = old.setdefault(
                day,
                dict(
                    day=day,
                    scope=scope,
                    available_at=available,
                    baseline_hash=bind(["baseline", day]),
                    mapping_hash=bind(["earlier reviewed index mapping", scope]),
                    prior_hash=bind(["card", day]),
                    beta_market=0.25 + (j % 252) / 300,
                    beta_sector=-0.4,
                ),
            )
            legs = {}
            for k, role in enumerate(ROLES):
                count = (end - start) // timedelta(minutes=2)
                opening = count == 1
                origin = (end - timedelta(minutes=1 if opening else 2)).isoformat()

                def price(n):
                    return 100 + k + ((j % 252 + 3 * k + 7 * n) % 13) * 0.125

                legs[role] = dict(
                    start_kind="open" if opening else "close",
                    start_hash=bind([feeds[role], origin]),
                    start=100 + k if opening else price(count - 1),
                    close=price(count),
                )
            row["residual"] = dict(reset=0, legs=legs, exposure=bind(stamp))
            a, u, v = [10000 * (log(l["close"]) - log(l["start"])) for l in legs.values()]
            row["value"] = a - stamp["beta_market"] * u - stamp["beta_sector"] * v
        if corrupt:
            history[NAME][1]["value"] += 1
        r["history"][NAME][str(offset)] = bind(history[NAME])
    joins = {}
    for i, h in panels.items():
        if (i + 2) % 30 not in panels:
            continue
        values = []
        for p in h[NAME]:
            day = p["session_date"]
            stop = instant(p["slot_end"])
            if stop + timedelta(minutes=2) <= instant(calendar[day]["close_at"]):
                values.append(
                    [
                        day,
                        stop.isoformat(),
                        [
                            [
                                role,
                                p["sources"][role]["sha256"],
                                float(p["residual"]["legs"][role]["close"]),
                            ]
                            for role in ROLES
                        ],
                    ]
                )
        joins[str(i)] = dict(observations=bind(sorted(values)), reopened=[])
    r["residual_profile"] = dict(basis=basis, history=old, joins=joins)
    signed(m, r, d)
    return m, mapping, panels


def open_sample(book, m, mapping):
    alter = dict(producer=PRODUCER)
    if mapping is not None:
        alter["residual_mapping"] = mapping
    with patch.object(sf, "original", return_value=(m, None, None)):
        return sf.Sample(book, event="current", alter=alter)


def packet(m, panels, i, omit=False):
    d = sf.daily("current")[1]
    _, signal, ev = deepcopy(sf.original(i, "current"))
    r = m["factor_review"]
    f = ev["features"]
    history = panels[2 * i % 30]
    ev["delivery"]["history"] = history
    basis = r["residual_profile"]["basis"]
    legs = {}
    for role in ROLES:
        seq = ev["delivery"]["minutes"][role]
        a = seq[-3 if i else -2]
        b = seq[-1]
        legs[role] = dict(
            start=decode(a["raw"].encode())["close" if i else "open"],
            close=decode(b["raw"].encode())["close"],
            start_hash=a["sha256"],
            stop_hash=b["sha256"],
        )
    moves = {k: 10000 * (log(l["close"]) - log(l["start"])) for k, l in legs.items()}
    result = (
        moves["equity"]
        - basis["beta_market"]["estimate"] * moves["market"]
        - basis["beta_sector"]["estimate"] * moves["sector"]
    )
    end = instant(signal.slot_end)
    record = dict(
        method=METHOD,
        symbol="AA",
        day=DAY,
        slot=i,
        start=(end - timedelta(minutes=2)).isoformat(),
        end=end.isoformat(),
        start_kind="close" if i else "open",
        reset=0,
        prior_card_id=f["prior_card_id"],
        baseline_id=basis["baseline_id"],
        basis_ref=bind(basis),
        panel=bind(history[NAME]),
        legs=legs,
        moves=moves,
        residual_bps=result,
    )
    ev["approved_refs"].discard(f["transform_audit_ref"])
    f["transform_audit_ref"] = bind(ev["delivery"])
    ev["approved_refs"].add(f["transform_audit_ref"])
    if not omit:
        ev["approved_refs"].add(bind(record))
    ref = series_ref("AA", NAME, r["feeds"])
    ev["approved_refs"].add(ref)
    target = dict(
        session_date=DAY,
        series_ref=ref,
        slot_minutes=2,
        slot_end=f["slot_end"],
        available_at=f["slot_end"],
        value=result,
    )
    norm = normalize_seasonal(
        target,
        history[NAME],
        sessions=d["clock"]["sessions"],
        fit_at=r["fit_at"],
        series_ref=ref,
        binary=False,
    )
    assert not norm["reason"], norm
    f["factors"] = [
        dict(
            factor_id=NAME,
            source_bar_end=f["slot_end"],
            effective_from=f["slot_end"],
            value=dict(
                raw=result,
                reference_ref=ref,
                z=norm["value"],
                transform="WINSOR_Z",
                r02_decision_ref="LIVE-01/R02",
            ),
        )
    ]
    return (m, signal, ev), dict(record, reference=bind(record))


def run_sample(book):
    m, mapping, panels = fixture()
    s = open_sample(book, m, mapping)
    row = s.activate()
    assert row["slot_ready"], row.get("gaps")
    recs = {}
    for i in (0, 1, 3, 4):
        test, expected = packet(m, panels, i, omit=i == 4)
        sf.propose(s, i, precomputed=test)
        rec = recs[i] = s.slot(i)
        if i != 4:
            assert rec["forecast"]["kind"] == "PREDICTION", rec["forecast"]
            assert rec["residual"] == expected
        else:
            assert rec["forecast"]["reason_codes"] == ["R02_RESIDUAL_REFERENCE"], rec["forecast"]
    return s, row, recs


class Residual(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "fixture"
        self.b = Book(self.root, "fixture")
        self.addCleanup(lambda: self.b.close())

    def test_three_price_terms_reach_the_issued_result(self):
        s, row, recs = run_sample(self.b)
        for i in (0, 1):
            r = recs[i]
            self.assertTrue(approved_settlement.checked(row, r))
            x = r["residual"]
            self.assertEqual(x["start_kind"], "close" if i else "open")
            f = r["forecast"]
            self.assertEqual(f["contributions"][0]["factor_id"], NAME)
            self.assertIn(bind(x), r["envelope"]["input_snapshot_refs"])
            self.assertAlmostEqual(
                f["r_hat_bps"], f["drift_bps"] + f["contributions"][0]["contribution_bps"]
            )
        s.e.execute(s.jobs["review", ""])
        s.e.execute(s.jobs["prepare", "v1"])
        self.b.close()
        self.b = Book(self.root, "fixture")
        s.reopen(self.b)
        for i in (0, 1):
            d = approved_view.project(
                self.b, sf.et(DAY, "23:59:01").isoformat(), symbol="AA", day=DAY, slot=i
            )
            self.assertEqual(d["status"], "mature")
            self.assertEqual(d["issue"]["residual"], recs[i]["residual"])
            self.assertEqual(d["review"]["metrics"]["n"], 2)
            self.assertEqual(d["training"][0]["decision"], "RETAIN")
            self.assertAlmostEqual(
                d["label"]["actual_bps"], 10000 * log((102.6 + 0.2 * i) / (102 + 0.2 * i))
            )
        self.assertEqual(self.b.verify()["pending"], 0)

    def test_priors_and_ticker_names_cannot_authorize_unmapped_exposures(self):
        m, mapping, _ = fixture(indices=(0,))
        daily = sf.daily("current")[1]
        at = sf.et(DAY, "09:00").isoformat()
        self.assertIsNotNone(approved_daily.part2(daily, **m, at=at, residual_mapping=mapping))
        for delta in (dict(kind="etf"), dict(instrument_id="SC"), dict(price_basis="raw")):
            changed = dict(mapping, market=dict(mapping["market"], **delta))
            bad = deepcopy(m)
            bad["factor_review"]["residual_profile"]["basis"]["mapping"] = changed
            signed(bad, bad["factor_review"], daily)
            with self.assertRaisesRegex(ValueError, "R02_RESIDUAL_MAPPING"):
                approved_daily.part2(daily, **bad, at=at, residual_mapping=changed)
        bad = deepcopy(m)
        bad["factor_review"]["residual_profile"]["basis"]["beta_market"]["estimate"] += 1
        signed(bad, bad["factor_review"], daily)
        with self.assertRaisesRegex(ValueError, "R02_RESIDUAL_BASELINE"):
            approved_daily.part2(daily, **bad, at=at, residual_mapping=mapping)
        bad = deepcopy(m)
        history = bad["factor_review"]["residual_profile"]["history"]
        history[min(history)]["available_at"] = daily["received_at"]
        signed(bad, bad["factor_review"], daily)
        with self.assertRaisesRegex(ValueError, "R02_RESIDUAL_HISTORY"):
            approved_daily.part2(daily, **bad, at=at, residual_mapping=mapping)
        for column, pin in (
            ("mapping_hash", mapping["evidence"]),
            ("prior_hash", daily["prior_envelope"]["snapshot_hash"]),
            ("baseline_hash", daily["sources"]["baseline"]["snapshot_hash"]),
        ):
            bad = deepcopy(m)
            history = bad["factor_review"]["residual_profile"]["history"]
            history[min(history)][column] = pin
            signed(bad, bad["factor_review"], daily)
            with self.assertRaisesRegex(ValueError, "R02_RESIDUAL_HISTORY"):
                approved_daily.part2(daily, **bad, at=at, residual_mapping=mapping)
        # A prior, already knowable mapping can outlive a weekly baseline.
        older = deepcopy(m)
        old_review = older["factor_review"]
        profile = old_review["residual_profile"]
        existing = profile["basis"]["mapping"]
        existing["known_at"] = profile["history"][min(profile["history"])]["available_at"]
        for entry in profile["history"].values():
            entry["mapping_hash"] = existing["evidence"]
        signed(older, old_review, daily)
        self.assertIsNotNone(approved_daily.part2(daily, **older, at=at, residual_mapping=existing))
        row = open_sample(self.b, m, None).activate()
        self.assertTrue(row["issued"])
        self.assertFalse(row["slot_ready"])
        self.assertIn("R02_RESIDUAL_MAPPING", row["gaps"])

    def test_an_independently_hashed_but_different_historical_term_is_not_usable(self):
        m, mapping, panels = fixture(indices=(0,), corrupt=True)
        s = open_sample(self.b, m, mapping)
        self.assertTrue(s.activate()["slot_ready"])
        test, _ = packet(m, panels, 0)
        result = sf.propose(s, 0, verify=False, precomputed=test)
        self.assertEqual(result[1]["reason"], "R02_RESIDUAL_HISTORY")
        self.assertFalse((s.delivery / "0.json").exists())
        self.assertEqual(s.slot(0)["forecast"]["reason_codes"], ["R02_RESIDUAL_HISTORY"])

    def test_history_cannot_reuse_another_symbols_or_dates_original(self):
        from trading_system.factor_delivery import _history

        m, mapping, panels = fixture(indices=(0,))
        review = m["factor_review"]
        history = panels[0][NAME]
        daily = sf.daily("current")[1]
        a, b = history[250:252]
        self.assertNotEqual(a["session_date"], b["session_date"])
        old = a["sources"]["market"]["sha256"]
        wrong = b["residual"]["legs"]["equity"]
        wrong["start_hash"] = old
        wrong["start"] = a["residual"]["legs"]["market"]["close"]
        beta = review["residual_profile"]["history"][b["session_date"]]
        q, u, v = [
            10000 * (log(leg["close"]) - log(leg["start"])) for leg in b["residual"]["legs"].values()
        ]
        b["value"] = q - beta["beta_market"] * u - beta["beta_sector"] * v
        for batch in (history, history[::-1]):
            review["history"][NAME]["0"] = bind(batch)
            with self.assertRaisesRegex(ValueError, "R02_RESIDUAL_HISTORY|R02_TRACE_MIX"):
                _history(batch, review, NAME, b["series_ref"], 0, {}, daily["clock"]["sessions"])
        review["history"][NAME]["0"] = bind(history)
        signed(m, review, daily)
        s = open_sample(self.b, m, mapping)
        self.assertTrue(s.activate()["slot_ready"])
        case, _ = packet(m, panels, 0)
        result = sf.propose(s, 0, verify=False, precomputed=case)
        self.assertEqual(result[1]["reason"], "R02_RESIDUAL_HISTORY")
        self.assertFalse((s.delivery / "0.json").exists())
        self.assertEqual(s.slot(0)["forecast"]["reason_codes"], ["R02_RESIDUAL_HISTORY"])

    def test_same_minute_close_is_not_two_prices_across_adjacent_offsets(self):
        from trading_system.factor_delivery import _history

        m, mapping, panels = fixture(indices=(0, 1, 14))
        review = m["factor_review"]
        daily = sf.daily("current")[1]
        profile = review["residual_profile"]
        self.assertEqual(set(profile["joins"]), {"0", "28"})
        for offset, batch in panels.items():
            h = batch[NAME]
            _history(h, review, NAME, h[0]["series_ref"], offset, {}, daily["clock"]["sessions"])
        x, y = (panels[o][NAME][251] for o in (0, 2))
        previous = x["sources"]["equity"]["sha256"]
        leg = y["residual"]["legs"]["equity"]
        self.assertEqual(leg["start_hash"], previous)
        self.assertEqual(leg["start"], x["residual"]["legs"]["equity"]["close"])
        history = panels[2][NAME]
        leg["start_hash"] = bind(["other", previous])
        review["history"][NAME]["2"] = bind(history)
        with self.assertRaisesRegex(ValueError, "R02_RESIDUAL_CONTINUITY"):
            _history(history, review, NAME, y["series_ref"], 2, {}, daily["clock"]["sessions"])
        leg["start_hash"] = previous
        leg["start"] += 0.125
        beta = profile["history"][y["session_date"]]
        a, u, v = [10000 * (log(l["close"]) - log(l["start"])) for l in y["residual"]["legs"].values()]
        y["value"] = a - beta["beta_market"] * u - beta["beta_sector"] * v
        review["history"][NAME]["2"] = bind(history)
        signed(m, review, daily)
        s = open_sample(self.b, m, mapping)
        self.assertTrue(s.activate()["slot_ready"])
        first, _ = packet(m, panels, 0)
        sf.propose(s, 0, precomputed=first)
        actual = s.slot(0)
        self.assertEqual(actual["forecast"]["kind"], "PREDICTION")
        second, _ = packet(m, panels, 1)
        denied = sf.propose(s, 1, precomputed=second, verify=False)
        self.assertEqual(denied[1]["reason"], "R02_RESIDUAL_CONTINUITY")
        self.assertEqual(s.slot(1)["forecast"]["reason_codes"], ["R02_RESIDUAL_CONTINUITY"])
        self.assertEqual(self.b.read("approved_forecast", DAY + "/0"), actual)

    def test_reopened_series_excludes_only_an_independently_declared_restart(self):
        from trading_system.slot_residual import continuity

        m, _, panels = fixture(indices=(0, 1))
        r = m["factor_review"]
        sessions = sf.daily("current")[1]["clock"]["sessions"]
        x, y = panels[0][NAME], panels[2][NAME]
        link = r["residual_profile"]["joins"]["0"]
        y[1]["residual"]["reset"] = 2
        for leg in y[1]["residual"]["legs"].values():
            leg["start_kind"] = "open"
        with self.assertRaisesRegex(ValueError, "R02_RESIDUAL_CONTINUITY"):
            continuity(y, r, 2, sessions)
        link["reopened"] = [instant(x[1]["slot_end"]).isoformat()]
        with self.assertRaisesRegex(ValueError, "R02_RESIDUAL_CONTINUITY"):
            continuity(x, r, 0, sessions)
        keep = [p for p in x if p is not x[1]]
        link["observations"] = bind(
            sorted(
                [
                    [
                        p["session_date"],
                        instant(p["slot_end"]).isoformat(),
                        [
                            [
                                role,
                                p["sources"][role]["sha256"],
                                float(p["residual"]["legs"][role]["close"]),
                            ]
                            for role in ROLES
                        ],
                    ]
                    for p in keep
                ]
            )
        )
        continuity(x, r, 0, sessions)
        continuity(y, r, 2, sessions)

    def test_true_reset_uses_the_same_origin_on_all_three_legs(self):
        from trading_system.factor_delivery import inspect_minutes, snapshot

        m, _, panels = fixture(indices=(3,))
        d = sf.daily("current")[1]
        review = m["factor_review"]
        frozen = canonical(
            dict(
                review=review,
                session=d["session"],
                prior=d["prior"],
                as_of=m["as_of"],
                sessions=d["clock"]["sessions"],
            )
        )
        (_, sig, ev), _ = packet(m, panels, 3)
        _, (tapes, _) = inspect_minutes(frozen, ev["delivery"]["minutes"], health=ev["health"])
        # A different open must change the post-reset calculation but never
        # the return of an uninterrupted series.
        for j, t in enumerate(tapes):
            t._rows[-2]["open"] *= 1 + (j + 1) / 1000

        def calculate(reset):
            tapes[0]._reset = reset
            return snapshot(tapes, d["prior"], review, sig.slot_end, ev["features"]["available_at"])[
                "raw"
            ][NAME]

        def move(t, first):
            a = t._rows[-2]["open"] if first else t._rows[-3]["close"]
            return 10000 * log(t._rows[-1]["close"] / a)

        b = d["weekly"]["baseline"]
        for i in [0, 5, 6]:
            a, u, v = [move(t, i == 6) for t in tapes]
            self.assertAlmostEqual(
                calculate(i), a - b["beta_market"]["estimate"] * u - b["beta_sector"]["estimate"] * v
            )
        self.assertNotEqual(calculate(5), calculate(6))
        with self.assertRaisesRegex(ValueError, "HALTED_OR_WARMUP"):
            calculate(7)
