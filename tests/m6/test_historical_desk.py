"""Structural, deliberately non-market fixtures for the anonymous local desk."""
from html import escape
from unittest import TestCase

from desktop import replay_projection as page, refresh_release
from trading_system.core import canonical, digest


def score():
    hit = {"80":dict(hits=0),"90":dict(hits=1)}
    return dict(day="2024-03-11",model="b"*64,model_through="2024-03-07",role="stress",
                train_days=60,refit=True,paired=1,scale_version=None,active=False,source_gap=None,
                meeting=True,issued=3,missing=1,risk_issued=2,grades=[dict(lead=2,delta=1.)],
                eligible=False,day_credit=0,routes={"PAIRED":1,"WITHOUT_ONLY":2},
                daily=dict(n=2,calibrated=1,delta={"zero":1.,"matched_zero":2.,"old":0.},
                           intervals={"absolute":hit,"scaled_at_issue":hit},
                           sides=dict(model=dict(hits=1,votes=1,abs_sum=4.,log_score=-1.),
                                      zero=dict(abs_sum=5.))))


def template(**extra):
    row = dict(schema="HIST-03",day_credit=0,eligible=False)
    row.update(extra)
    raw = canonical(row)
    return b'<template id="replay-data">'+escape(raw.decode()).encode()+b"</template>",digest(raw)


class HistoricalDesk(TestCase):
    def test_boundary_and_advance_counts_split(self):
        x = score()
        x["grades"].extend([dict(lead=0,delta=-3.),dict(lead=4,delta=1.)])
        x["risk_issued"] = 3
        r = page._calendar_row(x)
        self.assertEqual((r["advance_n"],r["boundary_n"],r["n"]),(2,1,3))
        self.assertEqual((r["advance_gain"],r["boundary_gain"],r["gain"]),(1.,-3.,-1/3))

    def test_nonmeeting_and_missing_do_not_imply_zero(self):
        r = page._calendar_row(dict(score(),meeting=False,grades=[]))
        self.assertEqual(r["n"],0)
        self.assertIsNone(r["gain"])
        self.assertIsNone(r["boundary_gain"])
        with self.assertRaisesRegex(ValueError,"DESK_SCHEDULE_VALUE"):
            page._calendar_row(dict(score(),meeting=False))

    def test_reject_extra_leads_or_non_numeric_delta(self):
        for marks in ([dict(lead=2,delta=0.)]*3,[dict(lead=1,delta=0.)],
                      [dict(lead=False,delta=1.)],[dict(lead=2,delta=float("nan"))]):
            with self.assertRaisesRegex(ValueError,"DESK_"):
                page._calendar_row(dict(score(),risk_issued=4,grades=marks))

    def test_grades_are_never_anonymous_payload(self):
        x = dict(score(),locator="INTERNAL",raw="INTERNAL")
        x["grades"][0]["sides"] = "INTERNAL"
        p = page._earlier_row(x)
        self.assertNotIn(b"INTERNAL",canonical(p))
        self.assertEqual(len(p["model"]),12)
        self.assertEqual((p["risk"]["n"],p["risk"]["band_n"],p["paired"]),(2,1,1))
        self.assertEqual((p["risk"]["gain_zero"],p["risk"]["gain_same"]),(1.,2.))

    def test_out_of_bounds_hits_and_unavailable_scores(self):
        for key,bad in (("votes",3),("hits",2),("abs_sum",-1.),("log_score",float("inf"))):
            x = score()
            x["daily"]["sides"]["model"][key] = bad
            with self.assertRaisesRegex(ValueError,"DESK_EARLY_SCOPE"):
                page._earlier_row(x)

    def test_more_missing_in_subset_than_entire_day(self):
        for wrong in (dict(risk_issued=3),dict(risk_issued=2,grades=[]),dict(source_gap="NO_ARCHIVE")):
            with self.assertRaisesRegex(ValueError,"DESK_EARLY_SCOPE"):
                page._earlier_row(dict(score(),**wrong))

    def test_gap_kept_without_marks(self):
        x = dict(score(),issued=0,missing=0,risk_issued=0,grades=[],routes={},paired=0,daily=None,
                 source_gap="NO_ARCHIVE")
        p = page._earlier_row(x)
        self.assertEqual(p["source_gap"],"NO_ARCHIVE")
        self.assertIsNone(p["log_score"])
        self.assertIsNone(p["risk"]["gain_same"])
        self.assertEqual(p["votes"],0)
        with self.assertRaisesRegex(ValueError,"RISK_DAY"):
            page._earlier_row(dict(x,day_credit=1))

    def test_snapshot_requires_exact_single_parent(self):
        raw, pin = template(risk=[],label="<header>")
        self.assertEqual(page._snapshot(raw,pin,has_risk=True)["label"],"<header>")
        for payload, proof in ((raw+raw,pin),(raw,"d"*64),template(),template(risk=[],eligible=True),
                               template(risk=[],day_credit=1)):
            with self.assertRaisesRegex(ValueError,"REPLAY_TEMPLATE|RISK_BASE"):
                page._snapshot(payload,proof,has_risk=True)
        with self.assertRaisesRegex(ValueError,"RISK_BASE"):
            page._snapshot(raw,pin)

    def test_cannot_stack_a_second_extension_or_cross_lanes(self):
        raw, pin = template(risk=[],schedule=[])
        manifest = dict(schema="HIST-03",day_credit=0,projection_sha256=pin)
        with self.assertRaisesRegex(ValueError,"DESK_DUPLICATE"):
            page.historical_overlay(raw, manifest, None, None)
        for options in ({},{"template":(),"replay":()},{"template":(),"risk":(None,)*5}):
            with self.assertRaisesRegex(ValueError,"HISTORICAL_INPUTS"):
                refresh_release.create_release(None,None,None,historical=((None,)*4,(None,)*4,None),**options)
