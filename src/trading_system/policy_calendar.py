"""HIST-22. Reconstruct scheduled dates from pinned archival copies, never release outcomes."""
from datetime import date, datetime, time, timedelta
from html.parser import HTMLParser
from pathlib import Path
import re

from .core import ET, check, decode, instant
from .policy_windows import METHOD
from .shadow_exchange import private_dir, private_read

_DAY = timedelta(days=1)
_MONTHS = ("January February March April May June July August September October "
           "November December").split()
_DAYS = "Monday Tuesday Wednesday Thursday Friday Saturday Sunday".split()
_HOST = "https://www.federalreserve.gov/"


def _pin(value):
    check(type(value) is str and re.fullmatch("[0-9a-f]{64}", value), "POLICY_PIN")
    return value


def _document(root, ref, url, metadata, raw, observed, registered):
    """Do not use HTTP or local collection times as historical release times."""
    pdf = re.fullmatch(r"press[0-9]{8}", ref)
    check(pdf or re.fullmatch(r"fed[0-9]{8}[a-z]", ref), "POLICY_REF")
    expected = ("mediacenter/files/FOMCpresconf"+ref[5:]+".pdf" if pdf else
                "newsevents/pressreleases/monetary"+ref[3:]+".htm")
    check(url == _HOST+expected, "POLICY_URL")
    record = decode(private_read(root/(ref+".json"), _pin(metadata)))
    body = private_read(root/(ref+".raw"), _pin(raw))
    content = "application/pdf" if pdf else "text/html"
    check(record["kind"] == "historical_document" and record["status"] == "OK"
          and type(record["exit"]) is int and record["exit"] == 0 and record["real_time"] is False
          and record["source"] == url and record["raw"] == raw
          and type(record["size"]) is int and record["size"] == len(body) > 0
          and ["content-type: "+content] == [x for x in record["labels"] if x.startswith("content-type:")]
          and record["observed"] == observed
          and instant(record["started"]) <= instant(observed) <= registered, "POLICY_DOCUMENT")
    return body


class _Page(HTMLParser):
    """Collect only the announcement fields and plain schedule paragraphs/list items."""
    def __init__(self, body):
        super().__init__()
        self.urls, self.fields, self.lines = [], {}, []
        self.current = None
        self.article_depth = self.articles = 0
        self.feed(body.decode("utf-8"))
        self.close()
        check(self.articles == 1 and self.article_depth == 0, "POLICY_ARTICLE")

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if tag == "meta" and attr.get("property") == "og:url":
            self.urls.append(attr.get("content"))
        if tag == "div":
            if attr.get("id") == "article":
                self.articles += 1
                self.article_depth = 1
            elif self.article_depth:
                self.article_depth += 1
        self.current = (tag, attr.get("class")) if self.article_depth else None

    def handle_endtag(self, tag):
        if tag == "div" and self.article_depth:
            self.article_depth -= 1
        self.current = None

    def handle_data(self, text):
        if not self.current or not text.strip():
            return
        tag, name = self.current
        if self.current in (("p", "article__time"), ("p", "releaseTime"), ("h3", "title")):
            check(name not in self.fields, "POLICY_DUPLICATE")
            self.fields[name] = text.strip()
        elif tag in ("p", "li") and name is None:
            self.lines.append(text.strip())


def _pair(line, year, joint):
    if joint:
        match = re.fullmatch(r"([A-Za-z]+), ([A-Za-z]+) (\d{1,2}), and "
                             r"([A-Za-z]+), ([A-Za-z]+) (\d{1,2})", line)
        check(match, "POLICY_PAIR")
        wd1, m1, d1, wd2, m2, d2 = match.groups()
    else:
        match = re.fullmatch(r"([A-Za-z]+) (\d{1,2})-(?:([A-Za-z]+) )?(\d{1,2}) "
                             r"\(([A-Za-z]+)-([A-Za-z]+)\)", line)
        check(match, "POLICY_PAIR")
        m1, d1, m2, d2, wd1, wd2 = match.groups()
    first = date(year, _MONTHS.index(m1)+1, int(d1))
    second = date(year, _MONTHS.index(m2 or m1)+1, int(d2))
    check(first+_DAY == second and second.weekday() < 5 and
          (_DAYS[first.weekday()], _DAYS[second.weekday()]) == (wd1, wd2), "POLICY_WEEKDAY")
    return second


def _parse(body, url, release):
    page = _Page(body)
    stamp = instant(release).astimezone(ET)
    check(page.urls == [url] and release == stamp.isoformat() and stamp.second == stamp.microsecond == 0
          and page.fields["article__time"] == f"{_MONTHS[stamp.month-1]} {stamp.day:02}, {stamp.year}"
          and page.fields["releaseTime"] == (
              f"For release at {stamp.hour%12 or 12}:{stamp.minute:02} "
              f"{'a' if stamp.hour < 12 else 'p'}.m. {stamp.tzname()}"), "POLICY_RELEASE")
    title = re.fullmatch(r"(?:Federal Open Market Committee|FOMC) announces (?:its )?"
                         r"tentative meeting schedule for (\d{4})(?: and (\d{4}))?", page.fields["title"])
    check(title, "POLICY_TITLE")
    years = [int(y) for y in title.groups() if y]
    joint = len(years) == 2
    check(years == list(range(stamp.year+1, stamp.year+1+len(years))), "POLICY_YEAR")
    headline = ("The Federal Open Market Committee on "+_DAYS[stamp.weekday()]+
                " announced its tentative meeting schedule for "+
                " and ".join(map(str, years))+("." if joint else ":"))
    check(page.lines.count(headline) == 1, "POLICY_HEADLINE")
    lines = iter(page.lines[page.lines.index(headline)+1:])
    calendar = {}
    for year in years:
        if joint:
            check(next(lines) == f"For {year}:", "POLICY_HEADING")
        days = [_pair(next(lines), year, joint) for _ in range(8)]
        check(days == sorted(set(days)), "POLICY_ORDER")
        calendar[year] = days
    # A separately labelled January meeting belongs to the next notice.
    tail = next(lines)
    marker = f", {years[-1]+1}"
    check(tail.count(marker) == 1 and _pair(tail.replace(marker, ""), years[-1]+1, joint).month in (1, 2),
          "POLICY_TAIL")
    check(not any(re.match(r"(?:For \d{4}:|[A-Z][a-z]+(?:, [A-Z][a-z]+)? \d)", x)
                  for x in lines), "POLICY_EXTRA")
    return calendar


