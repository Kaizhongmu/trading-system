"""GOV.UK press releases. An index hit permits one bounded read, never a vote."""
from collections import Counter
import re
import subprocess
import time

from ..core import check, decode, digest, instant
from .buyer_statement import statement, timestamp
from .news_demand import group
from .research_evidence import direction_start, packet_reference, ref, text

_SITE = "https://www.gov.uk"
_INDEX = (_SITE + "/api/search.json?filter_content_store_document_type=press_release"
          "&order=-public_timestamp&count=150&fields=link,title,public_timestamp,description,organisations")
_CONTENT = _SITE + "/api/content"
_PATH = re.compile(r"/government/news/[a-z0-9-]{1,240}")
_MAX = 1_500_000
_BODIES = 8
# Rank only observable actions across all departments. No industries, issuers or holdings.
_ACTION = re.compile(
    r"\b(?:contract|procured|purchased|signed|awarded|deployed|rolled[- ]out|expanded|"
    r"installed|entered service|now (?:in use|operational)|cancelled|terminated)\b", re.I)
_ERRORS = (ValueError, KeyError, TypeError, OverflowError, AttributeError, AssertionError)
_REASONS = {"TLS": "证书核验失败", "HTTP": "原站请求未成功", "TRANSPORT": "未收到响应",
            "SIZE": "来源大小不合", "FORMAT": "原件格式不符", "INDEX": "索引不可解析",
            "CLOCK": "发布日期或修订时间不合", "ORIGIN": "原文身份不符或已撤回",
            "PUBLISHER": "买方发布主体不唯一或无法验证", "BODY": "缺少可用正文"}


def fetch(url):
    check(url == _INDEX or url.startswith(_CONTENT) and _PATH.fullmatch(url[len(_CONTENT):]), "ORIGIN")
    cmd = ["/usr/bin/curl", "-q", "--silent", "--globoff", "--proto", "=https",
           "--connect-timeout", "3", "--max-time", "7", "--max-filesize", str(_MAX),
           "--write-out", r"\n%{http_code}", "--url", url]
    try:
        response = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, timeout=8, env={"LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("TRANSPORT") from None
    check(response.returncode not in (35, 51, 58, 60, 77, 83, 90, 91), "TLS")
    check(response.returncode == 0, "TRANSPORT")
    raw, _, code = response.stdout.rpartition(b"\n")
    check(code == b"200", "HTTP")
    return raw


def _targets(index, since, at):
    rows = index.get("results")
    check(type(rows) is list and len(rows) <= 150, "INDEX")
    paths = {}
    for row in rows:
        try:
            path = row["link"]
            if (not _PATH.fullmatch(path) or not since <= timestamp(row["public_timestamp"]) <= instant(at)
                    or not text(row["title"])):
                continue
            lead = row["title"] + " " + (row.get("description") or "")
            if _ACTION.search(lead):
                paths[path] = None
        except _ERRORS:
            continue
    return len(rows), list(paths)


def collect(home, started, weeks, clock, read):
    """Keep the response bytes and actual local receipt clocks, in request order."""
    from .public_discovery import _save

    receipts = []
    since = direction_start(started, weeks)
    paths = []
    for i in range(1 + _BODIES):
        if i > len(paths):
            break
        url = _CONTENT + paths[i - 1] if i else _INDEX
        if i and read is fetch:
            time.sleep(.12)  # One sequential client below the Content API request cap.
        seen = None
        try:
            raw = read(url)
            seen = clock()
            check(type(raw) is bytes and 0 < len(raw) <= _MAX, "SIZE")
            obj = decode(raw)
            if not i:
                _, paths = _targets(obj, since, seen)
            receipts.append(dict(url=url, observed_at=seen, sha256=_save(home, raw)))
        except (OSError, *_ERRORS) as exc:
            if not i:
                paths = []
            reason = str(exc) if str(exc) in _REASONS else "TRANSPORT" if isinstance(exc, OSError) else "FORMAT"
            receipts.append(dict(url=url, observed_at=seen or clock(), error=reason))
    return receipts


def rebuild(home, receipts, started, weeks, at, after):
    """Re-derive the exact eligible reads from the index. Never fetch during review."""
    since = direction_start(started, weeks)
    last = instant(after)
    check(type(receipts) is list and 1 <= len(receipts) <= 1 + _BODIES, "NEWS_COUNT")
    indexed = opened = quotes = 0
    paths, events, failed = [], [], Counter()
    for i, record in enumerate(receipts):
        check(i <= len(paths) and record["url"] == (_CONTENT + paths[i-1] if i else _INDEX),
              "NEWS_ORIGIN")
        seen = record["observed_at"]
        check(last <= instant(seen) <= instant(at), "NEWS_CLOCK")
        last = instant(seen)
        if "error" in record:
            check(set(record) == {"error", "url", "observed_at"} and record["error"] in _REASONS, "NEWS_ERROR")
            failed[record["error"]] += 1
            continue
        key = record["sha256"]
        check(set(record) == {"sha256", "url", "observed_at"} and packet_reference(key), "NEWS_KEY")
        raw = (home / (key + ".json")).read_bytes()
        check(len(raw) <= _MAX and digest(raw) == key, "NEWS_CHANGED")
        obj = decode(raw)
        if not i:
            indexed, paths = _targets(obj, since, seen)
            continue
        opened += 1
        try:
            event = statement(obj, _SITE + paths[i-1], key, since, seen)
            quotes += event["quotes_excluded"]
            events.append(event)
        except _ERRORS as exc:
            failed[str(exc) if str(exc) in _REASONS else "FORMAT"] += 1
    check(len(receipts) == 1 + min(len(paths), _BODIES), "NEWS_SCOPE")
    directions, counts, gaps = group(events, since=since.isoformat(), at=at)
    if len(paths) > _BODIES:
        gaps.append(f"限量读取 {_BODIES} 篇，另有 {len(paths) - _BODIES} 条线索未读。")
    if not paths and not failed:
        gaps.append("本次索引在日期范围内没有可跟进的采购、扩容或上线线索。")
    if quotes:
        gaps.append(f"隔离引语及转述 {quotes} 段，不作为需求方证据。")
    gaps.extend(f"{_REASONS[k]} {n} 项。" for k, n in sorted(failed.items()))
    summary = dict(indexed=indexed, leads=len(paths), opened=opened, accepted=counts["projects"],
                   quotes_excluded=quotes,
                   observations=len(directions), observed_at=receipts[-1]["observed_at"],
                   **counts, gaps=gaps, sources=ref(receipts))
    return dict(summary, version=ref(summary)), directions
