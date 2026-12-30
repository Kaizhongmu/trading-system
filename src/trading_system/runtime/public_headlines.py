"""Bounded public RSS indexes for Web Search. No article requests or automatic evidence."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
import re
import subprocess
from urllib.parse import urlsplit
from xml.etree import ElementTree

from ..core import ET, canonical, check, digest, instant
from .research_evidence import direction_start, ref
from .research_sources import _lead, reference

# Publisher, endpoint, expected RSS channel title, exact article host, permitted sections.
_FEEDS = (
    ("Forbes", "https://www.forbes.com/business/feed/", "Forbes - Business",
     "www.forbes.com", ("/sites/", "/business/")),
    ("Bloomberg", "https://www.bloomberg.com/feeds/markets/news.rss", "Bloomberg Markets",
     "www.bloomberg.com", ("/news/", "/opinion/")),
    ("The Wall Street Journal", "https://feeds.content.dowjones.io/public/rss/WSJcomUSBusiness",
     "WSJ.com: US Business", "www.wsj.com", ("/",)),
    ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories",
     "MarketWatch.com - Top Stories", "www.marketwatch.com", ("/story/", "/livecoverage/")),
)
_LIMIT = 1024 * 1024
_PER_SOURCE = 4


def _now():
    return datetime.now(ET).isoformat()


def _fetch(url):
    check(url in {f[1] for f in _FEEDS}, "RSS_SOURCE")
    cmd = ["/usr/bin/curl", "-q", "--silent", "--globoff", "--proto", "=https",
           "--max-redirs", "0", "--connect-timeout", "4", "--max-time", "9",
           "--max-filesize", str(_LIMIT), "--write-out", r"\n%{http_code}", "--url", url]
    try:
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=11, env={"LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("SEARCH_FAILED") from None
    check(result.returncode not in (35, 51, 58, 60, 77, 83, 90, 91), "RSS_TLS")
    check(result.returncode == 0, "SEARCH_FAILED")
    raw, _, status = result.stdout.rpartition(b"\n")
    check(status not in (b"401", b"403", b"429"), "SEARCH_BLOCKED")
    check(status == b"200", "RSS_STATUS")
    return raw


def _items(raw, expected):
    check(type(raw) is bytes and 0 < len(raw) <= _LIMIT, "RSS_SIZE")
    xml = raw.decode("utf-8-sig")
    check("\0" not in xml and not re.search(r"<!\s*(DOCTYPE|ENTITY)", xml, re.I), "RSS_XML")
    root = ElementTree.fromstring(xml)
    check(root.tag == "rss" and len(root.findall("channel")) == 1
          and root.findtext("channel/title") == expected, "RSS_CHANNEL")
    return root.findall("channel/item")


def _scan(feed, since, clock, fetch):
    publisher, url, expected, host, prefixes = feed
    started = clock()
    info = dict(publisher=publisher, url=url, started_at=started, received=0, leads=0)
    try:
        raw = fetch(url)
        seen = clock()
        info["observed_at"] = seen
        items = _items(raw, expected)
    except (OSError, ValueError, ElementTree.ParseError) as exc:
        reason = str(exc) if str(exc) in {
            "RSS_TLS", "RSS_STATUS", "RSS_CHANNEL", "RSS_XML", "RSS_SIZE",
            "SEARCH_FAILED", "SEARCH_BLOCKED",
        } else "SEARCH_UNREADABLE"
        info.setdefault("observed_at", clock())
        return [], dict(info, status=reason)
    check(instant(started) <= instant(seen), "RSS_CLOCK")
    info.update(sha256=digest(raw), received=len(items))
    skipped, leads, urls = Counter(), [], set()
    for item in items:
        if len(leads) >= _PER_SOURCE:
            break
        title = " ".join((item.findtext("title") or "").split())
        link = (item.findtext("link") or "").strip()
        if not (0 < len(title) <= 1500 and title.isprintable()):
            skipped["INVALID_TITLE"] += 1
            continue
        try:
            when = parsedate_to_datetime(item.findtext("pubDate") or "")
            check(when.tzinfo is not None and since <= when <= instant(seen), "RSS_DATE")
            stamp = when.astimezone(ET).isoformat()
        except (ValueError, TypeError, OverflowError):
            skipped["INVALID_OR_OUTSIDE_WINDOW"] += 1
            continue
        if not reference(link):
            skipped["NO_DIRECT_LINK"] += 1
            continue
        parsed = urlsplit(link)
        if parsed.netloc != host or not parsed.path.startswith(prefixes) or parsed.path == "/":
            skipped["SEARCH_SITE_MISMATCH"] += 1
            continue
        if link in urls:
            skipped["DUPLICATE_URL"] += 1
            continue
        urls.add(link)
        lead = _lead(publisher, title, link, "Breaking", started, seen)
        # RSS dates may describe updates rather than the original publication.
        leads.append(dict(lead, index_at=stamp, index_url=url, index_sha256=info["sha256"]))
    status = "index" if leads else ("NO_HITS" if not items else "NO_ELIGIBLE_LINKS")
    return leads, dict(info, status=status, leads=len(leads), skipped=dict(skipped))


def collect(home, *, weeks=3, clock=_now, fetch=_fetch):
    """Save a private metadata receipt only. Caller deduplicates before Feed.put."""
    check(type(weeks) is int and 1 <= weeks <= 52, "FREQUENCY")
    folder = Path(home)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    start = clock()
    since = direction_start(start, weeks)
    with ThreadPoolExecutor(max_workers=4) as pool:
        scans = list(pool.map(lambda f: _scan(f, since, clock, fetch), _FEEDS))
    at = clock()
    records, sources, gaps = [], [], []
    for leads, info in scans:
        check(instant(start) <= instant(info["started_at"]) <= instant(info["observed_at"])
              <= instant(at), "RSS_CLOCK")
        sources.append(info)
        records.extend(leads)
        if info["status"] != "index":
            gaps.append(info["publisher"] + "/" + info["status"])
    coverage = dict(sources=sources, start=since.isoformat(), leads=len(records),
                    per_source_limit=_PER_SOURCE, bodies=0)
    result = dict(at=at, records=records, coverage=coverage, gaps=gaps)
    packet = dict(result, version=ref(result))
    path = folder / (packet["version"] + ".json")
    try:
        with path.open("xb") as out:
            out.write(canonical(packet))
    except FileExistsError:
        check(path.read_bytes() == canonical(packet), "RSS_RECEIPT_CONFLICT")
    return packet
