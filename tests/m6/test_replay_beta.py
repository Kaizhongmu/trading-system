"""Arithmetic, leakage and custody checks. No business inputs."""
from io import BytesIO
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system import replay_beta as b, beta_reports, history_sample
from trading_system.core import canonical, digest
from trading_system.shadow_exchange import store_new


def times():
    return [s for s in b.evaluation_sessions(available_at="2024-06-21T17:00:00Z") if s["open_at"]]


def frame(session):
    grid = b.slot_schedule(session, slot_minutes=2, as_of=session["available_at"])
    return [dict(member=i, slot_end=t, status="issued" if n == 14 else "short_window",
                 mean_bps=i-1, sigma_bps=2, zero_bps=0, zero_sigma_bps=3)
            for n, t in enumerate(grid) for i in range(4)]


def estimates():
    return {i: dict(member=i, common=60, beta=1.5, reason=None) for i in (0, 1, 3)}


def result(r, y):
    return dict(member=r["member"], slot_end=r["slot_end"],
                horizon_end=(b.instant(r["slot_end"])+b.HORIZON).isoformat(),
                **b.minute_replay._score(dict(r, mean_bps=r["model"], zero_bps=0), y))


class DevelopmentBeta(TestCase):
    def test_member_identity_never_relies_on_numeric_equality(self):
        session = times()[61]
        for value in (True, 1.0):
            records = frame(session)
            records[1]["member"] = value
            with self.assertRaisesRegex(ValueError,"BETA_FRAME"):
                b._before(session,records,estimates(),2)
            params = estimates()
            params[1]["member"] = value
            with self.assertRaisesRegex(ValueError,"BETA_SCOPE"):
                b._before(session,frame(session),params,2)
            rows,_ = b._before(session,frame(session),estimates(),2)
            results = [result(r,1.) for r in rows]
            results[1]["member"] = value
            with self.assertRaisesRegex(ValueError,"BETA_MEMBER"):
                b._after(rows,results,2)

    def test_timestamp_gate_and_price_order(self):
        day = times()[0]["session_date"]
        head = ",".join(["timestamp", *history_sample._COLUMNS, "session"])+"\n"
        fields = ["1", "3", "1", "2", "1"]+["unavailable"]*(len(history_sample._COLUMNS)-5)
        data = [f'{day} {t//60:02}:{t%60:02}:00,'+",".join(fields)+",reg\n" for t in range(570,960)]
        prefix = (head+"".join(data)).encode()
        stream = BytesIO(prefix+b"9999-12-31\xff")
        values = next(b._stream(stream, [day]))
        self.assertEqual(len(values), 78)
        self.assertEqual(values, [10000*log(2)]+[0.]*77)
        self.assertEqual(stream.tell(), len(prefix)+10)
        self.assertIsNone(next(b._stream(BytesIO(prefix[:-len(data[-1])]), [day])))
        with self.assertRaisesRegex(ValueError, "BETA_SEQUENCE"):
            next(b._stream(BytesIO(prefix+data[-1].encode()), [day]))

    def test_ratio_pooled_and_short_days_never_filled(self):
        common = [([1]*78, [2]*78), ([3]*78, [-1]*78)]*15
        omitted = [(None, [2000]*78)]*30
        x = b._estimate(common+omitted, 0, 1)
        self.assertAlmostEqual(x["raw"], -.1)
        self.assertAlmostEqual(x["beta"], .8/3)
        self.assertEqual(x["common"], 30)
        self.assertEqual(b._estimate(common[:-1]+omitted+[omitted[0]], 0, 1)["reason"], "SHORT_HISTORY")
        self.assertEqual(b._estimate([([0]*78, [1]*78)]*60, 0, 1)["reason"], "MARKET_VARIANCE")
        with self.assertRaisesRegex(ValueError, "BETA_WINDOW"):
            b._estimate(common, 0, 1)
        with self.assertRaisesRegex(ValueError, "BETA_WINDOW"):
            b._estimate(common+common, 1, 1)

    def test_same_frame_and_distinct_zero_scales(self):
        session = times()[61]
        records = frame(session)
        rows, counts = b._before(session, records, estimates(), 2)
        self.assertEqual([r["member"] for r in rows], [0,1,3])
        self.assertEqual([r["market_beta"] for r in rows], [1.5]*3)
        self.assertEqual(counts["scheduled"], counts["issued"]+counts["short_window"])
        labels = [result(rows[0], 1), result(rows[1], 0),
                  dict(member=3, slot_end=rows[2]["slot_end"], reason="MISSING_SIX_MINUTES")]
        scored, totals = b._after(rows, labels, 2)
        self.assertEqual(totals["paired"], 2)
        self.assertEqual(totals["paired_missing"], 1)
        self.assertAlmostEqual(scored[0]["delta"]["zero_prediction"], -3/8)
        self.assertAlmostEqual(scored[0]["delta"]["market_beta"], -3.75/8)
        self.assertNotEqual(scored[0]["delta"]["zero_prediction"], scored[0]["original_zero_delta"])
        self.assertEqual(b._metrics(scored)["sides"]["model"]["votes"], 1)
        self.assertIsNone(b._metrics(scored)["sides"]["zero_prediction"]["hit_rate"])
        for y in (-1e6, 1e6, None):
            self.assertEqual(b._after(rows, labels+[dict(member=2, actual_bps=y)], 2), (scored, totals))
        with self.assertRaisesRegex(ValueError, "BETA_LABEL_KEY"):
            b._after(rows, labels[::-1], 2)
        with self.assertRaisesRegex(ValueError, "BETA_HORIZON"):
            b._after(rows, [dict(labels[0], horizon_end=rows[0]["slot_end"]), *labels[1:]], 2)
        records[58]["status"] = "gap_slots"
        incomplete, counts = b._before(session, records, estimates(), 2)
        self.assertEqual(counts["unmatched"], 3)
        self.assertEqual(b._after(incomplete, labels, 2)[1]["unmatched_missing"], 1)
        self.assertFalse(b._after(incomplete, labels, 2)[0])
        records[58]["slot_end"] = records[62]["slot_end"]
        with self.assertRaisesRegex(ValueError, "BETA_FRAME"):
            b._before(session, records, estimates(), 2)

    def test_day_weighting_and_missing_dates(self):
        session = times()[61]
        rows = b._before(session, frame(session), estimates(), 2)[0]
        xs = b._after(rows, [result(r, 3) for r in rows], 2)[0]
        values = [b._metrics([xs[0]]*7), b._metrics([xs[2]]), None]
        days = [dict(day=str(i), primary=s, strict=None, counts={}) for i,s in enumerate(values)]
        total = b._summary(days)
        self.assertEqual(total["primary"]["days"], 2)
        self.assertEqual(total["primary"]["n"], 8)
        self.assertEqual(total["primary"]["sides"]["model"]["mae_bps"], 2.5)
        self.assertIsNone(total["strict"])
        tests = b._tests(days)
        self.assertEqual(tests["family"]["registered"], 2)
        for k in b._CONTROLS:
            self.assertAlmostEqual(tests["reports"][k]["mean"], total["primary"]["delta"][k])
            self.assertEqual(tests["reports"][k]["excluded_sessions"], ("2",))

    def test_original_pins_and_times(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            orig, dev = root/"old", root/"dev"
            orig.mkdir(mode=0o700)
            dev.mkdir(mode=0o700)
            d = times()
            day = d[61]["session_date"]
            name = day+".forecast.json"
            identity = dict(day=day, version="version", phase="development", through=d[59]["session_date"],
                            fit_rows=2)
            key = store_new(orig/name, canonical(dict(identity, records=[])))
            r = store_new(dev/name, canonical(dict(identity, original_sha256=key, previous_review_sha256=None)))
            entry = dict(identity, forecast_sha256=r)
            self.assertEqual(b._source(dev, orig, entry, day, d[59]["session_date"], None)[1], key)
            with self.assertRaisesRegex(ValueError, "BETA_DEVELOPMENT"):
                b._source(dev, orig, entry, day, d[58]["session_date"], None)
            with self.assertRaisesRegex(ValueError, "BETA_DEVELOPMENT"):
                b._source(dev, orig, entry, day, day, "other")
            with self.assertRaisesRegex(ValueError, "INPUT_PIN"):
                b._source(dev, orig, dict(entry, forecast_sha256=digest(b"other")), day, day, None)

    def test_report_rejects_missing_anchor_and_extra_month(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            pin = store_new(root/"summary.json", canonical(dict(schema=b._SCHEMA, eligible=False,
                          day_credit=0, frozen_evaluated=False, months={"../invalid":"x"})))
            with self.assertRaisesRegex(ValueError, "BETA_REPORT_PIN"):
                beta_reports.publish(root, None, root)
            with self.assertRaisesRegex(ValueError, "BETA_MONTHS"):
                beta_reports.publish(root, pin, root)
