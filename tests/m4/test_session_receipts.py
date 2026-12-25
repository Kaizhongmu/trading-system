"""Calendar and refusal checks use isolated arithmetic fixtures only."""
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from desktop import session_receipts as sr
from trading_system import slots
from trading_system.core import canonical, decode, digest, instant

NOW = "2025-07-04T13:00:00-04:00"
ASOF = "2025-07-04T12:00:00-04:00"
STAMP = "2025-07-04T11:00:00-04:00"
ARRIVAL = "2025-07-03T16:00:00-04:00"
UNTIL = "2025-07-05T12:00:00-04:00"
NAMES = list("ABCD")


def fixture():
    prior = dict(date="2025-07-02",affected=4,volume_only=1,fields=["trade_count","volume"])
    dates = sr._interval(prior["date"], ASOF, "2025-07-03")
    days = []
    for i, session in enumerate(dates):
        n = len(slots.slot_schedule(session, slot_minutes=2, as_of=ASOF))
        days.append(dict(date=session["session_date"],type=sr._kind(session),slots=n,expected=4*n,
                         withheld=0,missing=4*n,issued=0,close_witness=i==0))
    summary = dict(as_of=ASOF,latest_received=ARRIVAL,target="2025-07-03",received=6,expected=6,
                   directory="unknown",prior_revision=prior,days=days,credit=0)
    runtime = dict(as_of=STAMP,mode="shadow",effective_sessions=0,companies={
        s:dict(forecast=None,adjusted=False,daily=[dict(date=summary["target"])],
               observed_at=ARRIVAL) for s in NAMES})
    return summary, runtime, dates


