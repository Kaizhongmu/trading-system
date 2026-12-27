"""Read-only local Skill1 inputs. No implicit network, UI, credentials or model calls.

Archive imports are observations. Neither saved leads, search results, SEC
acceptance timestamps nor downloaded HTML attest to a reviewed article.
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timezone
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
import re
import sqlite3
import sys
from urllib.parse import urlsplit

from ..core import canonical, check, decode, digest, instant
from ..news_routes import APPLE, WEB, _MAGAZINES

WEB_TOPICS = (
    "SEC",
    "Issuer IR",
    "Exchange",
    "Breaking",
    "Premarket",
    "DIGITIMES",
    "What's Next 科技早知道",
    "硅谷101",
)
_MAGAZINE_NAMES = {s.casefold(): s for s in _MAGAZINES}
_MAGAZINE_NAMES.update({"wall street journal": "The Wall Street Journal"})
_LIMIT = 8 * 1024 * 1024


def _now():
    return datetime.now(timezone.utc).isoformat()


def gap(channel, publisher, reason, *, started_at=None, observed_at=None):
    stamp = observed_at or _now()
    return dict(
        kind="gap",
        channel=channel,
        publisher=publisher,
        reason=reason,
        observed_at=stamp,
        available_at=stamp,
        started_at=started_at,
    )


def read_records(path):
    """Local JSONL, including existing news_routes streams and review sidecars."""
    results = []
    with Path(path).open("rb") as stream:
        for raw in stream:
            if not raw.strip():
                continue
            row = decode(raw)
            if "available_at" not in row or row["available_at"] is None:
                # Observation clock for the queue only. The original missing
                # registration remains explicit and can never pass review.
                seen = row.get("body_seen_at") or row.get("first_seen_at") or row.get("observed_at")
                row.update(
                    available_at=seen or _now(),
                    missing_original_clock=True,
                    registration_at=None,
                    observation_only=True,
                )
            instant(row["available_at"])
            results.append(row)
    return results


def _reader_card(item):
    from .integrity import require_environment

    if item["importMethod"] != "authorized_apple_news_desktop":
        return None
    require_environment(item, "local")
    publisher = _MAGAZINE_NAMES.get(item["publisher"].strip().replace("’", "'").casefold())
    if not publisher:
        return None
    seen = item["capturedAt"]
    instant(seen)
    title = item["originalTitle"]
    check(
        type(title) is str and title.strip() and type(item["id"]) is str and item["id"], "READER_METADATA"
    )
    aid = "reader-" + digest(canonical([item["id"], publisher]))
    # Reader's current payload is mutable. Never backdate its generated
    # translation, estimates, category, or manually provided content.
    return dict(
        channel=APPLE,
        article_id=aid,
        locator=aid,
        revision=1,
        publisher=publisher,
        title=title,
        published_at=None,
        published_text=item.get("publicationTimeText"),
        time_precision="unknown",
        first_seen_at=seen,
        available_at=seen,
        body_seen_at=None,
        evidence_level="lead" if item.get("rawLead") else "headline",
        coverage="partial",
        credibility="media",
        admission="lead",
        method="reader_archive",
        domains=[],
        symbols=[],
    )


def reader_records(path=None, *, since=None, until=None):
    """Read only real desktop cards. Do not open News or alter its read state."""
    begin = _now()
    file = (
        Path(path)
        if path
        else (Path.home() / "Library" / "Application Support" / "AppleNewsAIReaderData" / "Reader.sqlite")
    )
    left = instant(since) if since else None
    right = instant(until or begin)
    rows, bad = [], 0
    try:
        check(file.is_file() and not file.is_symlink(), "READER_UNAVAILABLE")
        with closing(sqlite3.connect(file.absolute().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            for (raw,) in conn.execute("SELECT ZPAYLOAD FROM ZARTICLE WHERE ZISTEST=0"):
                try:
                    card = _reader_card(decode(raw))
                    if card:
                        seen = instant(card["first_seen_at"])
                        if (not left or left <= seen) and seen <= right:
                            rows.append(card)
                except (AttributeError, KeyError, TypeError, ValueError):
                    bad += 1
    except (OSError, sqlite3.Error, ValueError):
        return [gap(APPLE, "Reader", "READER_UNAVAILABLE", started_at=begin)]
    if bad:
        rows.append(dict(gap(APPLE, "Reader", "READER_ROW_INVALID", started_at=begin), count=bad))
    if not rows:
        rows.append(gap(APPLE, "Reader", "NO_SAVED_CARDS", started_at=begin))
    return rows


def _https(url):
    check(type(url) is str and url.isascii() and not re.search(r"[\s\\\x00-\x1f]", url), "PUBLIC_URL")
    u = urlsplit(url)
    check(
        u.scheme == "https"
        and u.hostname
        and u.username is None
        and u.password is None
        and u.port in (443, None)
        and not u.fragment,
        "PUBLIC_URL",
    )
    return u


def reference(url, channel=WEB):
    """Only a user click can open an external source. No network request here."""
    try:
        u = _https(url)
        host = u.hostname
        check(
            len(url) <= 1500
            and u.netloc == host
            and not u.query
            and "?" not in url
            and "#" not in url
            and re.fullmatch(r"[a-z0-9][a-z0-9.-]*[.][a-z]{2,24}", host)
            and all(
                re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in host.split(".")
            )
            and not any(part.startswith("xn--") for part in host.split("."))
            and not host.endswith(
                (".local", ".internal", ".test", ".invalid", ".localhost", ".onion", ".lan", ".arpa")
            )
            and not re.search(
                r"(?:^|/)(?:login|logout|signin|auth|token|password|account|private)(?:/|$)", u.path, re.I
            )
            and not any(
                token in u.path.lower()
                for token in (
                    "//",
                    "..",
                    "@",
                    ";",
                    "=",
                    "%",
                )
            )
            and re.fullmatch(r"[A-Za-z0-9_./~+-]*", u.path),
            "PRIVATE_REFERENCE",
        )
        if channel == APPLE:
            check(host == "apple.news" and re.fullmatch(r"/[A-Za-z0-9_-]+", u.path), "APPLE_REFERENCE")
        return dict(host=host, url=url)
    except (AttributeError, TypeError, ValueError):
        return None


def _lead(publisher, title, url, topic, started, seen, *, tier="secondary", method="web_search"):
    _https(url)
    check(type(title) is str and title.strip(), "SOURCE_TITLE")
    return dict(
        channel=WEB,
        article_id=digest(canonical([publisher, url, title])),
        locator=url,
        source_url=url,
        publisher=publisher,
        revision=1,
        title=title,
        credibility=tier,
        evidence_level="title_or_snippet",
        coverage="partial",
        admission="lead",
        time_precision="unknown",
        published_at=None,
        body_seen_at=None,
        started_at=started,
        first_seen_at=seen,
        available_at=seen,
        method=method,
        topic=topic,
        domains=[],
        symbols=[],
    )


def search_records(search, topics=WEB_TOPICS):
    """Subscription callback supplied by the host. No private symbols in queries.

    search(topic) returns iterable of {publisher,title,url} metadata only.
    Failure of one request leaves all other receipts intact.
    """
    out = []
    for topic in topics:
        check(topic in WEB_TOPICS, "PUBLIC_TOPIC")
        start = _now()
        if search is None:
            out.append(gap(WEB, topic, "SEARCH_NOT_CONNECTED", started_at=start))
            continue
        try:
            hits = list(search(topic))
            seen = _now()
            if not hits:
                out.append(gap(WEB, topic, "NO_HITS", started_at=start, observed_at=seen))
            for hit in hits:
                out.append(_lead(hit["publisher"], hit["title"], hit["url"], topic, start, seen))
        except (OSError, HTTPException, RuntimeError, TypeError, KeyError, ValueError):
            out.append(gap(WEB, topic, "SEARCH_FAILED", started_at=start))
    return out


def _system_sec(url, agent, limit):
    """Apple's signed system curl uses system TLS trust. No fallback, config, cookies or redirects."""
    import subprocess

    # Do not put the operator's contact on the command line or in the environment.
    cmd = [
        "/usr/bin/curl",
        "-q",
        "--silent",
        "--fail",
        "--globoff",
        "--proto",
        "=https",
        "--max-redirs",
        "0",
        "--connect-timeout",
        "6",
        "--max-time",
        "15",
        "--max-filesize",
        str(limit),
        "--header",
        "Accept-Encoding: identity",
        "--header",
        "@-",
        "--write-out",
        r"\n%{http_code}",
        "--url",
        url,
    ]
    try:
        result = subprocess.run(
            cmd,
            input=("User-Agent: " + agent + "\n").encode("ascii"),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=18,
            env={"LC_ALL": "C"},
        )
    except (subprocess.TimeoutExpired, OSError):
        raise ValueError("SEC_TRANSPORT") from None
    if result.returncode in (35, 51, 58, 60, 77, 83, 90, 91):
        raise ValueError("SEC_TLS")
    check(result.returncode != 63, "SOURCE_SIZE")
    check(result.returncode == 0, "SEC_TRANSPORT")
    data, marker, code = result.stdout.rpartition(b"\n")
    check(marker and code == b"200", "SOURCE_STATUS")
    check(0 < len(data) <= limit, "SOURCE_SIZE")
    return data


