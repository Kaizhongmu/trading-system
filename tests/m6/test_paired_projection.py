"""Synthetic arithmetic and chain boundaries only. No research archive is accessed."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from desktop.paired_projection import verified_days
from trading_system import intraday_tuning as tune, late_factor, late_state, midquote_fit
from trading_system.core import ET, canonical, decode, digest
from trading_system.shadow_exchange import store_new


DAYS = ["2001-03-29", "2001-03-30", "2001-04-02"]
D = DAYS[-1]


def write(root, name, obj):
    return store_new(root/(name+".json"), canonical(obj))


def replace(root, name, change):
    path = root/(name+".json")
    obj = decode(path.read_bytes())
    change(obj)
    raw = canonical(obj)
    path.write_bytes(raw)
    return digest(raw)


def price_day(d, n):
    start = datetime.fromisoformat(d+"T09:30:00").replace(tzinfo=ET)
    raw, points = [], []
    labels = dict(day=d, base={}, scores={}, missing=[], clean=False)
    memory = {}
    for i in range(n):
        k = 384+24*i
        t = start+timedelta(seconds=5*k)
        raw.append(dict(step=k, slot_end=t.isoformat(), horizon_end=(t+timedelta(minutes=6)).isoformat()))
        sides = tune.predict(memory, .25, .6, 2., [0, 3.])
        band = {"80":[-1., 1.], "90":[-2., 2.]} if i % 2 else None
        points.append(dict(step=k, sides=sides, bands=dict(joint=band,current=band), route="WITHOUT_ONLY"))
        y = float(i % 3-1)
        if n < 177 and i >= n-3:
            labels["missing"].append(k)
        else:
            labels["base"][str(k)] = dict(without=dict(actual_bps=y),
                zero=dict(actual_bps=y, **midquote_fit._side(y, sides["zero"])))
    return raw, points, labels, tune.settle(points, labels)[0]


def candidate(raw, points, labels, late):
    forecasts, actual, absent = [], [], []
    for i, (clock, p) in enumerate(zip(raw, points)):
        k = clock["step"]
        if (late and k < 4320) or (not late and i in (0, 2)):
            continue
        joint = p["sides"]["joint"]
        sides = {"with":[joint[0]+.1, joint[1]], "without":joint,
                 "matched":p["sides"]["matched"], "zero":p["sides"]["zero"]}
        b = p["bands"]["joint"]
        forecasts.append(dict(step=k, start=clock["slot_end"], end=clock["horizon_end"],
                              bands={"with":b, "without":b}, sides=sides))
        if k in labels["missing"]:
            absent.append(k)
            continue
        y = labels["base"][str(k)]["without"]["actual_bps"]
        scores = {}
        for key, dist in sides.items():
            scores[key] = dict(midquote_fit._side(y, dist), voted=bool(y and dist[0]))
            if key in late_factor.BANDS:
                scores[key]["aci"] = None if not b else {q:lo <= y <= hi for q,(lo,hi) in b.items()}
        actual.append(dict(step=k, y=y, scores=scores))
    return forecasts, actual, absent


def sample(tmp, schema="HIST-19", size=9, mutate=None):
    source, price = [Path(tmp).resolve()/name for name in ("main", "price")]
    for path in (source,price):
        path.mkdir(mode=0o700)
    plan = digest(b"protocol")
    origin = head = write(source, "origin", dict(pin=plan, empty=True, day_credit=0))
    book = late_state.Prices(price, plan)
    rows, months = [], {}
    late = schema == "HIST-18"
    for i,d in enumerate(DAYS):
        base = version = cutoff = None
        if d == D:
            cutoff = DAYS[0]
            version = digest(canonical({}))
            base = write(source, d+".base", dict(models={}, version=version, parent=None,
                         first_use=d, through=cutoff, embargo=DAYS[-2]))
        raw, points, labels, graded = price_day(d, size if d == D else 0)
        forecasts, actual, absent = candidate(raw, points, labels, late)
        intake = write(source, d+".intake", dict(previous=head, day=d, day_credit=0))
        issue = dict(day=d, previous=head, cutoff=cutoff, intake=intake, forecasts=forecasts,
                     model=dict(active=d == D), x=1., version=version, base=base, orders=False,
                     eligible=False, day_credit=0)
        issue["base_issue"] = digest(canonical(points))
        out = dict(day=d, actual=actual, missing=absent, training=digest(b"training"),
                   baseline=digest(canonical(graded)), quote_sha=digest(b"test") if raw else None)
        if mutate and d == D:
            mutate(issue, out, graded)
        ip = write(source, d+".issue", issue)
        book.issue(d, ip, version, raw, points)
        op = write(source, d+".outcome", dict(out, issue=ip))
        anchor = 4320 if late else 384
        row = dict(day=d, cutoff=cutoff, issue=ip, outcome=op, regular=True,
                   issued=len(forecasts), missing=len(absent), base_issued=len(points), base_n=graded["n"],
                   all=late_factor.total(actual),
                   six=late_factor.total([a for a in actual if (a["step"]-anchor)%72 == 0]),
                   eligible=False, day_credit=0, base_refit=d == D, slope=.1 if d == D else None)
        head = write(source, d+".close", row)
        book.close(d, head, labels, graded)
        rows.append(dict(row, receipt=head))
        if d in (DAYS[1], D):
            summary = dict(sessions=len(rows), opportunities=len(rows)*(13 if late else 177),
                           flow=0, centered=0, issued=row["issued"], missing=row["missing"],
                           base_issued=row["base_issued"], base_n=row["base_n"])
            months[d[:7]] = write(source, d[:7]+".month",
                                  dict(month=d[:7], head=head, rows=rows, summary=summary))
            rows = []
    run = dict(schema=schema, origin=origin, head=head, months=months, pin=plan, day_credit=0,
               independent=False, eligible=False, orders=False, production_changed=False,
               all=dict(sessions=3, base_issued=size, base_n=graded["n"]))
    pin = write(source, "summary", run)
    book.finish(run)
    return dict(source=source, price_root=price, market=DAYS, schema=schema,
                report_pin=pin, price_pin=digest((price/"summary.json").read_bytes()))


def rebind_price(ref, mutate):
    p = ref["price_root"]
    ip = replace(p, D+".issue", mutate)
    cp = replace(p, D+".close", lambda c: c.update(issue=ip))

    def new_index(index):
        index["days"][-1] = [D, ip, cp]
        index["head"] = cp
    ref["price_pin"] = replace(p, "summary", new_index)


class PairedProjection(TestCase):
    def test_tail_and_flow_on_fixed_grid(self):
        for schema, size, expected in (("HIST-18", 177, (13, 5)), ("HIST-18", 169, (2, 1)),
                                       ("HIST-19", 9, (4, 1)), ("HIST-19", 2, (0, 0))):
            with self.subTest(schema=schema, n=size), TemporaryDirectory() as tmp:
                args = sample(tmp, schema, size)
                rows = list(verified_days(**args))
                self.assertEqual([r[0]["day"] for r in rows], DAYS)
                row, issue, out, grade = rows[-1]
                self.assertEqual((row["all"]["n"], row["six"]["n"]), expected)
                self.assertEqual(len(issue["forecasts"]), len(out["actual"])+len(out["missing"]))
                self.assertEqual(grade["n"], size if size == 177 else max(0, size-3))

    def test_changed_candidate_or_grade_even_after_resealing(self):
        for edit in (lambda a,b,c: a.update(previous="0"*64),
                     lambda a,b,c: a.update(eligible=True),
                     lambda a,b,c: a["forecasts"][0].update(start=D+"T10:04:00-05:00"),
                     lambda a,b,c: a["forecasts"][0]["sides"].update(zero=[0, 4.]),
                     lambda a,b,c: a["forecasts"].reverse(),
                     lambda a,b,c: b["actual"][0].update(y=10.),
                     lambda a,b,c: b["actual"][0]["scores"]["with"].update(hit=True),
                     lambda a,b,c: b.update(missing=[]),
                     lambda a,b,c: b.update(quote_sha=None),
                     lambda a,b,c: a.update(base_issue="not-a-pin"),
                     lambda a,b,c: b.update(baseline=None),
                     lambda a,b,c: c["side"]["current"].update(log_sum=0.),
                     lambda a,b,c: c["bands"]["joint"].update(n=0)):
            with self.subTest(line=edit.__code__.co_firstlineno), TemporaryDirectory() as tmp:
                args = sample(tmp, mutate=edit)
                with self.assertRaises(ValueError):
                    list(verified_days(**args))

    def test_missing_or_shifted_price_after_resealing(self):
        for edit in (lambda p: p.update(bound_issue="1"*64),
                     lambda p: p.update(previous="0"*64),
                     lambda p: p["rows"][0].__setitem__(1, D+"T10:02:00-05:00"),
                     lambda p: p["rows"][0].__setitem__(2, D+"T10:07:00-04:00"),
                     lambda p: p["rows"][0].__setitem__(0, 408),
                     lambda p: p["rows"][0].__setitem__(3, [True, 2.]),
                     lambda p: p["rows"].pop()):
            with self.subTest(line=edit.__code__.co_firstlineno), TemporaryDirectory() as tmp:
                args = sample(tmp)
                rebind_price(args, edit)
                with self.assertRaises(ValueError):
                    list(verified_days(**args))

    def test_rebound_anchors_do_not_hide_month_or_label_conflicts(self):
        for key in ("slots", "label", "hole"):
            with self.subTest(key=key), TemporaryDirectory() as tmp:
                args = sample(tmp)
                src, p = args["source"], args["price_root"]
                if key == "slots":
                    m = D[:7]
                    mp = replace(src, m+".month", lambda rec: rec["summary"].update(opportunities=13))
                    pin = replace(src, "summary", lambda rec: rec["months"].update({m:mp}))
                    args["report_pin"] = pin
                    args["price_pin"] = replace(p, "summary", lambda rec: rec.update(history=pin))
                else:
                    def alter(rec):
                        if key == "label":
                            rec["actual_bps"][1] = 7.
                        else:
                            rec["actual_bps"][0], rec["actual_bps"][-1] = None, -1.
                            rec["missing"] = [384] + rec["missing"][:-1]

                    cp = replace(p, D+".close", alter)

                    def anchor(rec):
                        rec["days"][-1][2] = rec["head"] = cp
                    args["price_pin"] = replace(p, "summary", anchor)
                with self.assertRaises(ValueError):
                    list(verified_days(**args))

    def test_day_chain_and_final_totals(self):
        with TemporaryDirectory() as tmp:
            args = sample(tmp)
            for change in (dict(report_pin=None), dict(price_pin=None), dict(schema="HIST-18"),
                           dict(market=DAYS[:-1]), dict(market=DAYS[::-1]), dict(market=["../path"])):
                with self.assertRaises(ValueError):
                    list(verified_days(**dict(args, **change)))
            p = args["price_root"]
            args["price_pin"] = replace(p, "summary", lambda s: s.update(missing=17))
            with self.assertRaisesRegex(ValueError, "PAIR_TOTALS"):
                list(verified_days(**args))
            (p/(D+".close.json")).unlink()
            with self.assertRaisesRegex(ValueError, "PAIR_INVALID"):
                list(verified_days(**args))
