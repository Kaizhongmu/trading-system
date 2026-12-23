"""S87. Synthetic-only phase, embargo, lag, full restore and anti-relabel checks."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from trading_system import preopen_replay as pre
from trading_system.core import canonical, decode, digest
from trading_system.shadow_exchange import private_read


def _features(i):
    return {} if i < 23 else {k:float(((i+7)*(j+3))%23-11) for j,k in enumerate("ABCD")}


def _walk(save, stop=None, changed=None):
    days = pre.pool._dates()
    refs = {d:digest(d.encode()) for d in days}
    plan = dict(schema="HIST-26",registered_at="2026-08-28T10:00:00-04:00",method=pre.METHOD,
                hypothesis="a"*64,parent="b"*64,scope=pre._pin(refs),summary="c"*64,
                time="d"*64,dates=pre._pin(days),settings=pre._settings(),**pre.LIMITS)
    study = pre._Study(plan,days,save)
    for i,day in enumerate(days[:stop]):
        x = _features(i)
        study.issue(day,days[i-2] if i>=2 else None,"e"*64,{s:.1 for s in x})
        if i==changed:
            x["A"] += 200
        study.close(day,"f"*64,x,refs[day])
    return study


class PreopenReplay(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = TemporaryDirectory()
        cls.root = Path(cls.temp.name).resolve()
        save, finish = pre.replay_session._pinned(cls.root,False)
        cls.study = _walk(save)
        cls.summary = cls.study.finish()
        finish()
        cls.days = cls.study.dates

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def test_s87_first_close_eviction_and_calendar_lag(self):
        s = self.study
        self.assertEqual(s.fits,331)
        self.assertEqual(list(s.models),s.dates[-82:])
        for mode,lag in pre.LAGS.items():
            first = 23+60+lag
            self.assertTrue(all(r["modes"][mode] is None for r in s.rows[:first]))
            for i in (first,first+1,first+60,len(s.rows)-1):
                r = s.rows[i]["modes"][mode]
                self.assertEqual(r["through"],s.dates[i-lag])
                self.assertEqual(r["version"],s.rows[i-lag]["updated"])
            self.assertEqual(list(s.pending[mode]),s.dates[-lag:])
            self.assertEqual(self.summary["results"][mode]["days"],len(s.dates)-first)
            aci = first+119+lag
            self.assertEqual(s.rows[aci-1]["modes"][mode]["aci"]["n"],0)
            self.assertEqual(s.rows[aci]["modes"][mode]["aci"]["n"],4)
        self.assertEqual(self.summary["family"]["registered"],8)

    def test_todays_move_never_revises_issued_point(self):
        saves = {}
        def save(k,v):
            saves[k] = v
            return pre._pin(v)
        _walk(save,stop=208,changed=205)
        def get(i):
            name = self.days[i]+".issue.json"
            return decode(private_read(self.root/name)),saves[name]
        a,b = get(205)
        self.assertEqual(a,b)
        a,b = get(206)
        self.assertNotEqual(a["feature"],b["feature"])
        for mode in pre.LAGS:
            self.assertEqual(a["modes"][mode]["model"],b["modes"][mode]["model"])
        a,b = get(207)
        self.assertNotEqual(a["modes"]["recent"]["model"],b["modes"]["recent"]["model"])
        self.assertEqual(a["modes"]["delay"]["model"],b["modes"]["delay"]["model"])

    def test_reader_replays_all_results(self):
        summary,rows = pre.read_results(self.root,pre._pin(self.summary))
        self.assertEqual(rows,self.study.rows)
        self.assertEqual(pre._pin(summary),pre._pin(self.summary))
        self.assertEqual(self.summary["results"]["delay"]["n"],996)

    def test_rekeyed_terminal_is_not_evidence(self):
        path, report = self.root/"state.json", self.root/"summary.json"
        raw, orig = private_read(path), private_read(report)
        for field in ("model","matured","queue","eligible"):
            with self.subTest(field=field):
                state, summary = decode(raw),decode(orig)
                if field=="model":
                    state[field]["slope"]["signal"] = .23451
                elif field=="matured":
                    state[field]["delay"]["A"]["errors"][-1] += 1
                elif field=="queue":
                    state[field]["recent"].pop(self.days[-1])
                else:
                    state[field] = 0
                summary["state"] = pre._pin(state)
                try:
                    path.write_bytes(canonical(state))
                    report.write_bytes(canonical(summary))
                    with self.assertRaises(ValueError):
                        pre.read_results(self.root,pre._pin(summary))
                finally:
                    path.write_bytes(raw)
                    report.write_bytes(orig)

    def test_replaced_issue_and_grade(self):
        for suffix in ("issue","close"):
            filename = self.root/(self.days[166]+"."+suffix+".json")
            raw = private_read(filename)
            try:
                d = decode(raw)
                if suffix=="issue":
                    d["modes"]["delay"]["model"]["through"] = self.days[166]
                else:
                    d["modes"]["recent"]["side"]["signal"]["votes"] = 99
                filename.write_bytes(canonical(d))
                with self.assertRaises(ValueError):
                    pre.read_results(self.root,pre._pin(self.summary))
            finally:
                filename.write_bytes(raw)

    def test_wrong_lag_or_member_set_stops(self):
        s = _walk(lambda k,v:pre._pin(v),stop=80)
        with self.assertRaises(ValueError):
            s.issue(s.dates[80],s.dates[79],"a"*64,_features(80))
        with self.assertRaises(ValueError):
            s.issue(s.dates[80],s.dates[78],"a"*64,dict.fromkeys("DEFG",1.))
        with self.assertRaises(ValueError):
            s.close(s.dates[80],"a"*64,_features(80),"b"*64)
