"""Keep every environment outside the public repository. No scheduler installation."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import fcntl
import json
import os
from pathlib import Path
import re
import sqlite3
from uuid import uuid4

from .. import market_feed
from ..core import ET, canonical, check, decode, digest, instant
from . import research_sources
from .book import Book
from .clock import date_at, et, fortnight
from .engine import Engine
from .inputs import Feed, names
from .metrics import report

REPO = Path(__file__).resolve().parents[3]
ARCHIVE = REPO.parent / "本机上线"
HOME = ARCHIVE / "分析工作台"
DEFAULT_PORT = 8769


def now():
    return datetime.now(ET)


def stamp():
    return now().isoformat()


def private(root):
    root = Path(root).absolute()
    check(REPO not in (root.resolve(), *root.resolve().parents), "REPOSITORY_IS_PUBLIC")
    root.mkdir(mode=0o700,exist_ok=True,parents=True)
    info = root.stat()
    check(not root.is_symlink() and info.st_uid == os.getuid() and not info.st_mode & 0o077,
          "OWNER_ONLY_DIRECTORY")
    return root


def child(root, name):
    check(isinstance(name,str) and re.fullmatch("[a-zA-Z0-9][-a-zA-Z0-9._]{0,79}",name), "RUN_NAME")
    path = root/name
    check(not path.is_symlink(), "LINK")
    return path


def save(path, data, *, replace=False):
    temp = path.with_name("."+uuid4().hex)
    with temp.open("xb") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    if replace:
        temp.replace(path)
    else:
        os.link(temp,path)
        temp.unlink()


@contextmanager
def lock(root, name):
    fd = os.open(root/(name+".lock"),os.O_CREAT|os.O_NOFOLLOW|os.O_RDWR,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def code_version():
    src = REPO/"src/trading_system"
    paths = [*src.glob("*.py"),*src.glob("runtime/*.py"),
             *(REPO/"config/parameters").glob("*.json")]
    return digest(canonical({str(p.relative_to(REPO)):digest(p.read_bytes()) for p in paths}))


def sources(feed, settings, at, *, market=None, news=None, reader=False, floor=None):
    result = dict(daily=[],news=[],gaps=[])
    if market and market.is_dir():
        result["daily"] = feed.archive(market,settings,as_of=at)
    else:
        result["gaps"].append("NO_DAILY_RECEIPTS")
    if news and news.is_dir():
        # Read the two original lanes. Never infer admission from a merged report.
        for path in sorted([*news.glob("*/articles.jsonl"),*news.glob("盘前双路-*/*/records.jsonl")]):
            if not path.parent.name.startswith(("Skill1-","Web快广-","Apple","Web")):
                continue
            try:
                check(not path.is_symlink() and not path.parent.is_symlink(), "SYMLINK")
                rows = research_sources.read_records(path)
                observations = [r for r in rows if instant(r["available_at"])<=instant(at)]
                ref = digest(path.read_bytes())
                count = feed.news(observations,ref=ref,received=at)
                result["news"].append(dict(route=path.parent.name,ref=ref,rows=count))
            except (ValueError,TypeError,OSError,KeyError,sqlite3.IntegrityError) as error:
                result["gaps"].append(path.parent.name+"/"+type(error).__name__)
    else:
        result["gaps"].append("NO_NEWS_ARCHIVES")
    if reader:
        rows = research_sources.reader_records(since=floor,until=at)
        cards = [r for r in rows if r.get("kind") != "gap" and instant(r["available_at"])<=instant(at)]
        result["gaps"].extend(r["reason"] for r in rows if r.get("kind")=="gap")
        if cards:
            ref = digest(canonical(cards))
            result["news"].append(dict(route="reader_leads",ref=ref,
                                       rows=feed.news(cards,ref=ref,received=at)))
    return result


def inbox(feed, home):
    folder = private(home/"inbox")
    result = []
    for path in sorted(folder.glob("*.jsonl")):
        if not path.is_file() or path.is_symlink():
            continue
        key = digest(canonical([path.name,path.stat().st_size,path.stat().st_mtime_ns]))
        if feed.book.has("inbox/"+key):
            continue
        t = stamp()
        try:
            n = feed.load(path,received=t)
            item = dict(file=key,received=t,rows=n,status="received")
        except (KeyError,ValueError,TypeError,sqlite3.IntegrityError,OSError) as exc:
            item = dict(file=key,received=t,rows=0,status="rejected",reason=type(exc).__name__)
        feed.book.once("inbox/"+key,t,lambda:feed.book.send("inbox",key,item))
        result.append(item)
    return result


def intake(feed, settings, at, *, home, archive, fetch=False, reader=False):
    """Collect only enabled sources. All failures retain an actual observation time."""
    if not settings:
        return
    delivery = sources(feed,settings,at,market=archive/"行情探测",news=archive/"本期新闻")
    if fetch:
        path = private(home/"received")
        for s in names(settings):
            item = market_feed.fetch(s,"1d",path)
            if item["status"] != "ok":
                delivery["gaps"].append(s+"/"+item["error"])
        delivery["daily"].extend(feed.archive(path,settings,as_of=stamp()))
    if reader:
        both = research_sources.collect_routes(since=(instant(at)-timedelta(weeks=settings["weeks"])).isoformat())
        for channel, rows in both.items():
            ref = digest(canonical(rows))
            count = feed.news(rows,ref=ref,received=stamp())
            delivery["news"].append(dict(route=channel,rows=count,ref=ref))
            delivery["gaps"].extend(r["reason"] for r in rows if r.get("kind")=="gap")
    delivery["inbox"] = inbox(feed,home)
    delivery.update(started=at,finished=stamp(),daily_enabled=fetch,reader_enabled=reader)
    feed.book.once("intake/"+at,delivery["finished"],lambda:feed.book.send("intake",at,delivery))
    return delivery


def replay(home, run, *, settings=None, archive=None, reader=False, files=(), resume=False,
           start=None, end=None, as_of=None, stop=None):
    directory = child(private(home/"replays"),run)
    if not resume:
        directory.mkdir(mode=0o700)
    check(directory.is_dir() and not directory.is_symlink(), "RUN_NOT_FOUND")
    with lock(private(directory),"run"):
        book = Book(directory,"replay")
        try:
            if resume:
                manifest = book.read("plan","plan")
                check(manifest and manifest["code"] == code_version(), "CODE_CHANGED_NEW_RUN_REQUIRED")
                feed = Feed(book)
                book.verify()
                check(feed.fingerprint() == manifest["inputs"], "REPLAY_CHANGED")
                start,end,as_of = (manifest[k] for k in ("first","last","as_of"))
            else:
                as_of = as_of or stamp()
                check(instant(as_of)<=now(), "FUTURE_REPLAY")
                if not start and not end:
                    start,end = fortnight(as_of)
                check(end <= fortnight(as_of)[1] and start<=end, "NOT_CLOSED")
                anchor = et(start,"00:00").isoformat()
                book.select(anchor,**settings)
                feed = Feed(book)
                inputs = sources(feed,settings,as_of,market=archive/"行情探测" if archive else None,
                                 news=archive/"本期新闻" if archive else None,reader=reader,
                                 floor=(instant(anchor)-timedelta(weeks=settings["weeks"])).isoformat())
                for f in files:
                    feed.load(f,received=as_of)
                manifest = dict(first=start,last=end,as_of=as_of,sources=inputs,settings=settings,
                                inputs=feed.fingerprint(),code=code_version(),production=False,
                                orders=False,scope="isolated",shadow_credit=0)
                book.once("plan",anchor,lambda:book.send("plan","plan",manifest))
                save(directory/"plan.json",canonical(manifest))
            engine = Engine(book,start,end)
            through = min(et(end,"23:59:59"),instant(as_of))
            engine.run(through=through.isoformat(),stop=stop)
            if stop and stop():
                return dict(run=run,stopped=True)
            if through >= et(end,"23:59:45"):
                engine.finish(as_of)
            result = report(book,start,end,as_of)
            from .daily import review
            result["part1_review"] = review(report=result)
            result.update(run=run,verified=book.verify(),plan=digest(canonical(manifest)))
            raw = canonical(result)
            path = directory/"report.json"
            if path.exists():
                check(path.read_bytes()==raw,"RESULT_CHANGED")
            else:
                save(path,raw)
            save(home/"latest.json",canonical(dict(run=run,sha=digest(raw))),replace=True)
            return result
        finally:
            book.close()


def read_report(home, run=None):
    expected = None
    if not run:
        index = home/"latest.json"
        if not index.exists():
            return None
        current = decode(index.read_bytes())
        run,expected = current["run"],current["sha"]
    raw = (child(home/"replays",run)/"report.json").read_bytes()
    check(not expected or digest(raw)==expected, "REPORT_CHANGED")
    return decode(raw)


def snapshot(book, location):
    """Consistent SQLite backup into a new private directory, followed by verification."""
    location = private(location)
    path = location/"journal.sqlite3"
    check(not path.exists() and not path.is_symlink(),"NO_OVERWRITE")
    book.verify()
    with sqlite3.connect(path) as copy:
        book.conn.backup(copy)
    copy.close()
    restored = Book(location,book.mode)
    try:
        Feed(restored)
        counts = restored.verify()
    finally:
        restored.close()
    receipt = dict(taken=stamp(),entries=counts,digest=digest(path.read_bytes()),
                   mode=book.mode,independent_media_verified=False)
    save(location/"receipt.json",canonical(receipt))
    return receipt
