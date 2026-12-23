"""Anonymous synthetic timestamps, no publisher copies or traded securities."""
from copy import deepcopy
from datetime import datetime
from unittest import TestCase

from trading_system import replay_clock, replay_observations as run
from trading_system.core import canonical


def reprint(clock):
    date = datetime.fromisoformat("2025-01-16T"+clock)
    return date.strftime("%Y%m%d%H%M%S")


def calendar():
    stamp = "2026-02-01T00:00:00Z"
    return replay_clock.schedule("2025-01-02","2025-02-13",as_of=stamp,
                                 calendar_available_at=stamp,cycle_anchor="2025-01-01")


def event(rows):
    ds = [x["session"]["session_date"] for x in rows]
    i = ds.index("2025-01-16")
    return dict(label=2,index=4,day=ds[i],window=ds[i+1:i+12],
                publisher_minute_label=replay_clock.et(ds[i],"16:15"),
                observed=replay_clock.et(ds[i],"17:01"),reprint=reprint("21:45"),
                calendar_cutoff=replay_clock.et(ds[i],"23:59"),
                primary_url="https://one.invalid/item",reprint_url="https://two.invalid/item",
                receipt=None,historical_edition=None,first_downloadable=None,eligible=False,
                official=False,press_time_historical_proof=False)


def close(label,day):
    return dict(day=day,phase="development",raw_on=-1.,intraday=3.,actual_bps=2.),"f"*64


class ObservationTiming(TestCase):
    def setUp(self):
        self.rows = calendar()
        self.item = event(self.rows)
        self.p = dict(schema="HIST-14A",selected=[self.item],production=False,orders=False,
                      official=False,approved_events=0,day_credit=0,archive_credit="fixture",
                      allowed_through=self.rows[-1]["session"]["session_date"])

    def test_same_phrase_different_entity_type(self):
        values = [dict(name="x",type="NUMBER"),dict(name="y",type="COMMON")]
        self.assertEqual(run.entity_audit(values,["x","y"]),
                         dict(numeric_strings_checked=2,tagged_numbers=1,tag_failures=["y"]))
        for args in (["x","x"],["z"],[]):
            with self.assertRaisesRegex(ValueError,"OBS_"):
                run.entity_audit(values,args)

    def test_first_observation_and_full_followup(self):
        called = []
        def reader(label,day):
            called.append(day)
            return close(label,day)
        out = run.execute(self.p,self.rows,reader)
        self.assertEqual(called,self.item["window"])
        self.assertEqual([r["age"] for r in out["labels"]],list(range(11)))
        self.assertTrue(out["labels"][0]["spans_pre_event"])
        self.assertEqual(sum(r["fully_following_close"] for r in out["labels"]),10)
        probes = [p for p in out["probes"] if p["visible"]]
        self.assertEqual(probes[0]["at"],self.item["calendar_cutoff"])
        self.assertTrue(any(p["stage"]=="cycle" for p in probes))
        self.assertTrue(all(not p["formal_count"] for p in probes))
        self.assertEqual(out["state"]["daily_labels"],0)

    def test_no_forward_substitution(self):
        def read_different(label,day):
            obj,pin = close(label,day)
            if day==self.item["window"][-1]:
                obj.update(raw_on=3.,actual_bps=6.)
            return obj,pin
        old = run.execute(self.p,self.rows,close)
        new = run.execute(self.p,self.rows,read_different)
        self.assertEqual(canonical(new["probes"]),canonical(old["probes"]))
        self.assertEqual(old["labels"][:-1],new["labels"][:-1])
        self.assertNotEqual(old["labels"][-1],new["labels"][-1])

    def test_lookup_is_not_called_on_bad_evidence(self):
        for patch in [dict(receipt="claimed"),dict(official=True),dict(eligible=True),
                      dict(historical_edition="confirmed"),dict(reprint_url=self.item["primary_url"]),
                      dict(observed="2025-01-17T00:01:00-05:00"),
                      dict(reprint=reprint("21:10")),dict(window=self.item["window"][1:])]:
            p = dict(self.p,selected=[dict(self.item,**patch)])
            with self.assertRaisesRegex(ValueError,"OBS_"):
                run.execute(p,self.rows,lambda *_:self.fail("early read"))

    def test_labels_missing_frozen_wrong_day_and_dividend(self):
        d = self.item["window"][0]
        sample,pin = close(0,d)
        reviewed = run.review_label(self.item,d,0,sample,pin,known_action=True)
        self.assertIsNone(reviewed["raw"])
        self.assertEqual(reviewed["gap"],"CORPORATE_ACTION")
        gap = run.review_label(self.item,d,0,dict(sample,intraday=None),pin)
        self.assertIsNone(gap["raw"])
        self.assertIsNone(gap["adjusted"])
        for patch in [dict(day="2023-01-02"),dict(phase="frozen"),dict(actual_bps=-2.),
                      dict(raw_on=float("inf")),dict(intraday=True)]:
            with self.assertRaisesRegex(ValueError,"OBS_"):
                run.review_label(self.item,d,0,dict(sample,**patch),pin)

    def test_no_duplicate_or_calendar_hole(self):
        with self.assertRaisesRegex(ValueError,"OBS_DUPLICATE"):
            run.execute(dict(self.p,selected=[self.item,deepcopy(self.item)]),self.rows,close)
        with self.assertRaisesRegex(ValueError,"OBS_SCOPE"):
            run.execute(self.p,self.rows[:4]+self.rows[5:],close)