def _sec_url(u, url):
    if u.hostname == "data.sec.gov":
        allowed = re.fullmatch(r"/(?:submissions|api/xbrl/companyfacts)/CIK[0-9]{10}\.json", u.path)
    else:
        allowed = re.fullmatch(r"/Archives/edgar/data/[0-9]{1,10}/[0-9]{18}/[A-Za-z0-9_.-]+", u.path)
        allowed = allowed and u.path.rsplit("/", 1)[1] != "."
    check(allowed and reference(url), "SEC_DOCUMENT")


def _get(url, agent, *, limit=_LIMIT):
    u = _https(url)
    check(
        not u.query and type(agent) is str and agent.strip() and agent.isascii() and agent.isprintable(),
        "SOURCE_REQUEST",
    )
    check(type(limit) is int and 0 < limit <= 48 * 1024 * 1024, "SOURCE_SIZE")
    if u.hostname in ("data.sec.gov", "www.sec.gov"):
        _sec_url(u, url)
        if sys.platform == "darwin":
            return _system_sec(url, agent, limit)
    with closing(HTTPSConnection(u.hostname, timeout=15)) as conn:
        conn.request("GET", u.path or "/", headers={"User-Agent": agent, "Accept-Encoding": "identity"})
        response = conn.getresponse()
        check(response.status == 200, "SOURCE_STATUS")
        data = response.read(limit + 1)
        check(0 < len(data) <= limit, "SOURCE_SIZE")
        return data


