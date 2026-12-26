"""One calendar and two distinct volume clocks through research, priors and event labels."""
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.runtime import desk, outcomes, result
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from trading_system.runtime.research import analyze
from test_application import FIRST, LAST, SETTINGS, fill
from test_daily import sample, card

MON = "2026-11-09"
FRI = "2026-11-06"


def premarket(e, mode="aligned"):
    """19 x 100 plus a final 1,100 in the last 20 complete premarket windows."""
    put = e.feed.put

    def daily(x, **kw):
        if x["kind"] == "daily":
            put(dict(x, volume=1000), **kw)
        if x["kind"] == "minute" and x["day"] == LAST:
            minute = dict(x, day=MON)
            for field in ("start", "end", "available_at"):
                minute[field] = minute[field].replace(LAST, MON)
            put(minute, **kw)

    with patch.object(e.feed, "put", side_effect=daily):
        fill(e, n=0)
    days = [k for k, s in e.dates.items() if k <= MON and s["open_at"]][-23:]
    for day in days:
        source = "alternate" if mode == "source" and day == days[-5] else "fixture"
        when = "07:00" if mode == "clock" and day == days[-5] else "08:29"
        value = 300 if day == MON else 1100 if day == FRI else 100
        if mode == "zero":
            value = 190 if day == MON else 0 if day == FRI else 100
        if mode == "allzero" and day != MON:
            value = 0
        if mode == "missing" and day == days[-5]:
            continue
        for symbol in ("AAA", "BBB", "CCC"):
            put(
                dict(
                    kind="pre",
                    fixture=True,
                    symbol=symbol,
                    day=day,
                    source=source,
                    pre_volume=value,
                    pre_bps=1,
                    observed_at=et(day, when).isoformat(),
                    available_at=et(day, "08:29").isoformat(),
                )
            )
    if mode in ("later", "other", "corrected", "simultaneous"):
        day = days[-5]
        put(
            dict(
                kind="pre",
                fixture=True,
                symbol="AAA",
                day=day,
                source="alternate" if mode in ("other", "simultaneous") else "fixture",
                pre_volume=350,
                pre_bps=2,
                observed_at=et(day, "08:45" if mode == "later" else "08:29").isoformat(),
                available_at=et(day, "08:29" if mode == "simultaneous" else "08:46").isoformat(),
            )
        )
    return days


def event_fixture(e, legacy=False):
    put = e.feed.put

    def prices(x, **kw):
        if x["kind"] == "daily":
            x["volume"] = 2000 if x["day"] == FIRST else 1000
        put(x, **kw)

    with patch.object(e.feed, "put", side_effect=prices):
        fill(e, n=8)
    event = dict(
        available_at=et(FIRST, "09:02").isoformat(),
        first_published_at=et(FIRST, "09:01").isoformat(),
        symbols=["AAA"],
        event_id="volume",
        first_day=FIRST,
    )
    b = e.b
    b.once(
        "register/volume",
        event["available_at"],
        lambda: outcomes.register_events(b, e.feed, SETTINGS, e.dates, [event], event["available_at"]),
    )
    ref = dict(
        event_id=event["event_id"],
        symbol="AAA",
        available_at=event["available_at"],
        version=outcomes.bind(event),
        first_day=FIRST,
    )
    e.run(through=et(FIRST, "09:32:08").isoformat())

    def settle(at):
        if not legacy:
            return outcomes.settle_events(b, e.feed, e.dates, at)
        traded = [d for d, r in e.dates.items() if r["open_at"]]
        for k, item in b.unsettled("event_window", at):
            if item["day"] > at[:10]:
                continue
            origin = b.read("event_origin", item["origin"])
            old, _ = outcomes._event_label(e.feed, e.dates, traded, item, origin, at, legacy_volume=True)
            b.label("event_window", k, old)

    for day, h in ((FIRST, "13:01"), (LAST, "16:01")):
        at = et(day, h).isoformat()
        b.once("settle/" + day, at, lambda: settle(at))
    return ref, at


