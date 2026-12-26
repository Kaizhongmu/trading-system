"""Loopback-only research UI. The browser never receives raw archive or order APIs."""
from __future__ import annotations

from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
from urllib.parse import parse_qs, urlsplit

from ..core import ET, canonical, check, decode, instant
from .book import Book, WEIGHTS, selection
from .clock import date_at, et
from .inputs import Feed, utc
from .metrics import report
from .workspace import REPO, child, now, read_report, stamp

WEB = REPO/"web"
FILES = {"/":("console.html","text/html"),"/console.js":("console.js","text/javascript"),
         "/console.css":("console.css","text/css"),"/rank.js":("rank.js","text/javascript")}


def _brief(row):
    if not row:
        return None
    return {k:row.get(k) for k in ("day","slot","end","at","symbol","prediction","frozen")}


def _company_preview(archive, at, settings):
    from .research_sources import candidate_records
    return candidate_records(archive,at=at,weights=settings["weights"])


def project(book, *, at, day=None, slot=None, archive=None):
    settings = book.latest("selection",at)
    newest = book.latest("daily",at)
    if day is None:
        day = newest["day"] if newest else date_at(at)
    check(date.fromisoformat(day).isoformat()==day and day<=date_at(at),"DAY")
    daily = book.read("daily",day)
    if daily and instant(daily["at"]) > instant(at):
        daily = None
    cp = daily["checkpoint"] if daily else book.latest("checkpoint",at)
    when = cp["at"] if cp else at
    analysis = book.read("research",cp["research"]) if cp else book.latest("preview",at)
    if not day or book.mode=="local" and day==date_at(at):
        preview = book.latest("preview",at)
        if preview and settings and preview.get("symbol") == settings["symbol"] and (
                not cp or instant(preview["at"]) >= instant(when)):
            analysis = preview
    visible = {}
    if analysis:
        visible = {k:analysis.get(k) for k in (
            "at","target","symbol","trends","companies","observations","events","quality",
            "review","score","rank","start","gaps","version","upcoming","tasks","event_delta")}
        visible["news"] = analysis.get("news",[])
    card = book.read("prior",cp["card"]) if cp else None
    baseline = book.read("baseline",cp["baseline"]) if cp and cp.get("baseline") else None
    if baseline:
        baseline = {k:baseline.get(k) for k in ("version","at","status","score_weighting","window_end",
                       "cohort","parameters","review","gaps","har","responses")}
    latest = book.latest("slot",at)
    current = (book.read("slot",day+"/"+str(slot)) if slot is not None else
               next((r for _,r,_ in book.rows("slot",at,after=et(day,"00:00").isoformat(),
                      descending=True) if r["day"] == day),None))
    if current and instant(current["at"]) > instant(at):
        current = None
    live = _brief(current)
    if live:
        live["quality"] = current["features"]["quality"]
        live["factors"] = current["features"]["raw"]
        live["valid"] = bool(book.mode=="local" and latest and current["at"]==latest["at"] and
                             live["prediction"].get("expires_at") and
                             instant(at)<instant(live["prediction"]["expires_at"]) and
                             current["day"] == date_at(at))
    series = book.conn.execute("SELECT body FROM messages WHERE topic='slot' AND at>=? AND at<=? "
                               "ORDER BY at", (utc(et(day,"00:00").isoformat()),
                                               min(utc(at),utc(et(day,"23:59:59").isoformat()))))
    ticks = []
    for raw, in series:
        r = decode(raw)
        p = r["prediction"]
        ticks.append([r["slot"],r["end"],p["mean_bps"],p["sigma_bps"],p["p_up"]])
    days = [r["day"] for r in book.history("daily",at,40)]
    if settings and archive and book.mode=="local":
        try:
            visible["archive"] = _company_preview(archive,at,settings)
        except (OSError,ValueError,TypeError,KeyError):
            visible["archive"] = {"companies":[],"gaps":["CANDIDATE_PREVIEW_UNAVAILABLE"]}
    counts = {topic:n for topic,n in book.conn.execute(
        "SELECT topic,count(*) FROM messages WHERE at<=? GROUP BY topic",(utc(at),)) if "/" not in topic}
    training = book.latest("training",at)
    if training and (len(canonical(training)) > 150000):
        training = {k:v for k,v in training.items() if k!="review"}
    return dict(as_of=at,mode=book.mode,selection=settings,day=day,days=days,counts=counts,
                weights=WEIGHTS,research=visible,card=card,baseline=baseline,live=live,series=ticks,
                activated=daily and daily["issued"],active_settings=daily and daily["settings"],
                revision=cp and cp["revision"],tasks=book.history("task",at,15),
                training=training,learning=book.latest("learning",at),intake=book.latest("intake",at),
                fault=book.latest("fault",at),inbox=book.latest("inbox",at),
                production=False,orders=False,shadow_days=0)