def _sec_scope(cik, limit):
    from .sec_facts import _cik

    check(
        type(cik) is str
        and re.fullmatch(r"[0-9]{1,10}", cik)
        and type(limit) is int
        and 1 <= limit <= 100,
        "SEC_SCOPE",
    )
    return _cik(cik)


def sec_index(data, *, cik, started_at, observed_at, accession=None, limit=10):
    """Parse one saved submissions response using its own receipt clocks, without fetching.

    A bounded prefix preserves the SEC row positions, including rejected documents.
    An explicit accession selects only that unique entry across the full recent index.
    """
    from .sec_disclosures import _directory, _document, filing_items
    from .sec_facts import _cik

    cik = _sec_scope(cik, limit)
    check(instant(started_at) <= instant(observed_at), "SEC_CLOCK")
    check(type(data) is bytes and 0 < len(data) <= _LIMIT, "SEC_BYTES")
    request_sha256 = digest(data)

    def missing(reason, *, position=None):
        row = gap(WEB, "SEC", reason, started_at=started_at, observed_at=observed_at)
        if position is not None:
            row["index_position"] = position
        return dict(row, cik=cik, request_sha256=request_sha256)

    try:
        packet = decode(data)
        if _cik(packet["cik"]) != cik:
            return [missing("SEC_CIK_MISMATCH")]
        name = packet["name"]
        check(type(name) is str and name.strip(), "SEC_ISSUER")
        recent = packet["filings"]["recent"]
        accessions = recent["accessionNumber"]
        check(type(accessions) is list, "SEC_INDEX")
    except (ValueError, KeyError, TypeError):
        return [missing("SEC_UNAVAILABLE_OR_INVALID")]

    def aligned(key):
        column = recent.get(key)
        return column if type(column) is list and len(column) == len(accessions) else None

    forms, documents = aligned("form"), aligned("primaryDocument")
    items, accepted = aligned("items"), aligned("acceptanceDateTime")
    if (
        forms is None
        or documents is None
        or (accession is not None and (items is None or accepted is None))
    ):
        return [missing("SEC_COLUMN_LENGTH")]
    positions = range(min(limit, len(accessions)))
    counts = Counter(key for key in accessions if type(key) is str)
    if accession is not None:
        if type(accession) is not str or not re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession):
            return [missing("SEC_ACCESSION")]
        if not counts[accession]:
            return [missing("SEC_ACCESSION_NOT_FOUND")]
        positions = [accessions.index(accession)]

    tickers = packet.get("tickers")
    if type(tickers) is not list or not all(type(t) is str and t for t in tickers):
        tickers = None
    rows = []
    for i in positions:
        key, form, doc = accessions[i], forms[i], documents[i]
        try:
            folder = _directory(dict(cik=cik, accession=key))
            check(counts[key] == 1, "SEC_ACCESSION_CONFLICT")
            check(type(form) is str and form.isprintable() and form.strip(), "SEC_FORM")
            check(type(doc) is str and _document(folder + doc, folder), "SEC_DOCUMENT")
        except ValueError as exc:
            rows.append(missing(str(exc), position=i + 1))
            continue
        codes, status = filing_items(form, items[i] if items is not None else None)
        acceptance = accepted[i] if accepted is not None else None
        if accession is not None and (
            type(acceptance) is not str
            or not acceptance.strip()
            or (form in ("8-K", "8-K/A") and status == "unknown")
        ):
            return [missing("SEC_INDEX_INCOMPLETE", position=i + 1)]
        if accession is not None:
            try:
                visible = instant(acceptance) <= instant(observed_at)
            except (TypeError, ValueError, OverflowError):
                visible = False
            if not visible:
                return [missing("SEC_ACCEPTANCE_CLOCK", position=i + 1)]
        row = _lead(
            "SEC",
            f"{name} · {form} · {key}",
            folder + doc,
            "SEC",
            started_at,
            observed_at,
            tier="official",
            method="sec_submissions",
        )
        rows.append(
            dict(
                row,
                accession=key,
                cik=cik,
                sec_tickers=tickers,
                form=form,
                items=codes,
                item_202=status,
                request_sha256=request_sha256,
                acceptance_text=acceptance if type(acceptance) is str else None,
            )
        )
    return rows or [missing("NO_FILINGS")]


