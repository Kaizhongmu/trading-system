"""Local-only analysis and isolated replay commands."""
from __future__ import annotations

import argparse
from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from ..core import canonical, check, decode, digest
from .book import Book, selection
from .inputs import Feed
from .service import contact, serve
from .workspace import (ARCHIVE, DEFAULT_PORT, HOME, child, lock, now, private,
                        read_report, replay, save, snapshot, stamp)


def _options():
    parser = argparse.ArgumentParser(prog="./trade",description="本地研究，不连接券商。")
    parser.add_argument("action",choices=("start","serve","stop","status","restart","select","replay",
                                        "resume","report","backup","restore","verify","import"))
    parser.add_argument("--root",type=Path,default=HOME)
    parser.add_argument("--archive",type=Path,default=ARCHIVE)
    parser.add_argument("--port",type=int,default=DEFAULT_PORT)
    parser.add_argument("--fetch-daily",action="store_true",help="启用免费匿名日线请求")
    parser.add_argument("--reader",action="store_true",help="仅读取本机已保存的 Apple News 卡片")
    parser.add_argument("--run",help="回放名称")
    parser.add_argument("--file",type=Path,action="append",default=[])
    parser.add_argument("--symbol")
    parser.add_argument("--market")
    parser.add_argument("--sector")
    parser.add_argument("--peers",nargs="*",default=[])
    parser.add_argument("--category",default="")
    parser.add_argument("--minutes",type=int,default=2)
    parser.add_argument("--weeks",type=int,default=3)
    parser.add_argument("--cohort",type=int,default=21)
    parser.add_argument("--weights",type=float,nargs=6)
    parser.add_argument("--config",type=Path)
    parser.add_argument("--location",type=Path)
    parser.add_argument("--first")
    parser.add_argument("--last")
    return parser.parse_args()


def show(obj):
    print(json.dumps(obj,ensure_ascii=False,allow_nan=False,indent=2))


def config(args):
    from .book import WEIGHTS
    if args.config:
        return selection(**decode(args.config.read_bytes()))
    if args.symbol:
        return selection(args.symbol,args.market,args.sector,args.peers,
                         dict(zip(WEIGHTS,args.weights)) if args.weights else None,
                         args.category,args.minutes,args.weeks,dict(cohort_days=args.cohort))
    return None


def main():
    os.umask(0o077)
    args = _options()
    home = private(args.root.expanduser().absolute())
    action,port,archive = args.action,args.port,args.archive.absolute()
    check(1024 <= port < 65536,"PORT")
    if action == "serve":
        serve(home,port,archive,fetch=args.fetch_daily,reader=args.reader)
        return
    if action in ("start","stop","restart","status"):
        url = f"http://127.0.0.1:{port}/"
        active = contact(port)
        check(not active or active["workspace"]==digest(str(home.resolve()).encode()), "DIFFERENT_WORKSPACE")
        if action=="status":
            return show(dict(url=url,status=active or "stopped"))
        if action in ("stop","restart"):
            if active:
                contact(port,True)
                for _ in range(120):
                    time.sleep(.1)
                    try:
                        if not contact(port):
                            break
                    except (OSError,ConnectionError):
                        break
                else:
                    raise ValueError("STOP_TIMEOUT")
                active = None
            if action=="stop":
                return show(dict(status="stopped"))
        if not active:
            cmd = [sys.executable,"-B","-m","trading_system.runtime","serve","--root",str(home),
                   "--archive",str(archive),"--port",str(port)]
            if args.fetch_daily:
                cmd.append("--fetch-daily")
            if args.reader:
                cmd.append("--reader")
            with (home/"service.log").open("ab") as log:
                process = subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=log,stderr=log,
                                           start_new_session=True)
            for _ in range(150):
                time.sleep(.1)
                check(process.poll() is None,"SEE_PRIVATE_SERVICE_LOG")
                active = contact(port)
                if active:
                    break
            check(active,"START_TIMEOUT")
        return show(dict(url=url,status=active))
    if action in ("replay","resume"):
        choose = config(args)
        if action=="replay" and not choose:
            book = Book(home/"local","local")
            choose = book.latest("selection",stamp())
            book.close()
            check(choose,"SELECT_FIRST")
        check(action!="resume" or args.run,"RUN_REQUIRED")
        run = args.run or now().strftime("run-%Y%m%d-%H%M%S-%f")
        result = replay(home,run,settings=choose,archive=archive,reader=args.reader,files=args.file,
                        start=args.first,end=args.last,resume=action=="resume")
        return show({k:result[k] for k in ("run","first","last","counts","verified","plan")})
    if action=="report":
        return show(read_report(home,args.run))
    if action=="restore":
        check(args.location is not None and not (home/"local").exists(),"RESTORE_NEW_ROOT_ONLY")
        copy = args.location.absolute()
        meta = decode((copy/"receipt.json").read_bytes())
        check(meta.get("mode")=="local" and digest((copy/"journal.sqlite3").read_bytes())==meta["digest"],
              "BACKUP_CHANGED")
        book = Book(copy,"local")
        try:
            Feed(book)
            return show(snapshot(book,home/"local"))
        finally:
            book.close()
    mode = "replay" if action=="verify" and args.run else "local"
    folder = child(home/"replays",args.run) if mode=="replay" else home/mode
    check(mode=="local" or (folder/"journal.sqlite3").exists(),"UNKNOWN_RUN")
    book = Book(private(folder),mode)
    try:
        feed = Feed(book)
        if action=="select":
            choose = config(args)
            check(choose,"SETTINGS_REQUIRED")
            book.select(stamp(),**choose)
            save(home/"selection.json",canonical(choose),replace=True)
            return show(dict(saved=True,effective="next_preparation"))
        if action=="import":
            return show(dict(rows=sum(feed.load(path,received=stamp()) for path in args.file)))
        if action=="backup":
            check(args.location is not None,"LOCATION_REQUIRED")
            return show(snapshot(book,args.location))
        if action=="verify":
            return show(book.verify())
    finally:
        book.close()


if __name__ == "__main__":
    main()