class ReceiptSummary(TestCase):
    def test_early_and_holiday(self):
        summary,runtime,_ = fixture()
        sr.verify_summary(summary,runtime,NOW)
        self.assertEqual([x["slots"] for x in summary["days"]],[192,192,102,0])
        self.assertEqual([x["type"] for x in summary["days"]],["regular","regular","early","closed"])
        for i, changes in [(0,dict(close_witness=1)),(0,dict(close_witness=False)),(1,dict(close_witness=True)),
                           (2,dict(withheld=False)),(2,dict(issued=1)),(2,dict(issued=False)),(3,dict(expected=False)),
                           (3,dict(slots=1)),(2,dict(type="regular")),(2,dict(expected=1,missing=1))]:
            copy = deepcopy(summary)
            copy["days"][i].update(changes)
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                sr.verify_summary(copy,runtime,NOW)

    def test_complete_date_order_and_time(self):
        summary,runtime,_ = fixture()
        rows = summary["days"]
        for days in (rows[:-1],rows[1:],rows[:2]+rows[1:],rows[::-1],[*rows[:1],*rows[2:]]):
            with self.assertRaises(ValueError):
                sr.verify_summary(dict(summary,days=days),runtime,NOW)
        for changes in (dict(as_of="2025-07-04T13:00:00.000001-04:00"),dict(target="2025-07-02"),
                        dict(as_of="2025-07-03T12:59:59.999999-04:00"),
                        dict(latest_received="2025-07-04T11:00:00.000001-04:00"),
                        dict(latest_received="2025-07-03T12:59:59.999999-04:00"),
                        dict(latest_received="2025-07-03T15:59:59.999999-04:00"),
                        dict(credit=False),dict(credit=1),dict(received=5),dict(directory="clean")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                sr.verify_summary(dict(summary,**changes),runtime,NOW)
        with self.assertRaises(ValueError):
            sr._interval("2025-07-04",NOW,"2025-07-03")

    def test_revision_never_inferred_from_small_projection(self):
        summary,runtime,_ = fixture()
        rev = summary["prior_revision"]
        for changes in (dict(affected=3),dict(affected=4.0),dict(volume_only=True),dict(fields=["other"]),
                        dict(fields=["trade_count"]),dict(fields=["volume","volume"]),
                        dict(fields=["volume","trade_count"]),dict(volume_only=4),dict(fields=["volume"])):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                sr.verify_summary(dict(summary,prior_revision=dict(rev,**changes)),runtime,NOW)
        rev.update(fields=["volume"],volume_only=4)
        sr.verify_summary(summary,runtime,NOW)

    def test_company_mismatch_or_signal_stops(self):
        summary,runtime,_ = fixture()
        for change in (dict(effective_sessions=False),dict(mode="live"),dict(companies={})):
            with self.assertRaises(ValueError):
                sr.verify_summary(summary,dict(runtime,**change),NOW)
        for changes in (dict(forecast={}),dict(adjusted=0),dict(daily=[]),dict(daily=[dict(date="2025-07-02")]),
                        dict(observed_at="2025-07-03T15:59:59.999999-04:00"),
                        dict(observed_at="2025-07-03T16:00:00.000001-04:00")):
            r = deepcopy(runtime)
            r["companies"]["A"].update(changes)
            with self.assertRaises(ValueError):
                sr.verify_summary(summary,r,NOW)

    def test_no_same_count_switch_at_first_close(self):
        _,_,dates = fixture()
        day = dates[0]
        grid = slots.slot_schedule(day,slot_minutes=2,as_of=ASOF)
        all_pairs = [(s,t) for s in NAMES for t in grid]
        status = dict(session=day["session_date"],unexpected=[],missing=all_pairs[1:],withheld=all_pairs[:1],
                      counts={"predictions.forecast":1},expected_count=len(all_pairs))
        journal = SimpleNamespace(reconcile=lambda d,p:status)
        row = sr._classify(day,grid,NAMES,journal,decode(canonical(status)))
        self.assertEqual(row["withheld"],1)
        with self.assertRaisesRegex(ValueError,"RECEIPT_OPENING_GRID"):
            sr._classify(day,grid,NAMES,journal,dict(status,withheld=all_pairs[1:2]))
        status["counts"]["predictions.forecast"] += 1
        with self.assertRaisesRegex(ValueError,"RECEIPT_JOURNAL"):
            sr._classify(day,grid,NAMES,journal)
        with self.assertRaisesRegex(ValueError,"RECEIPT_OPENING_DATE"):
            sr._classify(dates[-1],(),NAMES,journal,status)


class Refusals(TestCase):
    def setUp(self):
        self.scope = fixture()[2]
        day = self.scope[1]
        self.slot = slots.slot_schedule(day,slot_minutes=2,as_of=ASOF)[0]
        self.packet = dict(envelope=dict(run_id="sample",message_type="predictions.forecast",
                            versions=dict(data="p"),as_of=self.slot,is_shadow=True,is_backfill=False,
                            status="NO_PREDICTION"),
                           payload=dict(kind="NO_PREDICTION",slot_minutes=2,observed_at=self.slot,
                               target_session=day["session_date"],slot_end=self.slot,instrument_id="A",
                               reason_codes=["no_data"]))
        self.view = dict(envelope=dict(run_id="sample",message_type="communicate.view",as_of=self.slot),payload={})

    def read(self,*rows):
        @contextmanager
        def testing():
            yield SimpleNamespace(execute=lambda query:[(canonical(p),) for p in rows])
        return sr._stops(SimpleNamespace(_open=testing),NAMES,self.scope)

    def test_only_original_explicit_refusals(self):
        packets, views = self.read(self.packet,self.view)
        self.assertEqual(packets[self.slot], {"A":self.packet})
        self.assertEqual(views,{"sample":self.slot})
        for field,changes in (("envelope",dict(status="READY")),("payload",dict(kind="SIGNAL")),
                              ("envelope",dict(is_backfill=True)),("envelope",dict(is_shadow=1)),
                              ("payload",dict(instrument_id="E")),("payload",dict(slot_minutes=1)),
                              ("payload",dict(target_session="2025-07-01")),
                              ("payload",dict(observed_at=NOW))):
            row = deepcopy(self.packet)
            row[field].update(changes)
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError,"RECEIPT_STOP"):
                self.read(row)
        for r in (self.packet, self.view):
            with self.assertRaisesRegex(ValueError,"RECEIPT_DUPLICATE"):
                self.read(r,r)

    def test_no_hidden_gap_or_swap(self):
        packets, views = self.read(self.packet,self.view)
        def align(**changes):
            row = dict(status="STOPPED",run="sample",at=self.slot,posted=self.slot,codes=dict(no_data=1))
            sr._align(dict(row,**changes),packets[self.slot],views,["A"],"p")
        align()
        for change in (dict(status="SPACE_GUARD"),dict(run="another"),dict(posted=NOW),
                       dict(codes=dict(no_data=True)),dict(at=NOW)):
            with self.assertRaises(ValueError):
                align(**change)