def sec_records(cik, *, agent, limit=10, snapshot=None):
    """One explicit free SEC submissions GET. Acceptance != publication or body."""
    cik = _sec_scope(cik, limit)
    url = f"https://data.sec.gov/submissions/CIK{cik}.json"
    start = _now()
    try:
        data = _get(url, agent)
        rows = sec_index(data, cik=cik, started_at=start, observed_at=_now(), limit=limit)
        # Companyfacts is separately authorized. Its full index may be usable
        # even when each document in the short discovery prefix is nested.
        if snapshot is not None and any(
            row.get("kind") != "gap" or row.get("reason") == "SEC_DOCUMENT" for row in rows
        ):
            snapshot["submissions"] = data
        return rows
    except (OSError, HTTPException, ValueError, TypeError, IndexError, KeyError) as exc:
        reason = "SEC_TLS" if str(exc) == "SEC_TLS" else "SEC_UNAVAILABLE_OR_INVALID"
        return [gap(WEB, "SEC", reason, started_at=start)]


def issuer_records(url, *, publisher, approved_host, agent):
    """Read a preapproved public issuer RSS/Atom feed without following redirects."""
    from xml.etree import ElementTree as xml

    u = _https(url)
    check(
        u.hostname == approved_host
        and not u.query
        and re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", approved_host),
        "ISSUER_HOST",
    )
    start = _now()
    try:
        raw = _get(url, agent)
        check(b"<!DOCTYPE" not in raw.upper() and b"<!ENTITY" not in raw.upper(), "ISSUER_XML")
        root = xml.fromstring(raw)
        seen = _now()
        rows = []
        for item in root.iter():
            if item.tag.split("}")[-1] not in ("entry", "item"):
                continue
            title = item.findtext("{*}title")
            link = item.find("{*}link")
            if link is None or not title:
                continue
            page = link.get("href") or link.text
            check(_https(page).hostname == approved_host, "ISSUER_HOST")
            rows.append(
                dict(
                    _lead(
                        publisher,
                        title,
                        page,
                        "Issuer IR",
                        start,
                        seen,
                        tier="official",
                        method="issuer_feed",
                    ),
                    request_sha256=digest(raw),
                    published_text=item.findtext("{*}pubDate") or item.findtext("{*}published"),
                )
            )
        return rows or [gap(WEB, publisher, "NO_RELEASES", started_at=start)]
    except (HTTPException, OSError, ValueError, TypeError, xml.ParseError):
        return [gap(WEB, publisher, "ISSUER_UNAVAILABLE_OR_INVALID", started_at=start)]