def display(home, params, archive, clock, mode):
    run,day,slot = (params.get(k,[None])[0] for k in ("run","day","slot"))
    summary = read_report(home)
    if run:
        check(summary and run==summary["run"],"UNKNOWN_REPLAY")
        folder,mode = child(home/"replays",run),"replay"
        at = summary["as_of"]
    else:
        folder = home/mode
        at = clock().astimezone(ET).isoformat()
    if slot is not None:
        check(re.fullmatch(r"[0-9]{1,3}",slot),"SLOT")
        slot = int(slot)
    check((folder/"journal.sqlite3").is_file(), "MISSING_WORKSPACE")
    book = Book(folder,mode)
    try:
        book.conn.execute("PRAGMA query_only=ON")
        book.conn.execute("BEGIN")
        value = project(book,at=at,day=day,slot=slot,archive=archive)
        value["report"] = summary
        return value
    finally:
        book.close()


def handler(home, archive, mode, clock, token, stopped, notify, runtime):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):
            pass

        def setup(self):
            super().setup()
            self.connection.settimeout(5)

        def reply(self,status,body,mime="application/json"):
            data = body if type(body) is bytes else canonical(body)
            self.send_response_only(status)
            for key,value in {
                "Content-Type":mime+"; charset=utf-8","Content-Length":str(len(data)),
                "Cache-Control":"no-store","Connection":"close","X-Frame-Options":"DENY",
                "X-Content-Type-Options":"nosniff","Referrer-Policy":"no-referrer",
                "Cross-Origin-Resource-Policy":"same-origin",
                "Content-Security-Policy":"default-src 'none'; script-src 'self'; style-src 'self'; "
                    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
            }.items():
                self.send_header(key,value)
            self.end_headers()
            self.wfile.write(data)

        def check_host(self):
            host = "127.0.0.1:"+str(self.server.server_port)
            check(self.headers.get_all("Host")==[host] and self.headers.get("Origin","http://"+host)=="http://"+host
                  and self.headers.get("Sec-Fetch-Site","none") in ("none","same-origin"),"LOCAL_ONLY")

        def do_GET(self):
            try:
                self.check_host()
                url = urlsplit(self.path)
                if url.path in FILES:
                    name,mime = FILES[url.path]
                    return self.reply(200,(WEB/name).read_bytes(),mime)
                if url.path == "/api/status":
                    return self.reply(200,dict(service="trading-research",mode=mode,token=token,
                                               **runtime.copy()))
                if url.path == "/api/desk":
                    data = display(home,parse_qs(url.query,max_num_fields=4),archive,clock,mode)
                    return self.reply(200,dict(data,token=token,service=runtime.copy()))
                return self.reply(404,dict(error="NOT_FOUND"))
            except (ValueError,TypeError,KeyError,sqlite3.Error,OSError):
                return self.reply(400,dict(error="READ_FAILED"))

        def do_POST(self):
            try:
                self.check_host()
                check(self.headers.get("Content-Type")=="application/json" and
                      secrets.compare_digest(self.headers.get("X-Desk-Token",""),token) and
                      "Transfer-Encoding" not in self.headers and
                      len(self.headers.get_all("Content-Length",[]))==1,"TOKEN")
                n = int(self.headers["Content-Length"])
                check(0<n<=8192,"LENGTH")
                body = decode(self.rfile.read(n))
                if self.path=="/api/stop" and not body:
                    self.reply(200,dict(stopping=True))
                    stopped.set()
                    return
                if self.path=="/api/selection":
                    config = selection(**body)
                    book = Book(home/mode,mode)
                    try:
                        at = clock().astimezone(ET).isoformat()
                        book.select(at,**config)
                    finally:
                        book.close()
                    notify.set()
                    return self.reply(200,dict(settings=config,effective="next_preparation"))
                if self.path=="/api/refresh" and not body:
                    notify.set()
                    return self.reply(202,dict(queued=True))
                return self.reply(404,dict(error="NOT_FOUND"))
            except (ValueError,TypeError,KeyError,sqlite3.Error,OSError,OverflowError):
                return self.reply(400,dict(error="REQUEST_REJECTED"))
    return Handler


def server(home, port, *, mode, clock, archive, stopped, notify, runtime):
    route = handler(home,archive,mode,clock,secrets.token_hex(32),stopped,notify,runtime)
    return ThreadingHTTPServer(("127.0.0.1",port),route)
