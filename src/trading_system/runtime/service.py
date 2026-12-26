"""A process-local scheduler. No login item, system task or broker connection."""
from __future__ import annotations

from datetime import date, timedelta
from http.client import HTTPConnection, HTTPException
from pathlib import Path
import signal
import sqlite3
import threading

from ..core import ET, canonical, check, decode, digest, instant
from .book import Book
from .clock import DAY, date_at, et
from .desk import server
from .engine import Engine
from .workspace import inbox, intake, lock, now, private, snapshot, stamp


def contact(port, stop=False):
    conn = HTTPConnection("127.0.0.1",port,timeout=3)
    try:
        conn.request("GET","/api/status")
        resp = conn.getresponse()
        check(resp.status==200,"PORT_OCCUPIED")
        data = decode(resp.read(16384))
        check(data.get("service")=="trading-research","PORT_OCCUPIED")
        token = data.pop("token")
        if stop:
            conn.close()
            conn.request("POST","/api/stop",b"{}",{"Content-Type":"application/json","X-Desk-Token":token})
            reply = conn.getresponse()
            check(reply.status==200 and decode(reply.read(2048)).get("stopping"),"STOP_FAILED")
        return data
    except ConnectionRefusedError:
        return None
    finally:
        conn.close()


def preview(engine, settings, at):
    from .research import analyze
    day = date_at(at)
    session = engine.dates[day]
    target = day if session["open_at"] and instant(at)<instant(session["open_at"]) else session["next_session"]
    result = analyze(settings=settings,target=target,at=at,calendar=engine.calendar,
                     panel=engine.feed.panel(settings,at,target),records=engine.feed.records("news",at),
                     previous=None)
    book = engine.b
    book.once("preview/"+at,at,lambda:book.send("preview",at,result))


def _backup(book, home, day):
    directory = private(home/"backups")
    if not (directory/day).exists():
        snapshot(book,directory/day)
    for entry in directory.iterdir():
        if not entry.is_dir() or entry.is_symlink():
            continue
        try:
            old = date.fromisoformat(entry.name)
        except ValueError:
            continue
        if (date.fromisoformat(day)-old).days < 30:
            continue
        receipt,db = entry/"receipt.json",entry/"journal.sqlite3"
        if (not receipt.is_file() or not db.is_file() or receipt.is_symlink() or db.is_symlink()
                or set(entry.iterdir()) != {receipt,db}):
            continue
        meta = decode(receipt.read_bytes())
        if meta.get("mode")=="local" and digest(db.read_bytes())==meta.get("digest"):
            db.unlink()
            receipt.unlink()
            entry.rmdir()


def serve(home,port,archive,*,fetch,reader):
    stop,notify = threading.Event(),threading.Event()
    runtime = dict(status="starting",started=stamp(),next=None,error=None,
                   automatic_daily=fetch,reader=reader,orders=False,production=False,
                   workspace=digest(str(home.resolve()).encode()))
    with lock(home,"application"):
        book = Book(private(home/"local"),"local")
        def load(feed, settings, at):
            return intake(feed,settings,at,home=home,archive=archive,fetch=fetch,reader=reader)
        day = now().date()
        engine = Engine(book,day.isoformat(),(day+7*DAY).isoformat(),clock=now,intake=load)
        book.verify()
        http = server(home,port,mode="local",clock=now,archive=archive,stopped=stop,notify=notify,runtime=runtime)
        thread = threading.Thread(target=http.serve_forever,daemon=True)
        thread.start()
        for sig in (signal.SIGTERM,signal.SIGINT):
            signal.signal(sig,lambda *_:stop.set())
        startup,queue,rebuild = True,[],True
        try:
            while not stop.is_set():
                try:
                    current = now()
                    at = current.isoformat()
                    settings = book.latest("selection",at)
                    if not settings:
                        runtime.update(status="select",error=None)
                        notify.wait(1)
                        continue
                    if day != current.date():
                        day = current.date()
                        engine = Engine(book,day.isoformat(),(day+7*DAY).isoformat(),clock=now,intake=load)
                        rebuild = True
                    requested = notify.is_set()
                    if startup or requested:
                        notify.clear()
                        runtime.update(status="refresh",error=None)
                        if startup:
                            load(engine.feed,settings,at)
                        else:
                            intake(engine.feed,settings,at,home=home,archive=archive,reader=reader)
                        preview(engine,settings,stamp())
                        startup,rebuild = False,True
                    added = inbox(engine.feed,home)
                    if added:
                        preview(engine,settings,stamp())
                    if rebuild:
                        selected = book.conn.execute("SELECT min(at) FROM messages WHERE topic='selection'").fetchone()[0]
                        first = max(date.fromisoformat(date_at(selected)),date.fromisoformat(engine.calendar[0]["session_date"]))
                        queue = []
                        for n in range((day-first).days+1):
                            key = (first+n*DAY).isoformat()
                            cfg = book.latest("selection",et(key,"09:00").isoformat()) or settings
                            for task in engine.tasks(key,cfg):
                                if task.when >= instant(selected) and not book.has(task.key):
                                    queue.append(task)
                        rebuild = False
                    while queue and queue[0].when<=now() and not stop.is_set():
                        job = queue[0]
                        runtime.update(status="working",next=job.when.isoformat(),job=job.name)
                        engine.execute(job)
                        if job.name=="end":
                            _backup(book,home,job.target)
                        queue.pop(0)
                        if job.name=="activate":
                            rebuild = True
                            break
                    runtime.update(status="ready",next=queue[0].when.isoformat() if queue else None,
                                   job=queue[0].name if queue else None,error=None)
                    notify.wait(.45)
                except Exception as exc:
                    code = type(exc).__name__
                    fault = dict(at=stamp(),error=code,task=queue[0].name if queue else "refresh")
                    runtime.update(status="fault",error=code)
                    if not book.has("fault/"+at):
                        book.once("fault/"+at,stamp(),lambda:book.send("fault",at,fault))
                    if queue and queue[0].when <= now():
                        bad = queue.pop(0)
                        # A fault cannot become a later success at the earlier deadline.
                        book.once(bad.key,stamp(),lambda:book.send("task",bad.key,
                            dict(fault,status="FAULT",target=bad.target,part=bad.part)))
                    else:
                        startup = False
                    notify.wait(2)
        finally:
            http.shutdown()
            http.server_close()
            book.close()
