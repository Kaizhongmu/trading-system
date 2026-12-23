"""One synthetic Desk journal microbenchmark. No publication, feed or end-to-end latency.

Run separately with --mode baseline or --mode window. For identical --session and
--max-slots compare reports_sha256 and independent_sha256. The clock is a test
fixture. All SQLite files are created under a new disposable private directory.
"""
import argparse
from contextlib import nullcontext
from datetime import date
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from test_desk import T, VERSIONS
from trading_system import desk, shadow_exchange, shadow_journal as journal
from trading_system.core import canonical, check, digest
from trading_system.slots import slot_schedule
from trading_system.trading_clock import calendar_rows

PLAN = digest(b"journal-probe-plan-v1")
CODE = digest(b"journal-probe-code-v1")
DATA = dict(groups=["unit%d" % i for i in range(4)],params=dict(slot_minutes=2),
            articles=[],screen=dict(rows=[]))
SESSIONS = dict(regular=(date(2025,11,26),192),short=(date(2025,11,28),102))


class _Probe:
    """Count read-side validation separately from mandatory new-row checks."""
    def __init__(self):
        self.inspect = journal._inspect
        self.total = self.writes = 0

    def counted(self,*args,**kwargs):
        self.total += 1
        return self.inspect(*args,**kwargs)

    def record(self,*args):
        before = self.total
        saved = self.book.record(*args)
        self.writes += self.total-before
        check(not saved["duplicate"],"PROBE_DUPLICATE")
        return saved

    def reconcile(self,*args):
        # Retain the report consumed inside Desk._withhold without a third scan.
        self.opening = self.book.reconcile(*args)
        return self.opening


def _slot(root,probe,session,stamp,anchors,i):
    day = session["session_date"]
    probe.book = journal.Journal(root)
    before = probe.book.verify(anchors=anchors)
    run = "run-"+digest(canonical([day,i]))[:32]
    bus = shadow_exchange.Exchange(run_id=run,calendar_version=session["calendar_version"],
          versions=dict(VERSIONS,data=PLAN,code=CODE,rules="desk-refresh-v3"),journal=probe)
    with patch.object(desk,"timestamp",lambda:stamp),patch.object(shadow_exchange,"timestamp",lambda:stamp):
        quality = desk._quality(bus,DATA,day,0,{})
        messages,expected,prior = desk._withhold(bus,probe,DATA,session,quality["part2"])
        check(len(messages)==len(probe.opening["missing"])==4 and not prior and len(expected)==4*(i+1),
              "PROBE_GRID")
        qid = quality["review"]
        report = bus.receive(qid,"review","communicate.quality")
        binding = list(messages.values())
        notices = [bus.notice(dict(kind="directory",symbol=None,result=DATA["screen"]))]
        view = dict(page="page_2",published_at=stamp,bindings=binding,quality_ref=qid,list_version="unit",
                    weight_preview_ref=None,mode="degraded",forecast_ref=None,notice_refs=notices)
        bus.send("review","local_desk","communicate.view",view,as_of=stamp,key="desk",
                 reasons=report["alerts"],status="DEGRADED",quality=qid,dependencies=(*binding,qid))
    close = probe.book.reconcile(day,expected)
    check(not close["missing"] and not close["unexpected"] and len(close["withheld"])==len(expected)
          and close["record_count"]==8*(i+1) and close["effective_sessions"]==0,"PROBE_CLOSE")
    anchors[close["head"]] = run
    checks = [journal.Journal(root).verify(anchors=anchors) for _ in range(2)]
    check(checks[0]==checks[1] and checks[0]["head"]==close["head"] and
          checks[0]["run_count"]==i+1 and before["record_count"]==8*i,"PROBE_ANCHORS")
    return [before,probe.opening,close,*checks],expected


def run(mode,session,max_slots=None):
    day,size = SESSIONS[session]
    check(mode in ("baseline","window") and
          (max_slots is None or type(max_slots) is int and max_slots>0),"PROBE_ARGUMENT")
    row = calendar_rows(day,day,available_at=T)[0]
    grid = slot_schedule(row,slot_minutes=2,as_of=T)
    check(len(grid)==size,"PROBE_CALENDAR")
    anchors,times,chain = {},[],digest(b"journal-probe-v1")
    probe = _Probe()
    with TemporaryDirectory() as directory:
        root = Path(directory).resolve()/"journal"
        window = journal.audit_window(root,PLAN,CODE) if mode=="window" else nullcontext()
        with patch.object(journal,"_inspect",probe.counted),window:
            for i,stamp in enumerate(grid[:max_slots]):
                start = perf_counter()
                reports,expected = _slot(root,probe,row,stamp,anchors,i)
                times.append(perf_counter()-start)
                chain = digest(canonical([chain,i,digest(canonical(reports))]))
        # Outside both the optimization context and instrumentation. Full checks
        # include the external head of every run plus all elapsed grid pairs.
        final = [journal.Journal(root).verify(anchors=anchors),
                 journal.Journal(root).reconcile(row["session_date"],expected)]
        check(final==[reports[-1],reports[2]],"PROBE_FULL_RECHECK")
    ordered = sorted(times)
    n = len(times)
    return dict(scope="synthetic journal only, not end-to-end",mode=mode,session=session,
                scheduled=size,slots=n,records=final[0]["record_count"],effective_sessions=0,
                verify_calls=3*n,reconcile_calls=2*n,write_inspect=probe.writes,
                old_inspect=probe.total-probe.writes,baseline_expected=20*n*(n-1)+27*n,
                seconds=dict(total=sum(times),p50=ordered[ceil(.50*n)-1],p95=ordered[ceil(.95*n)-1],
                             maximum=ordered[-1],over_10=sum(t>10 for t in times),over_20=sum(t>20 for t in times)),
                reports_sha256=chain,head=final[0]["head"],independent_sha256=digest(canonical(final)))


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode",required=True,choices=("baseline","window"))
    parser.add_argument("--session",required=True,choices=tuple(SESSIONS))
    parser.add_argument("--max-slots",type=int)
    print(canonical(run(**vars(parser.parse_args()))).decode())