class ReceiptBinding(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.file = self.root/"verified.json"
        summary,runtime,_ = fixture()
        fresh = dict(basis=dict(title="study-1"),runtime=runtime)
        self.envelope = dict(schema=sr.VERSION,update="a"*64,journal="b"*64,clock="c"*64,
                             terminal="d"*64,book=dict(count=1,head="e"*64),summary=summary,
                             projection=digest(canonical(fresh)),review=fresh)
        old = deepcopy(fresh)
        old["runtime"]["as_of"] = ARRIVAL
        self.original = canonical(old)
        self.assets = {"/research.json": self.original}
        self.valid = (instant(ARRIVAL),instant(UNTIL))

    def bind(self,alt=None,ref=None):
        raw = canonical(alt or self.envelope)
        self.file.write_bytes(raw)
        self.file.chmod(0o600)
        with patch.object(sr,"timestamp",return_value=NOW):
            sr.bind(self.assets,self.valid,self.root/"cfg.json",
                    ref or [self.file.name,digest(raw)],"c"*64)

    def test_runtime_and_projection_only(self):
        self.bind()
        self.assertEqual(self.assets,{"/research.json":canonical(self.envelope["review"]),
                                      "/sessions.json":canonical(self.envelope["summary"])})

    def test_pinned_request_cannot_escape_or_overwrite(self):
        path = self.root/"local"
        path.mkdir(mode=0o700)
        request = path/"in.json"
        data = dict(update="update.json",book="a",seals="b",clock="c",update_pin="p",
                    anchor={},prior={},registration={},registration_plan="plan",gap={},origin="x",terminal="z")
        def prepare(**overrides):
            request.write_bytes(canonical(dict(data,**overrides)))
            request.chmod(0o600)
            return digest(request.read_bytes())
        with patch.object(sr,"build",return_value=self.envelope) as builder:
            pin = prepare()
            with self.assertRaises(ValueError):
                sr.export(request,"0"*64,"out.json")
            with self.assertRaises(ValueError):
                sr.export(request,pin,"../out.json")
            with self.assertRaises(ValueError):
                sr.export(request,prepare(book="../x"),"out.json")
            builder.assert_not_called()
            pin = prepare()
            result = sr.export(request,pin,"out.json")
            self.assertEqual(result,digest(canonical(self.envelope)))
            self.assertEqual(builder.call_args.kwargs["update"],self.root/"update.json")
            with self.assertRaises(FileExistsError):
                sr.export(request,pin,"out.json")
            self.assertEqual(sr.private_read(path/"out.json",result),canonical(self.envelope))

    def test_no_cross_version_or_untrusted_metadata(self):
        for field, value in (("schema","x"),("clock","a"*64),("projection","a"*64),
                             ("book",dict(count=True,head="e"*64)),("extra",None)):
            with self.assertRaises(ValueError):
                self.bind(dict(self.envelope,**{field:value}))
        for ref in (["../verified.json","c"*64], ["verified.json","X"], "string"):
            with self.assertRaises(ValueError):
                self.bind(ref=ref)
        with self.assertRaises((OSError,ValueError)):
            self.bind(ref=["verified.json","7"*64])
        for change in ("basis","swap"):
            other = deepcopy(self.envelope)
            if change=="basis":
                other["review"]["basis"]["title"] = "study-2"
            else:
                m = other["review"]["runtime"]["companies"]
                m["E"] = m.pop("A")
            other["projection"] = digest(canonical(other["review"]))
            with self.assertRaisesRegex(ValueError,"RECEIPT_BASIS"):
                self.bind(other)
        self.valid = (instant(ARRIVAL),instant(NOW))
        with self.assertRaisesRegex(ValueError,"RECEIPT_EXPIRY"):
            self.bind()
        self.assertEqual(self.assets,{"/research.json":self.original})


class BookScope(TestCase):
    def test_frozen_and_gap_prefix(self):
        pre = dict(codes=NAMES,entries=dict.fromkeys(NAMES),target="2025-07-02",
                   as_of="2025-07-02T03:00:00-04:00",finished_at="2025-07-02T04:00:00-04:00",
                   open_at="2025-07-02T09:30:00-04:00")
        out = dict(target=pre["target"],entries=dict.fromkeys(NAMES),as_of=STAMP,finished_at=ASOF)
        rows = [dict(seq=1,kind="registration"),
                dict(seq=2,kind="daily_anchor",data=dict(day_credit=0,frozen=pre,plan_pin="p",
                    frozen_sha256=digest(canonical(pre)))),
                dict(seq=3,kind="daily_gap",data=dict(day_credit=0,freeze_ref="x",mature_keys=[],outcome=out))]
        before = dict(anchor=dict(count=2,head="x"),synced_at=pre["finished_at"],in_time=True)
        after = dict(anchor=dict(count=3,head="y"),synced_at=ASOF,in_time=True)

        def verify(seals,*,confirmation,book):
            return rows[confirmation["anchor"]["count"]-1]

        def check_scope():
            with patch("trading_system.live_book.read",return_value=rows), \
                 patch("trading_system.forward_session.verified_seal",side_effect=verify), \
                 patch("desktop.forward_projection._draft",return_value=(dict(first_day="2025-07-02"),set(NAMES))):
                return sr._book_scope(None,None,None,before,after,dict(finished_at=ARRIVAL))
        self.assertEqual(check_scope(),(pre,out,"p"))
        for obj,mutation in ((before,dict(synced_at=pre["open_at"])),(after,dict(in_time=1)),
                             (rows[1]["data"],dict(day_credit=False)), (rows[2]["data"],dict(freeze_ref="z")),
                             (rows[2]["data"],dict(mature_keys=["x"])),(pre,dict(as_of=NOW))):
            with patch.dict(obj,mutation), self.assertRaises(ValueError):
                check_scope()
        rows.append(dict(kind="close_receipt",data=dict(audit=dict(target_session=pre["target"]))))
        with self.assertRaisesRegex(ValueError,"RECEIPT_HAS_CLOSE"):
            check_scope()
