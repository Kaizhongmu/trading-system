"""Serve a pinned Mac desk on IPv4 loopback. No file browser or write endpoint."""
import argparse
from collections import Counter
from datetime import datetime
import errno
import gzip
import http.client
import os
from pathlib import Path
import re
import webbrowser

from trading_system import preview
from trading_system.core import ET, canonical, check, decode, digest, instant
from trading_system.shadow_exchange import private_dir, private_read
from . import refresh_release

HERE = Path(__file__).resolve().parent
WEB = "Contents/Resources/Web/"
CLIENT = ("base.css","review.css","overview.css","rank.js","review.js","overview.js")
TYPES = {".css":"text/css",".js":"text/javascript",".html":"text/html",".json":"application/json"}
SIG = re.compile("[a-f0-9]{64}")
CODES = {"NO_FREE_MINUTE_SOURCE","NO_REVIEWED_PRIOR","NO_VALIDATED_SLOT_MODEL"}
RECEIPT = {"at","audited","checked","codes","coverage","from_close","head","over10","over20",
           "pin","posted","returned","run","sealed","this_grid"}


def read_clock(folder, pin, now):
    """Only project a checked observation. A gap or a changing handoff fails closed."""
    private_dir(folder)
    check(SIG.fullmatch(pin), "CLOCK_PIN")
    origin=decode(private_read(folder/"起点-01.json",pin))
    grid=origin["grid"]
    check(type(grid) is list and grid and origin["production"] is False and origin["orders"] is False
          and type(origin["day_credit"]) is int and origin["day_credit"]==0
          and all((instant(b)-instant(a)).total_seconds()==120 for a,b in zip(grid,grid[1:])), "CLOCK_SEQUENCE")
    anchor=pin
    ended=instant(grid[0]).astimezone(ET).date()
    check(all(instant(t).astimezone(ET).date()==ended for t in grid),"CLOCK_DATE")
    count=stops=missed=slow=hard=issued=0
    codes=Counter()
    observed=private_dir(folder/"逐格")
    for i,path in enumerate(sorted(observed.glob("*.json")),1):
        raw=private_read(path)
        row=decode(raw)
        check(raw==canonical(row) and path.name==f"{i:03d}.json" and i<=len(grid)
              and type(row["n"]) is int and row["n"]==i and row["previous"]==anchor and row["slot"]==grid[i-1]
              and all(type(row[k]) is int and row[k]==0 for k in ("credit","emitted"))
              and instant(row["slot"])<=instant(row["observed"])<=now,"CLOCK_ROW")
        anchor=digest(raw)
        count=i
        issued+=int(row["emitted"])
        if row["status"]=="STOPPED":
            delta=(instant(row["returned"])-instant(row["slot"])).total_seconds()
            check(instant(row["observed"])<=instant(row["at"])<=instant(row["posted"])<=instant(row["sealed"])
                  <=instant(row["returned"])<=instant(row["audited"])<=now
                  and type(row["this_grid"]) is int and row["this_grid"]==4
                  and all(type(row["coverage"][k]) is int for k in ("expected","withheld","missing"))
                  and row["coverage"]["expected"]==4*i
                  and row["coverage"]["withheld"]+row["coverage"]["missing"]==4*i
                  and row["coverage"]["withheld"]==stops+4
                  and isinstance(row["codes"],dict) and row["codes"] and set(row["codes"])<=CODES
                  and all(type(n) is int and 0<n<=4 for n in row["codes"].values())
                  and type(row["from_close"]) in (float,int) and abs(row["from_close"]-delta)<1e-6
                  and row["over10"] is (delta>10) and row["over20"] is (delta>20),"CLOCK_TOTALS")
            codes.update(row["codes"])
            stops+=4
            slow+=int(delta>10)
            hard+=int(delta>20)
        else:
            check(row["status"] in {"NOT_OBSERVED_BY_DEADLINE","SPACE_GUARD"}
                  and RECEIPT.isdisjoint(row),"CLOCK_STATUS")
            missed+=1
    due=sum((now-instant(t)).total_seconds()>20 for t in grid)
    state=("late" if count<due else "closed" if count==len(grid) else
           "waiting" if not count else "gap" if row["status"]!="STOPPED" else "active")
    return dict(state=state,session=ended.isoformat(),slot=grid[count-1] if count else None,
                checked=count,planned=len(grid),held=stops,missing=missed,over10=slow,over20=hard,
                issued=issued,reasons=sorted(codes))


def documents(folder,pin):
    private_dir(folder)
    check(SIG.fullmatch(pin),"PIN")
    manifest=decode(private_read(folder/"manifest.json",pin))
    data=private_read(folder/"review.json",manifest["review"]["sha256"])
    payload=decode(data)
    check(manifest["mode"]=="shadow" and type(manifest["effective_sessions"]) is int
          and manifest["effective_sessions"]==0
          and manifest["run_id"]==folder.name and payload["purpose"]=="candidate_review"
          and payload["batch"]==manifest["review"]["batch"]
          and payload["valid_until"]==manifest["valid_until"]
          and payload["as_of"]==manifest["as_of"]
          and payload["runtime"]["as_of"]==manifest["runtime_as_of"],"REVIEW")
    files=refresh_release._verify_app(folder/refresh_release.APP,manifest["review"],manifest["files"])
    assets={"/"+k:files[WEB+k] for k in CLIENT}
    assets["/research.json"]=data
    html=files[WEB+"review.html"].decode()
    edits=[("connect-src 'none'","connect-src 'self'"),
           ('<a href="index.html">正式视图 ↗</a>','<a href="#training" id="history-link">查看回放 ↗</a>'),
           ("</head>",'<link rel="stylesheet" href="browser.css"><script defer src="browser.js"></script></head>'),
           ('<div class="intro">',(HERE/"browser_bar.html").read_text(encoding="utf-8")+'<div class="intro">'),
           ("请从本机应用打开。","请检查本机研究包，随后刷新页面。")]
    for old,new in edits:
        check(html.count(old)==1,"DESK_SHELL")
        html=html.replace(old,new)
    assets["/"]=html.encode()
    for name in ("browser.js","browser.css"):
        assets["/"+name]=(HERE/name).read_bytes()
    return assets,(instant(manifest["runtime_as_of"]),instant(manifest["valid_until"]))