def _market(market):
    check(len(market) == METHOD["days"] and market[0]["session_date"] == METHOD["start"]
          and market[-1]["session_date"] == METHOD["end"], "POLICY_RANGE")
    sessions = {}
    prior = None
    for row in market:
        key, kind = row["session_date"], row["session_type"]
        day = date.fromisoformat(key)
        end = time(16) if kind == "regular" else time(13)
        check(key == day.isoformat() and day.weekday() < 5 and kind in ("regular", "early_close")
              and instant(row["open_at"]) == datetime.combine(day, time(9, 30), ET)
              and instant(row["close_at"]) == datetime.combine(day, end, ET)
              and row["previous_session"] < key and (prior is None or row["previous_session"] == prior),
              "POLICY_MARKET")
        prior = key
        sessions[key] = row
    return sessions


def _load(source, source_pin, documents, registered_at, market):
    registered = instant(registered_at)
    table = decode(private_read(Path(source), _pin(source_pin)))
    root = private_dir(Path(documents))
    sessions = _market(market)
    until = date.fromisoformat(METHOD["end"])
    check(table["schema"] == "ARCHIVAL_SCHEDULE_ONLY_1" and table["calendar"] == METHOD["clock"]
          and table["through"] == METHOD["end"] and table["corrected"] == METHOD["exception"]
          and table["status"] == "excluded, verify separately"
          and type(table["update_evidence"]) is str and table["update_evidence"].strip()
          and type(table["day_credit"]) is int and table["day_credit"] == 0
          and all(table[k] is False for k in ("clock_from_news", "first_seen_realtime",
                                               "individual_direction", "orders", "production")),
          "POLICY_SCOPE")
    # Context is evidence of ambiguity only. No context document sets a model clock.
    kinds = []
    for ref, item in table["extra"].items():
        check(item["numerical"] is False, "POLICY_CONTEXT")
        _document(root, ref, item["url"], item["metadata"], item["raw"], item["observed"], registered)
        kinds.append(("press" if ref.startswith("press") else "fed", item["precision"]))
    check(sorted(kinds) == [("fed", "date"), ("fed", "minute"), ("press", "date"), ("press", "date")],
          "POLICY_CONTEXT")
    years = list(range(date.fromisoformat(METHOD["start"]).year, until.year+1))
    check([b["year"] for b in table["basis"]] == years, "POLICY_YEARS")
    result, sources = {}, {}
    for b in table["basis"]:
        ref, year = b["ref"], b["year"]
        release = instant(b["release"]).astimezone(ET)
        after = release+timedelta(minutes=1)
        check(type(year) is int and b["issuer"] == "Board of Governors"
              and b["scope"] == "tentative dates only" and b["received_live"] is False
              and ref.startswith("fed"+release.strftime("%Y%m%d")) and ref not in table["extra"]
              and after.isoformat() == b["public_after"] and after <= instant(b["observed"]),
              "POLICY_NOTICE")
        identity = (b["record"], b["sha256"], b["source"], b["observed"], b["release"])
        if ref not in sources:
            body = _document(root, ref, b["source"], b["record"], b["sha256"], b["observed"], registered)
            sources[ref] = identity, _parse(body, b["source"], b["release"])
        recorded, agenda = sources[ref]
        check(identity == recorded and year in agenda, "POLICY_LINK")
        dates = [d for d in agenda[year] if d <= until]
        check(b["events"] == [d.isoformat() for d in dates], "POLICY_DATES")
        for day in dates:
            key, eve = day.isoformat(), day-_DAY
            row = sessions[key]
            check(row["previous_session"] == eve.isoformat() and row["session_type"] == "regular"
                  and after < datetime.combine(eve, time(23, 59), ET), "POLICY_EVE")
            result[key] = dict(status="quarantine" if key == METHOD["exception"] else "scheduled",
                               public_after=b["public_after"], source=b["sha256"])
    expected_years = [year for _, agenda in sources.values() for year in agenda]
    check(expected_years == years, "POLICY_DUPLICATE_YEAR")
    check(METHOD["exception"] in result and len(result) == METHOD["events"]+1, "POLICY_COUNT")
    return result


def load(*, source, source_pin, documents, registered_at, market):
    """Return only the second days and their conservative notice clocks on this locked prefix."""
    try:
        return _load(source, source_pin, documents, registered_at, market)
    except (KeyError, TypeError, IndexError, AttributeError, StopIteration, OverflowError, RecursionError):
        raise ValueError("POLICY_INPUT") from None