class Volume(TestCase):
    def test_day_and_risk_agree_across_both_sides_of_early_close(self):
        for d, ratio, samples in ((FRI, 2.0, 20), ("2026-11-30", None, 0), ("2026-12-07", None, 19)):
            with self.subTest(d=d):
                args = sample(d)
                days = list(args["panel"])
                for k in days:
                    x = args["panel"][k]["AA"]
                    x.update(volume=2000 if k == days[-1] else 1000)
                    x.pop("pre_volume")
                c = card(args)
                research = analyze(
                    **{k: v for k, v in args.items() if k != "research"}, previous=None, records=[]
                )
                obs = next(r for r in research["observations"] if r["symbol"] == "AA")["days"][-1]
                risk = c["risk"]
                self.assertEqual(obs["volume_ratio"], ratio)
                self.assertEqual(risk["volume_ratio"], ratio)
                self.assertEqual(risk["volume_window"]["samples"], samples)
                self.assertEqual(risk["volume_window"]["last"], days[-2])
                self.assertEqual("VOLUME_WINDOW_INCOMPLETE" in c["gaps"], ratio is None)
                if ratio is None:
                    self.assertIsNone(risk["volume_bps"])
                else:
                    self.assertAlmostEqual(risk["volume_bps"], risk["har_bps"] * 0.05)
                self.assertAlmostEqual(
                    c["sigma_day"],
                    risk["har_bps"]
                    + risk["pre_contribution_bps"]
                    + risk["negative_bps"]
                    + (risk["volume_bps"] or 0),
                )
                args["panel"][days[-1]]["AA"]["volume"] = 500
                self.assertEqual(card(args)["mu_id"], c["mu_id"])

    def test_v2_compares_previous_twenty_and_rejects_clock_or_feed_mismatch(self):
        for mode in ("aligned", "source", "clock", "missing"):
            with self.subTest(mode=mode), TemporaryDirectory() as directory:
                path = Path(directory) / "fixture"
                b = Book(path, "fixture")
                try:
                    b.select(et(FRI, "00:00").isoformat(), **SETTINGS)
                    # Deploy on Saturday. A missing Friday feed must not trip a test hold.
                    e = Engine(b, "2026-11-07", MON)
                    days = premarket(e, mode)
                    at = et(MON, "09:32:08").isoformat()
                    e.run(through=at)
                    actual = desk.project(b, at=at)
                    c = actual["card"]
                    prediction = actual["live"]["prediction"]
                    self.assertEqual(prediction["card_version"], c["version"])
                    future = sum(c["shares"][1:4]) / sum(c["shares"])
                    self.assertAlmostEqual(prediction["sigma_bps"], c["sigma_day"] * future**0.5)
                    self.assertEqual((c["checkpoint"], c["pre_day"]), ("v2", MON))
                    risk = c["risk"]
                    w = risk["pre_volume_window"]
                    self.assertEqual((w["first"], w["last"], w["clock"]), (days[-21], FRI, "08:29:00"))
                    self.assertEqual(risk["volume_ratio"], 1.0)
                    if mode == "aligned":
                        self.assertEqual((w["mean"], w["samples"], w["missing"]), (150, 20, []))
                        self.assertEqual(risk["pre_volume_ratio"], 2.0)
                        self.assertAlmostEqual(risk["volume_bps"], risk["har_bps"] * 0.05)
                    else:
                        self.assertIsNone(risk["pre_volume_ratio"])
                        self.assertEqual((w["samples"], w["missing"]), (19, [days[-5]]))
                        self.assertIn("PRE_VOLUME_WINDOW_INCOMPLETE", c["gaps"])
                        self.assertEqual(risk["volume_bps"], 0)
                    before = b.verify()
                finally:
                    b.close()
                b = Book(path, "fixture", readonly=True)
                try:
                    self.assertEqual(b.verify(), before)
                    self.assertEqual(desk.project(b, at=at)["card"], c)
                finally:
                    b.close()

    def test_matching_clock_source_zero_and_correction_reach_first_slot(self):
        for mode in ("later", "other", "zero", "corrected", "simultaneous", "allzero"):
            with self.subTest(mode=mode), TemporaryDirectory() as directory:
                path = Path(directory) / "fixture"
                b = Book(path, "fixture")
                try:
                    b.select(et(FRI, "00:00").isoformat(), **SETTINGS)
                    e = Engine(b, "2026-11-07", MON)
                    days = premarket(e, mode)
                    at = et(MON, "09:38:08").isoformat()
                    e.run(through=at)
                    c = desk.project(b, at=et(MON, "09:32:08").isoformat())["card"]
                    risk = c["risk"]
                    w = risk["pre_volume_window"]
                    self.assertEqual((w["samples"], w["missing"]), (20, []))
                    compare = next(x for x in w["observations"] if x["day"] == days[-5])
                    self.assertEqual(
                        compare["volume"], 350 if mode == "corrected" else 0 if mode == "allzero" else 100
                    )
                    self.assertEqual(
                        compare["available_at"],
                        et(days[-5], "08:46" if mode == "corrected" else "08:29").isoformat(),
                    )
                    expected = 300 / 162.5 if mode == "corrected" else 2
                    if mode == "allzero":
                        self.assertEqual(w["mean"], 0)
                        self.assertIsNone(risk["pre_volume_ratio"])
                        extra = 0
                    else:
                        self.assertEqual(risk["pre_volume_ratio"], expected)
                        extra = risk["har_bps"] * 0.05 * (expected - 1)
                    self.assertAlmostEqual(risk["volume_bps"], extra)
                    slot = b.read("slot", MON + "/0")["prediction"]
                    self.assertEqual(slot["card_version"], c["version"])
                    self.assertAlmostEqual(
                        slot["sigma_bps"],
                        c["sigma_day"] * (sum(c["shares"][1:4]) / sum(c["shares"])) ** 0.5,
                    )
                    data = result.project(b, at, symbol="AAA", day=MON, slot=0)
                    self.assertEqual(data["card_version"], c["version"])
                    self.assertEqual(data["status"], "mature")
                    before = b.verify()
                finally:
                    b.close()
                b = Book(path, "fixture", readonly=True)
                try:
                    self.assertEqual(result.project(b, at, symbol="AAA", day=MON, slot=0), data)
                    self.assertEqual(b.verify(), before)
                finally:
                    b.close()

    def test_late_corrected_embedded_observation_wins_over_older_separate_pre(self):
        with TemporaryDirectory() as directory:
            b = Book(Path(directory) / "fixture", "fixture")
            try:
                b.select(et(FRI, "00:00").isoformat(), **SETTINGS)
                e = Engine(b, "2026-11-07", MON)
                put = e.feed.put

                def revised(row, **kw):
                    if row["kind"] == "daily" and row["day"] == FRI and row["symbol"] in ("AAA", "BBB"):
                        row = dict(
                            row,
                            pre_at=et(FRI, "08:46").isoformat(),
                            pre_observed_at=et(FRI, "08:29").isoformat(),
                            pre_source="fixture",
                            pre_bps=25,
                            pre_volume=210,
                        )
                    return put(row, **kw)

                with patch.object(e.feed, "put", side_effect=revised):
                    premarket(e)
                t = et(MON, "08:29").isoformat()
                put(
                    dict(
                        kind="pre",
                        fixture=True,
                        symbol="AAA",
                        source="alternate",
                        day=MON,
                        observed_at=t,
                        available_at=t,
                        pre_volume=300,
                        pre_bps=85,
                    )
                )
                stop = et(MON, "09:38:08").isoformat()
                e.run(through=stop)
                state = desk.project(b, at=et(MON, "09:32:08").isoformat())
                c = state["card"]
                self.assertEqual(c["checkpoint"], "v1")
                self.assertEqual(c["pre"]["AAA"]["pre_bps"], 25)
                self.assertEqual(c["risk"]["pre_volume_ratio"], 2.1)
                slot = state["live"]["prediction"]
                self.assertEqual(slot["card_version"], c["version"])
                self.assertAlmostEqual(
                    slot["sigma_bps"], c["sigma_day"] * (sum(c["shares"][1:4]) / sum(c["shares"])) ** 0.5
                )
                self.assertEqual(
                    result.project(b, stop, symbol="AAA", day=MON, slot=0)["status"], "mature"
                )
                b.verify()
            finally:
                b.close()

    def test_v1_and_initialization_do_not_select_a_vendor_by_its_hash(self):
        values = []
        for source in ("alternate29", "zz2"):
            with self.subTest(source=source), TemporaryDirectory() as directory:
                b = Book(Path(directory) / "fixture", "fixture")
                try:
                    b.select(et(FRI, "00:00").isoformat(), **SETTINGS)
                    e = Engine(b, "2026-11-07", MON)
                    premarket(e)
                    for symbol in ("AAA", "BBB"):
                        for day in (FRI, MON):
                            t = et(day, "08:29").isoformat()
                            e.feed.put(
                                dict(
                                    kind="pre",
                                    fixture=True,
                                    symbol=symbol,
                                    day=day,
                                    source=source,
                                    pre_volume=300,
                                    pre_bps=85,
                                    observed_at=t,
                                    available_at=t,
                                )
                            )
                    end = et(MON, "09:38:08").isoformat()
                    e.run(through=end)
                    cards = [v for _, v, _ in b.rows("prior", end) if v.get("pre_day")]
                    self.assertIn("v1", {v["checkpoint"] for v in cards})
                    for c in cards:
                        self.assertIsNone(c["pre"]["AAA"])
                        self.assertIsNone(c["pre"]["BBB"])
                        self.assertIsNotNone(c["pre"]["CCC"])
                    view = desk.project(b, at=et(MON, "09:32:08").isoformat())
                    self.assertEqual(view["card"]["checkpoint"], "v1")
                    pred = view["live"]["prediction"]
                    self.assertEqual(pred["card_version"], view["card"]["version"])
                    self.assertEqual(
                        result.project(b, end, symbol="AAA", day=MON, slot=0)["status"], "mature"
                    )
                    values.append((view["card"]["mu_on"], pred["mean_bps"], pred["sigma_bps"]))
                    b.verify()
                finally:
                    b.close()
        self.assertEqual(values[0], values[1])

    def test_current_observation_conflict_is_not_decided_by_sorting_vendors(self):
        with TemporaryDirectory() as directory:
            b = Book(Path(directory) / "fixture", "fixture")
            try:
                e = Engine(b, "2026-11-07", MON)
                at = et(MON, "08:29").isoformat()
                current = dict(
                    kind="pre",
                    fixture=True,
                    symbol="AAA",
                    source="fixture",
                    day=MON,
                    observed_at=at,
                    available_at=at,
                    pre_bps=2,
                    pre_volume=100,
                )
                e.feed.put(current)
                e.feed.put(dict(current, source="alternate", pre_volume=30))
                self.assertNotIn("AAA", e.feed.panel(SETTINGS, at, MON)[MON])
                later = et(MON, "08:30").isoformat()
                e.feed.put(dict(current, available_at=later, pre_volume=200))
                self.assertNotIn("AAA", e.feed.panel(SETTINGS, at, MON)[MON])
                self.assertEqual(e.feed.panel(SETTINGS, later, MON)[MON]["AAA"]["pre_volume"], 200)
                with self.assertRaisesRegex(ValueError, "PRE_VOLUME"):
                    e.feed.put(dict(current, available_at=later, pre_volume=-1))
            finally:
                b.close()

    def test_pre_day_before_target_and_premarket_only_match_across_short_close(self):
        for d in ("2026-11-30", "2026-12-07"):
            with self.subTest(target=d):
                args = sample(d)
                days = list(args["panel"])
                for day in days:
                    row = args["panel"][day]["AA"]
                    row.update(
                        volume=1000,
                        pre_volume=300 if day == days[-1] else 1100 if day == days[-2] else 100,
                        pre_at=et(day, "08:30").isoformat(),
                        pre_observed_at=et(day, "08:29").isoformat(),
                    )
                c = card(args)
                w = c["risk"]["pre_volume_window"]
                self.assertIsNone(c["risk"]["volume_ratio"])
                self.assertEqual((w["first"], w["last"], w["day"]), (days[-21], days[-2], days[-1]))
                self.assertEqual(c["risk"]["pre_volume_ratio"], 2.0)
                self.assertAlmostEqual(c["risk"]["volume_bps"], c["risk"]["har_bps"] * 0.05)
                args["panel"][days[-3]]["AA"]["pre_observed_at"] = et(days[-3], "08:30:01").isoformat()
                bad = card(args)
                self.assertIsNone(bad["risk"]["pre_volume_ratio"])
                self.assertIsNone(bad["risk"]["volume_bps"])
                self.assertEqual(c["mu_id"], bad["mu_id"])
                self.assertGreater(c["sigma_day"], bad["sigma_day"])

    def test_premarket_receipt_cannot_substitute_for_observation_time(self):
        args = sample(FRI)
        for day, prices in args["panel"].items():
            prices["AA"].update(pre_at=et(day, "08:30").isoformat(), pre_volume=80)
        x = card(args)
        self.assertIsNone(x["risk"]["pre_volume_ratio"])
        self.assertIsNone(x["risk"]["pre_volume_window"]["clock"])
        self.assertIn("PRE_VOLUME_WINDOW_INCOMPLETE", x["gaps"])
        self.assertIsNotNone(x["mu_id"])

    def test_lagged_v2_does_not_backfill_the_missing_day_with_an_older_volume(self):
        args = sample(MON)
        days = list(args["panel"])
        for day in days:
            args["panel"][day]["AA"].update(
                pre_volume=100,
                pre_at=et(day, "08:30").isoformat(),
                pre_observed_at=et(day, "08:29").isoformat(),
            )
        args["at"] = args["research"]["at"] = et(MON, "08:30").isoformat()
        args["panel"].pop(days[-1])
        args["panel"][MON] = dict(
            AA=dict(
                day=MON,
                pre_volume=200,
                pre_bps=1,
                source="synthetic",
                observed_at=et(MON, "08:29").isoformat(),
                available_at=args["at"],
            )
        )
        c = card(args)
        self.assertEqual(c["lag"], 1)
        self.assertEqual(c["risk"]["pre_volume_window"]["missing"], [FRI])
        self.assertIsNone(c["risk"]["pre_volume_ratio"])

    def test_early_label_keeps_returns_and_old_receipt_keeps_its_edition(self):
        for legacy in (True, False):
            with self.subTest(legacy=legacy), TemporaryDirectory() as temp:
                b = Book(Path(temp) / "fixture", "fixture")
                try:
                    b.select(et(FIRST, "00:00").isoformat(), **SETTINGS)
                    e = Engine(b, FIRST, LAST)
                    ref, at = event_fixture(e, legacy)
                    known = b.verify()
                    rows = result.event_results(b, e.feed, SETTINGS, FIRST, at, [ref])
                    for i, expected in enumerate((30.439728273440846, 9.279444499221906)):
                        x = rows[i]
                        self.assertEqual(x["status"], "mature")
                        self.assertAlmostEqual(x["id_bps"], expected)
                        self.assertAlmostEqual(
                            sum(
                                a["coefficient"] * 1e4 * log(a["close"] / a["start_price"])
                                for a in x["evidence"]["legs"]
                            ),
                            expected,
                        )
                        self.assertIsNone(x["volume_ratio"])
                        self.assertEqual(x["evidence"]["legacy_volume"], legacy)
                        self.assertEqual(x["evidence"]["volume_window"]["samples"], (0, 19)[i])
                        if legacy:
                            self.assertAlmostEqual(x["legacy_volume_ratio"], (2.0, 1000 / 1050)[i])
                        else:
                            self.assertIsNone(x["legacy_volume_ratio"])
                    self.assertEqual(known, b.verify())
                finally:
                    b.close()
