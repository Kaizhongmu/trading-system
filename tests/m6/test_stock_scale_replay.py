"""HIST-25 synthetic chronology, pairing and immutable replay boundaries."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import test_replay_beta as fixture
from trading_system import replay_beta as beta, stock_scale_replay as replay
from trading_system.core import canonical, decode, digest
from trading_system.shadow_exchange import store_new


def _save(path, data):
    return store_new(path, canonical(data))


def _window(days, i):
    return tuple((day,tuple((float(j+1),)*78 for j in range(4))) for day in days[i-21:i-1])


def _example(session, missing=False):
    rows,counts = beta._before(session,fixture.frame(session),fixture.estimates(),2)
    labels = [fixture.result(r, j-1.) for j,r in enumerate(rows)]
    if missing:
        labels[-1] = dict(member=3,slot_end=rows[-1]["slot_end"],reason="MISSING_SIX_MINUTES")
    scored,results = beta._after(rows,labels,2)
    return (dict(day=session["session_date"],rows=rows,counts=counts),
            dict(results=scored,counts=dict(counts,**results),primary=beta._metrics(scored)))


class StockScaleReplay(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.parent,self.child,self.minute,self.factors = [self.root/k for k in ("beta","out","minute","factors")]
        for path in (self.parent,self.child,self.minute,self.factors):
            path.mkdir(mode=0o700)
        self.sessions = fixture.times()[:100]
        self.days = [s["session_date"] for s in self.sessions]

    def test_real_parent_day_seals_both_forecasts_before_reading_labels(self):
        for i in (61,99):
            day = self.days[i]
            name,close = day+".forecast.json",day+".review.json"
            records = fixture.frame(self.sessions[i])
            details = dict(day=day,phase="development",through=self.days[i-2],version="v",fit_rows=12)
            original = _save(self.minute/name,dict(details,records=records))
            previous = "p" if i>61 else None
            forecast = _save(self.factors/name,dict(details,original_sha256=original,previous_review_sha256=previous))
            labels = [fixture.result(dict(member=r["member"],slot_end=r["slot_end"],model=r["mean_bps"],
                       sigma_bps=2,zero_sigma_bps=3),1.) for r in records if r["status"]=="issued"]
            verified = _save(self.minute/close,dict(details,results=labels,forecast_sha256=original))
            entries = [dict(review_sha256=previous) for _ in range(i-61)]
            entries.append(dict(details,forecast_sha256=forecast,source_review_sha256=verified))
            history = [tuple([float(4*j+k+1)]*78 for k in range(4)) for j in range(60)]
            history[-2] = (None,*history[-2][1:])
            events = []
            read = beta.private_read
            def watched(path,pin):
                if path==self.minute/close:
                    self.assertEqual(events,["forecast","issue"])
                    events.append("labels")
                return read(path,pin)
            def save(file,obj):
                events.append("forecast" if file==name else "review")
                return _save(self.parent/file,obj)
            class Observer:
                def issue(inner,d,market,window,pin):
                    self.assertEqual(events,["forecast"])
                    self.assertEqual((d,market),(day,2))
                    self.assertEqual(decode(read(self.parent/name,pin))["cutoff"],self.days[i-2])
                    self.assertIs(type(window),tuple)
                    self.assertEqual([x[0] for x in window],self.days[i-21:i-1])
                    for pair,tape in zip(window,history[-20:]):
                        self.assertIs(type(pair),tuple)
                        self.assertIs(type(pair[1]),tuple)
                        self.assertEqual(pair[1],tuple(None if x is None else tuple(x) for x in tape))
                    with self.assertRaises(TypeError):
                        window[0][1][1][0] = -1
                    events.append("issue")
                def close(inner,d,pin):
                    self.assertEqual((events,d),(["forecast","issue","labels","review"],day))
                    self.assertEqual(decode(read(self.parent/close,pin))["counts"]["paired"],3)
                    events.append("close")
            with patch.object(beta,"private_read",watched):
                beta._day(i,history,self.sessions,2,self.factors,self.minute,entries,"head",save,Observer())
            self.assertEqual(events,["forecast","issue","labels","review","close"])

    def test_no_observer_without_verification(self):
        for verify in (False,1,None):
            with self.assertRaisesRegex(ValueError,"BETA_OBSERVER_REQUIRES_VERIFIED_SOURCE"):
                beta.run(None,None,archive=None,factors=None,minute=None,output=None,
                         verify=verify,_observer=object())

    def test_bool_or_float_member_never_aliases_integer_key(self):
        session = self.sessions[61]
        model = replay.scale.fit(_window(self.days,61),2)
        base,closed = _example(session)
        held = replay._issue(model,base)
        for bad in (False,True,0.,1.,3.):
            i = int(bad)
            with self.subTest(value=bad):
                records = fixture.frame(session)
                records[56+i]["member"] = bad
                with self.assertRaisesRegex(ValueError,"BETA_FRAME"):
                    beta._before(session,records,fixture.estimates(),2)
                estimates = fixture.estimates()
                estimates[i]["member"] = bad
                with self.assertRaisesRegex(ValueError,"BETA_SCOPE"):
                    beta._before(session,fixture.frame(session),estimates,2)
                for key in ("results","rows"):
                    bad_close,bad_base = deepcopy(closed),deepcopy(base)
                    target = bad_close if key=="results" else bad_base
                    ix = next(j for j,r in enumerate(target[key]) if r["member"]==i)
                    target[key][ix]["member"] = bad
                    with self.assertRaisesRegex(ValueError,"BETA_MEMBER"):
                        beta._after(bad_base["rows"],bad_close["results"],2)
                    points = deepcopy(held)
                    if key=="rows":
                        points[ix]["member"] = bad
                        with self.assertRaises(ValueError):
                            replay._issue(model,bad_base)
                    with self.assertRaisesRegex(ValueError,"STOCK_MEMBER"):
                        replay._settle(points,bad_close)
        with self.assertRaisesRegex(ValueError,"BETA_SCOPE"):
            beta._before(session,fixture.frame(session),fixture.estimates(),2.)
        with self.assertRaisesRegex(ValueError,"BETA_MEMBER"):
            beta._after([], [dict(member=2.)],2)

    def test_pairing_gaps_and_same_risk_controls(self):
        model = replay.scale.fit(_window(self.days,61),2)
        base,close = _example(self.sessions[61],True)
        held = replay._issue(model,base)
        self.assertEqual(len(held),3)
        result = replay._settle(held,close)
        self.assertEqual((result["all"]["n"],result["fixed6"]["n"]),(2,2))
        self.assertNotEqual(result["all"]["side"]["base_zero"]["log_score"],
                            result["all"]["side"]["zero_native"]["log_score"])
        for key in ("model","zero_prediction","original_zero","market_beta"):
            bad = deepcopy(close)
            bad["primary"]["sides"][key]["log_score"] += .001
            with self.assertRaisesRegex(ValueError,"STOCK_BASE"):
                replay._settle(held,bad)
        for points in (held+held[:1],held[1:]):
            with self.assertRaises(ValueError):
                replay._settle(points,close)
        for results in (close["results"][::-1],close["results"][:1]*2,
                        [dict(close["results"][0],member=2),close["results"][1]]):
            with self.assertRaisesRegex(ValueError,"STOCK_PAIRS"):
                replay._settle(held,dict(close,results=results))
        for rows in (base["rows"][::-1],base["rows"][:1]*3,base["rows"][:-1]):
            with self.assertRaisesRegex(ValueError,"STOCK_KEYS"):
                replay._issue(model,dict(base,rows=rows))
        with self.assertRaisesRegex(ValueError,"STOCK_DATE"):
            replay._issue(model,dict(base,day=self.days[62]))
        for r in base["rows"]:
            r["reason"] = "NO_MARKET_FORECAST"
        base["counts"]["unmatched"] = 3
        self.assertEqual(replay._issue(model,base),[])
        self.assertEqual(replay._settle([],dict(results=[],counts=dict(paired=0,paired_missing=0))),
                         dict(all=None,fixed6=None))

    def test_guard_queue_cutoff_and_source_binding(self):
        save,_ = replay.replay_session._pinned(self.child,False)
        observer = replay._Risk(self.days,self.parent,self.child,"pin",save)
        window = _window(self.days,61)
        day = self.days[61]
        for wrong in (window[::-1],window[1:],_window(self.days,62)):
            with self.assertRaisesRegex(ValueError,"STOCK_PREFIX"):
                observer.issue(day,2,wrong,"missing")
        with self.assertRaisesRegex(ValueError,"STOCK_PENDING"):
            observer.close(day,"missing")
        with self.assertRaisesRegex(ValueError,"STOCK_INCOMPLETE"):
            observer.finish()
        base,close = _example(self.sessions[61])
        base.update(through=self.days[59],cutoff=self.days[59],version="v")
        path = self.parent/(day+".forecast.json")
        pin = _save(path,dict(base,through=self.days[60]))
        with self.assertRaisesRegex(ValueError,"STOCK_LAG"):
            observer.issue(day,2,window,pin)
        path.unlink()
        pin = _save(path,base)
        observer.issue(day,2,window,pin)
        with self.assertRaisesRegex(ValueError,"STOCK_PREFIX"):
            observer.issue(day,2,window,pin)
        with self.assertRaisesRegex(ValueError,"STOCK_PENDING"):
            observer.close(self.days[62],"none")
        wrong = _save(self.parent/(day+".review.json"),dict(close,day=day,forecast="other"))
        with self.assertRaisesRegex(ValueError,"STOCK_LINK"):
            observer.close(day,wrong)

    def test_all_days_restore_detects_replaced_forecast(self):
        # The parent reader is a synthetic witness here. The child writes, seals and
        # restores all 39 days with real calendar, score, family, and file checks.
        parent = dict(point_in_time=False,eligible=False,released=False,day_credit=0,
                      effective_sessions=0,frozen_evaluated=False,production_changed=False)
        events,rows = [],[]
        for i in range(61,100):
            day = self.days[i]
            base,close = _example(self.sessions[i],i%2==0)
            base.update(through=self.days[i-2],cutoff=self.days[i-2],version="v")
            pin = _save(self.parent/(day+".forecast.json"),base)
            review = _save(self.parent/(day+".review.json"),dict(close,day=day,forecast=pin))
            events.append((day,_window(self.days,i),pin,review))
            rows.append(dict(counts=close["counts"],primary=close["primary"],strict=None))
        parent["totals"] = beta._summary(rows)
        parent_pin = digest(canonical(parent))
        plan = self.root/"plan"
        source = dict(output=self.parent,archive=self.root/"unused",plan_path=self.root/"prior",
                      factors=self.factors,minute=self.minute)
        source["pin"] = _save(source["plan_path"],dict(created_at="2024-06-21T17:00:00Z",
                    development_pin="a"*64,archive_pin="b"*64,expected_start=self.days[61],expected_end=self.days[99]))
        protocol = dict(schema="HIST-25-v1",registered_at="2024-06-22T17:00:00Z",method=replay.METHOD,
                        protocol=source["pin"],parent=parent_pin,development="a"*64,archive="b"*64)
        args = dict(source=source,plan=plan,pin=_save(plan,protocol),output=self.child)
        plan.chmod(0o400)
        def feed(*,verify,_observer,**kwargs):
            self.assertIs(verify,True)
            self.assertEqual(source,kwargs)
            for day,history,pin,review in events:
                _observer.issue(day,2,history,pin)
                _observer.close(day,review)
            return parent
        with patch.object(beta,"run",feed):
            report = replay.run(**args)
            self.assertEqual(report["family"]["registered"],16)
            self.assertEqual(report["family"]["adjustment"],"BY")
            names = {g+"_"+k for g in ("all","fixed6") for k in
                     ("primary_base","primary_base_zero","primary_base_beta","primary_zero_native",
                      "primary_matched_zero","primary_matched_beta","fast_base","slow_base")}
            self.assertEqual(names,set(report["comparisons"]))
            self.assertTrue(all(r["alternative"]=="greater" for r in report["comparisons"].values()))
            self.assertEqual(report["reestimates"],39)
            self.assertEqual(report["active_days"],39)
            for k,v in replay.LIMITS.items():
                self.assertIs(report[k],v)
            options = dict(args,summary_pin=digest(canonical(report)),state_pin=report["state"])
            state = replay.restore(**options)
            self.assertEqual((state["as_of"],state["through"]),(self.days[99],self.days[97]))
            with patch.object(replay,"run",return_value=report):
                for key in ("summary_pin","state_pin"):
                    with self.assertRaisesRegex(ValueError,"STOCK_RESTORE"):
                        replay.restore(**dict(options,**{key:"0"*64}))
            path = self.child/(self.days[61]+".forecast.json")
            forged = decode(path.read_bytes())
            forged["model"]["members"]["0"]["variance"][0] *= 1.1
            path.write_bytes(canonical(forged))
            with self.assertRaisesRegex(ValueError,"INPUT_PIN"):
                replay.restore(**options)
