"""In-memory HTTP and private temporary observation fixtures. No listen or network."""
from datetime import datetime, timedelta
from http.client import HTTPResponse
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import gzip

from desktop import browser_desk as desk
from trading_system.core import ET,canonical,digest


class Wire:
    def __init__(self,body):
        self.body=body
        self.sent=bytearray()

    def makefile(self,*_):
        return BytesIO(self.body)

    def sendall(self,data):
        self.sent.extend(data)


class BrowserDesk(TestCase):
    def request(self,path="/",method="GET",host="127.0.0.1:4321",more="",valid=True,clock=None,until=None):
        now=datetime.now(ET)
        raw=b"example"
        pair=(raw,gzip.compress(raw))
        srv=SimpleNamespace(authority="127.0.0.1:4321",
                            resources={"/":pair,"/research.json":pair,"/sessions.json":pair},
                            clock=clock or (lambda now:dict(held=0)),
                            valid=(now-timedelta(days=2),until or now+timedelta(days=1 if valid else -1)))
        wire=Wire(f"{method} {path} HTTP/1.1\r\nHost: {host}\r\n{more}\r\n".encode())
        desk.Handler(wire,("127.0.0.1",0),srv)
        answer=HTTPResponse(Wire(wire.sent),method=method)
        answer.begin()
        return answer.status,answer.headers,answer.read()

    def test_read_only_origin(self):
        self.assertEqual(self.request()[0],200)
        self.assertEqual(self.request(method="HEAD")[2],b"")
        self.assertEqual(self.request(method="POST")[0],501)
        self.assertEqual(self.request(host="invalid.example")[0],403)
        self.assertEqual(self.request(more="Origin: https://example.org\r\n")[0],403)
        for path in ("/clock.json","/research.json"):
            self.assertEqual(self.request(path,more="Sec-Fetch-Site: cross-site\r\n")[0],403)
        headers="Sec-Fetch-Site: cross-site\r\nSec-Fetch-Dest: document\r\nSec-Fetch-Mode: navigate\r\n"
        self.assertEqual(self.request(more=headers)[0],200)
        self.assertEqual(self.request("/research.json",more=headers)[0],403)

    def test_expiry_and_attachment_boundary(self):
        for path in ("/manifest.json","/../","//research.json","/research.json?file=x"):
            self.assertEqual(self.request(path)[0],404)
        self.assertEqual(self.request("/research.json",valid=False)[0],410)
        self.assertEqual(self.request(valid=False)[0],410)
        status,h,b=self.request(more="Accept-Encoding: gzip, br\r\n")
        self.assertEqual((status,gzip.decompress(b)),(200,b"example"))
        self.assertEqual(h["Cache-Control"],"no-store")
        self.assertIn("frame-ancestors 'none'",h["Content-Security-Policy"])
        self.assertEqual(h["Cross-Origin-Resource-Policy"],"same-origin")

    def test_failed_clock_clears(self):
        def fail(now):
            raise ValueError("private")
        self.assertEqual(self.request("/clock.json",clock=fail)[::2],(503,b""))
        self.assertEqual(self.request("/clock.json")[2],canonical(dict(held=0)))

    def test_closed_summary_expiry_is_server_bound(self):
        limit = (datetime.now(ET)+timedelta(days=1)).replace(microsecond=123999)
        header = "X-Session-Expires-Ms"
        for method in ("HEAD","GET"):
            status,headers,_ = self.request("/sessions.json",method=method,until=limit)
            self.assertEqual(status,200)
            self.assertEqual(headers[header],str(int(limit.timestamp())*1000+123))
        for path in ("/clock.json","/","/research.json"):
            self.assertNotIn(header,self.request(path)[1])
        for extra in ({"valid":False},{"more":"Sec-Fetch-Site: cross-site\r\n"}):
            status,headers,body = self.request("/sessions.json",**extra)
            self.assertIn(status,(403,410))
            self.assertNotIn(header,headers)
            self.assertNotIn(b"example",body)

    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.out=self.root/"逐格"
        self.out.mkdir(mode=0o700)
        self.start=datetime(2024,3,8,9,32,tzinfo=ET)
        self.grid=[(self.start+timedelta(minutes=i*2)).isoformat() for i in range(2)]
        self.pin=self.write(self.root/"起点-01.json",dict(grid=self.grid,production=False,orders=False,day_credit=0))

    @staticmethod
    def write(path,obj):
        raw=canonical(obj)
        path.write_bytes(raw)
        path.chmod(0o600)
        return digest(raw)

    def row(self,**changes):
        item=dict(n=1,previous=self.pin,slot=self.grid[0],observed=self.grid[0],credit=0,
                  emitted=0,status="STOPPED",this_grid=4,from_close=0,
                  codes={"NO_VALIDATED_SLOT_MODEL":4},coverage=dict(expected=4,withheld=4,missing=0),
                  at=self.grid[0],posted=self.grid[0],sealed=self.grid[0],
                  returned=self.grid[0],audited=self.grid[0],over10=False,over20=False)
        return self.write(self.out/"001.json",dict(item,**changes))

    def test_checked_stopped_late_and_missed(self):
        def at(offset):
            return desk.read_clock(self.root,self.pin,self.start+timedelta(seconds=offset))
        self.assertEqual(at(-1)["state"],"waiting")
        link=self.row()
        self.assertEqual((at(3)["held"],at(3)["issued"]),(4,0))
        self.assertEqual(at(140)["state"],"active")
        self.assertEqual(at(141)["state"],"late")
        self.write(self.out/"002.json",dict(n=2,previous=link,slot=self.grid[1],observed=self.grid[1],
                   credit=0,emitted=0,status="SPACE_GUARD"))
        self.assertEqual((at(141)["state"],at(141)["missing"]),("closed",1))

    def test_no_stale_or_unsupported_forecast(self):
        for changes in (dict(credit=1),dict(emitted=True),dict(previous="broken"),
                        dict(credit=False),dict(emitted=False),dict(over10=0),dict(n=True),
                        dict(codes={"unknown":3}),dict(over10=True),dict(this_grid=2),
                        dict(audited=self.grid[1]),dict(sealed=self.grid[1]),dict(from_close=20)):
            self.row(**changes)
            with self.assertRaises(ValueError):
                desk.read_clock(self.root,self.pin,self.start)

    def test_unobserved_is_disjoint_from_receipts(self):
        for status in ("SPACE_GUARD","NOT_OBSERVED_BY_DEADLINE"):
            self.row(status=status)
            with self.assertRaises(ValueError):
                desk.read_clock(self.root,self.pin,self.start)
            gap=dict(n=1,previous=self.pin,slot=self.grid[0],observed=self.grid[0],
                     credit=0,emitted=0,status=status)
            for key in desk.RECEIPT:
                self.write(self.out/"001.json",{**gap,key:0})
                with self.assertRaises(ValueError):
                    desk.read_clock(self.root,self.pin,self.start)
            self.write(self.out/"001.json",gap)
            d=desk.read_clock(self.root,self.pin,self.start+timedelta(seconds=30))
            self.assertEqual((d["state"],d["missing"],d["held"],d["reasons"]),("gap",1,0,[]))

    def test_clock_gap_and_pin(self):
        self.row()
        with self.assertRaises(ValueError):
            desk.read_clock(self.root,"0"*64,self.start)
        (self.out/"001.json").rename(self.out/"002.json")
        with self.assertRaises(ValueError):
            desk.read_clock(self.root,self.pin,self.start)

    def test_launcher_parent_and_symlinks(self):
        cfg=self.root/"local.json"
        self.write(cfg,dict(port=8765))
        self.assertEqual(desk.settings(self.out/".."/cfg.name),dict(port=8765))
        link=self.root/"alias"
        link.symlink_to(cfg)
        with self.assertRaises(OSError):
            desk.settings(link)

    def test_existing_service_must_match_clock_and_all_resources(self):
        assets={"/":b"top","/styles.css":b"main"}
        clock=lambda now:dict(checked=4)
        payloads={**assets,"/clock.json":canonical(clock(None))}
        with patch.object(desk.http.client,"HTTPConnection") as conn:
            session=conn.return_value
            reply=session.getresponse.return_value
            reply.status=200
            reply.read.side_effect=lambda n:payloads[session.request.call_args[0][1]][:n]
            self.assertTrue(desk.existing_desk(4000,assets,clock))
            for key in payloads:
                payloads[key]+=b"Z"
                self.assertFalse(desk.existing_desk(4000,assets,clock))
                payloads[key]=payloads[key][:-1]
            self.assertTrue(session.close.called)
