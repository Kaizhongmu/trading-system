"""Synthetic notices only. No archived records, private pins, or price input."""
from datetime import date, datetime, time, timedelta
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from trading_system import policy_calendar as pc
from trading_system.core import ET, canonical, digest

_SEEN = "2034-01-01T01:00:00-05:00"
_RELEASE = "2030-06-04T12:30:00-04:00"
_URL = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20300604a.htm"


def _notice(joint=False):
    years = "2031 and 2032" if joint else "2031"
    head = ("The Federal Open Market Committee on Tuesday announced its tentative meeting schedule for "
            +years+("." if joint else ":"))
    html = [f'<meta property="og:url" content="{_URL}"><div id="article">',
            '<p class="article__time">June 04, 2030</p>',
            f'<h3 class="title">FOMC announces tentative meeting schedule for {years}</h3>',
            '<p class="releaseTime">For release at 12:30 p.m. EDT',
            f'<p>{head}</p>']
    days = []
    for year in ([2031, 2032] if joint else [2031]):
        if joint:
            html.append(f"<p>For {year}:</p>")
        first = date(year, 1, 1)
        for i in range(8):
            a = first+timedelta(days=(1-first.weekday()) % 7+42*i)
            b = a+timedelta(days=1)
            days.append(b)
            month, other = pc._MONTHS[a.month-1], pc._MONTHS[b.month-1]
            if joint:
                html.append(f"<li>Tuesday, {month} {a.day}, and Wednesday, {other} {b.day}</li>")
            else:
                prefix = "" if month == other else other+" "
                html.append(f"<p>{month} {a.day}-{prefix}{b.day} (Tuesday-Wednesday)</p>")
    html.append("<li>Tuesday, January 4, and Wednesday, January 5, 2033</li>" if joint else
                "<p>January 6-7, 2032 (Tuesday-Wednesday)</p>")
    return ("".join(html)+"</div>").encode(), days


class Notices(TestCase):
    def test_formats_and_cross_month(self):
        for joint in (False, True):
            html, days = _notice(joint)
            parsed = pc._parse(html, _URL, _RELEASE)
            self.assertEqual([d for group in parsed.values() for d in group], days)
        self.assertEqual(pc._pair("September 30-October 1 (Tuesday-Wednesday)", 2031, False),
                         date(2031, 10, 1))

    def test_untrusted_labels_and_pairs(self):
        html, _ = _notice()
        for before, after in [(b"12:30", b"12:31"), (b"12:30", b"12"), (b"EDT", b"EST"),
                              (b"Tuesday-Wednesday", b"Monday-Tuesday"),
                              (b"June 04", b"June 05"), (b"2031", b"2033"),
                              (b'og:url', b'other'),
                              (b'id="article"', b'id="footer"'),
                              (b'</div>', b'<p>May 6-7 (Tuesday-Wednesday)</p></div>')]:
            with self.subTest(change=after), self.assertRaises(ValueError):
                pc._parse(html.replace(before, after, 1), _URL, _RELEASE)
        for stamp in ("2030-06-04T16:30:00Z", "2030-06-04T12:30:01-04:00"):
            with self.assertRaises(ValueError):
                pc._parse(html, _URL, stamp)

    def setUp(self):
        self.directory = Path("/example.invalid")
        self.files = {}
        html, days = _notice()
        events = [d.isoformat() for d in days]
        self.market = []
        for day in days:
            for d in (day-timedelta(days=1), day):
                previous = (self.market[-1]["session_date"] if self.market else
                            (d-timedelta(days=1)).isoformat())
                self.market.append(dict(session_date=d.isoformat(), previous_session=previous,
                                        session_type="regular",
                                        open_at=datetime.combine(d, time(9, 30), ET).isoformat(),
                                        close_at=datetime.combine(d, time(16), ET).isoformat()))
        self.method = dict(start=self.market[0]["session_date"], end=events[-1], days=len(self.market),
                           exception=events[3], events=len(events)-1, clock=ET.key)

        def add(ref, url, body):
            self.files[ref+".raw"] = body
            kind = "application/pdf" if url.endswith(".pdf") else "text/html"
            meta = canonical(dict(status="OK", exit=0, source=url, real_time=False,
                                  raw=digest(body), size=len(body), kind="historical_document",
                                  labels=["content-type: "+kind], started=_SEEN, observed=_SEEN))
            self.files[ref+".json"] = meta
            return digest(meta)

        ref = "fed20300604a"
        self.primary = dict(ref=ref, year=2031, source=_URL, release=_RELEASE, events=events,
                            issuer="Board of Governors", scope="tentative dates only", received_live=False,
                            public_after="2030-06-04T12:31:00-04:00", observed=_SEEN, sha256=digest(html),
                            record=add(ref, _URL, html))
        extra = {}
        for i, ref in enumerate(("fed20300101a", "fed20300102a", "press20300103", "press20300104")):
            url = (pc._HOST+"newsevents/pressreleases/monetary"+ref[3:]+".htm" if i < 2 else
                   pc._HOST+"mediacenter/files/FOMCpresconf"+ref[5:]+".pdf")
            body = ref.encode()
            extra[ref] = dict(precision="minute" if i == 1 else "date", numerical=False, observed=_SEEN,
                              url=url, raw=digest(body), metadata=add(ref, url, body))
        self.index = dict(schema="ARCHIVAL_SCHEDULE_ONLY_1", calendar=ET.key, through=events[-1],
                          corrected=events[3], status="excluded, verify separately", day_credit=0,
                          clock_from_news=False, first_seen_realtime=False, individual_direction=False,
                          orders=False, production=False, basis=[self.primary], extra=extra,
                          update_evidence="unverified time")

    def _run(self, registered=_SEEN):
        self.files["index"] = canonical(self.index)

        def read(path, pin):
            self.assertEqual(path.parent, self.directory)
            body = self.files[path.name]
            if digest(body) != pin:
                raise ValueError("INPUT_PIN")
            return body

        with patch.object(pc, "METHOD", self.method), patch.object(pc, "private_read", read), \
                patch.object(pc, "private_dir", lambda path: path):
            return pc.load(source=self.directory/"index", source_pin=digest(self.files["index"]),
                           documents=self.directory, registered_at=registered, market=self.market)

    def test_quarantine_and_minute_end(self):
        result = self._run()
        self.assertEqual(list(result), self.primary["events"])
        for day, row in result.items():
            self.assertEqual(row, dict(source=self.primary["sha256"], public_after=self.primary["public_after"],
                                       status="quarantine" if day == self.method["exception"] else "scheduled"))

    def test_pin_calendar_and_clock_rejections(self):
        for obj, key, bad in [
            (self.primary, "events", self.primary["events"][1:]),
            (self.primary, "public_after", _RELEASE), (self.primary, "release", None),
            (self.primary, "year", 2032), (self.primary, "received_live", True),
            (self.files, "press20300104.raw", b"changed"), (self.files, "fed20300604a.json", b"{}"),
            (self.index, "corrected", self.primary["events"][0]),
            (self.index["extra"]["press20300103"], "numerical", True),
            (self.market[-1], "previous_session", self.market[0]["session_date"]),
            (self.market[-1], "session_type", "early_close"),
        ]:
            with self.subTest(key=key), patch.dict(obj, {key: bad}), self.assertRaises(ValueError):
                self._run()
        with self.assertRaises(ValueError):
            self._run("2033-12-31T23:59:00-05:00")