class Handler(preview._Handler):
    def _reply(self,code,mime="text/plain",body=b"",compressed=False):
        self.close_connection=True
        self.send_response_only(code)
        for name,value in (("Content-Type",mime+"; charset=utf-8"),("Cache-Control","no-store"),
                           ("Content-Length",str(len(body))),("Connection","close"),("Vary","Accept-Encoding"),
                           ("Referrer-Policy","no-referrer"),("X-Frame-Options","DENY"),
                           ("X-Content-Type-Options","nosniff"),("Cross-Origin-Resource-Policy","same-origin"),
                           ("Content-Security-Policy","default-src 'none'; script-src 'self'; style-src 'self'; "
                            "connect-src 'self'; frame-ancestors 'none'; form-action 'none'; base-uri 'none'")):
            self.send_header(name,value)
        if compressed:
            self.send_header("Content-Encoding","gzip")
        if code == 200 and self.path == "/sessions.json":
            stop = self.server.valid[1]
            limit = int(stop.timestamp()) * 1000 + stop.microsecond // 1000
            self.send_header("X-Session-Expires-Ms",str(limit))
        self.end_headers()
        if self.command!="HEAD" and body:
            self.wfile.write(body)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        host=self.server.authority
        site=self.headers.get_all("Sec-Fetch-Site")
        top=self.path=="/" and self.headers.get("Sec-Fetch-Dest")=="document" and self.headers.get("Sec-Fetch-Mode")=="navigate"
        if (self.request_version not in ("HTTP/1.0","HTTP/1.1")
            or self.headers.get_all("Host")!=[host] or self.headers.get_all("Origin") not in (None,["http://"+host])
            or (not top and site not in (None,["same-origin"],["none"]))):
            return self._reply(403)
        if self.requestline.split()[1]!=self.path:
            return self._reply(404)
        now=datetime.now(ET)
        if self.path=="/clock.json":
            try:
                data=self.server.clock(now)
            except (OSError,ValueError,KeyError,TypeError,IndexError,OverflowError):
                return self._reply(503)
            return self._reply(200,"application/json",canonical(data))
        if self.path not in self.server.resources:
            return self._reply(404)
        if not self.server.valid[0]<=now<self.server.valid[1]:
            return self._reply(410,body="研究包已过期或时间不符，请用最新核验版重启。".encode())
        encs=[x.strip() for x in self.headers.get("Accept-Encoding","").lower().split(",")]
        zipped="gzip" in encs
        raw=self.server.resources[self.path][int(zipped)]
        mime=TYPES[".html" if self.path=="/" else Path(self.path).suffix]
        self._reply(200,mime,raw,zipped)


def server_from(assets,valid,clock,port):
    server=preview._Preview(("127.0.0.1",port),Handler)
    server.valid=valid
    server.clock=clock
    server.resources={k:(raw,gzip.compress(raw,compresslevel=3,mtime=0)) for k,raw in assets.items()}
    return server


def existing_desk(port,assets,clock):
    """A busy port is never by itself evidence that this desk is running."""
    conn=http.client.HTTPConnection("127.0.0.1",port,timeout=3)
    try:
        for key in assets:
            conn.request("GET",key)
            reply=conn.getresponse()
            if reply.status!=200 or reply.read(len(assets[key])+1)!=assets[key]:
                return False
        conn.request("GET","/clock.json")
        reply=conn.getresponse()
        expected=canonical(clock(datetime.now(ET)))
        return reply.status==200 and reply.read(len(expected)+1)==expected
    except (OSError,http.client.HTTPException,ValueError,KeyError,TypeError,IndexError,OverflowError):
        return False
    finally:
        conn.close()


def settings(path):
    return decode(private_read(Path(os.path.abspath(path))))


def main():
    p=argparse.ArgumentParser()
    p.add_argument("config",type=Path)
    p.add_argument("--open",action="store_true",help="Open the desk in the default browser")
    opts=p.parse_args()
    params=settings(opts.config)
    port=params["port"]
    check(type(port) is int and 1024<=port<=65535,"PORT")
    assets,valid=documents(Path(params["release"]),params["manifest"])
    if "sessions" in params:
        from .session_receipts import bind
        bind(assets,valid,Path(os.path.abspath(opts.config)),params["sessions"],params["origin"])
    def clock(now):
        return read_clock(Path(params["clock"]),params["origin"],now)
    check(valid[0]<=datetime.now(ET)<valid[1],"TIME")
    url=f"http://127.0.0.1:{port}/"
    try:
        server=server_from(assets,valid,clock,port)
    except OSError as exc:
        if exc.errno!=errno.EADDRINUSE:
            raise
        if not existing_desk(port,assets,clock):
            raise SystemExit("端口被其他服务占用或版本不同，未打开。请先检查原研究台。")
        print(url,flush=True)
        if opts.open:
            webbrowser.open(url)
        return
    with server:
        print(url,flush=True)
        if opts.open:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__=="__main__":
    main()