def collect_routes(*, path=None, since=None, search=None):
    """Parallel local collection with explicit per-route empty/failure receipts."""
    with ThreadPoolExecutor(max_workers=2) as pool:
        apple = pool.submit(reader_records, path, since=since)
        web = pool.submit(search_records, search)
        return {APPLE: apple.result(), WEB: web.result()}


def candidate_records(root, *, at=None, weights=None):
    """Local page only. The result is deliberately not an ingestible record.

    Verify the original two-file approvals and expiring desktop projection on
    every read. Never infer trading eligibility or feed this snapshot to replay.
    """
    from ..core import ET
    from ..desk_inputs import _check_candidates
    from ..research_scores import score_rows
    from ..shadow_exchange import private_dir, private_read
    from .book import WEIGHTS
    from .research_companies import reweight

    now = at or _now()
    empty = dict(at=now, companies=[], preview_only=True, precision_eligible=False)
    try:
        folder = private_dir(Path(root).resolve(strict=True))
        basis = decode(private_read(folder / "评分依据-v2.json"))
        index = decode(private_read(folder / "本机试阅-证据核对-v1.json", basis["index_sha256"]))
        raw = private_read(folder / "预检" / "review.json")
        review = decode(raw)
        check(
            index["batch"] == review["batch"] == basis["batch"]
            and index["topic"] == review["topic"]
            and "runtime" not in review,
            "CANDIDATE_SCOPE",
        )
        begin, expiry = instant(review["as_of"]), instant(review["valid_until"])
        if not begin <= instant(now) < expiry:
            return dict(empty, gaps=["CANDIDATE_EXPIRED_OR_FUTURE"])
        _check_candidates(private_dir(folder / "首批候选"), index, basis, review, digest(raw))
        scores = score_rows(
            review,
            basis,
            list_version=review["batch"],
            effective_session=begin.astimezone(ET).date().isoformat(),
        )
        out = []
        for company, row in zip(review["companies"], scores):
            detail = {
                name: company[name]
                for name in ("name", "facts", "management", "assessment", "risks", "watch", "sources")
            }
            detail["rule40_pct"] = row["rule40_pct"]
            out.append(
                dict(
                    symbol=company["symbol"],
                    category=company["category"],
                    status="preview",
                    start=False,
                    scores=row["scores"],
                    reasons=row["rationales"],
                    detail=detail,
                    gaps=company["gaps"],
                    as_of=company["observation_at"],
                    score_version=row["score_version"],
                    precision_eligible=False,
                    preview_only=True,
                )
            )
        companies = reweight(out, WEIGHTS if weights is None else weights)
        check(all(r["total"] is r["rank"] is None for r in companies), "PREVIEW_ONLY")
        return dict(
            empty,
            companies=companies,
            as_of=review["as_of"],
            valid_until=review["valid_until"],
            version=basis["checksum"],
            topic=review["topic"],
            gaps=["PREVIEW_ONLY", "PEER_QUINTILES_MISSING", "TRADING_STATUS_UNVERIFIED"],
        )
    except (ValueError, TypeError, AttributeError, KeyError, OSError, ImportError, OverflowError):
        return dict(empty, gaps=["CANDIDATE_OR_EVIDENCE_INVALID"])
