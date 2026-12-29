"""Agent 2 public procurement leads. No trade clearance, roster or score approval."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import re
import subprocess

from .. import symbol_status as directory
from ..core import ET, canonical, check, decode, digest, instant
from . import public_discovery
from .book import WEIGHTS
from .company_census import _read_directory, _screen_issue
from .research_companies import _qualitative, reweight
from .research_evidence import ref

_URLS = {key: "https://" + directory._HOST + directory._PATHS[key] for key in directory._HEADERS}
_AWARD = "https://api.usaspending.gov/api/v2/awards/"
_SHARE = re.compile(r"(?:(?:Class [A-Z0-9]+ )?(?:Common (?:Stock|Shares)|Ordinary Shares)|REIT)$", re.I)
_LIMIT = directory._LIMIT
_ERRORS = (ValueError, KeyError, TypeError, OSError, OverflowError, AttributeError)
CHOICE_BASIS = "supplier-name/1"


def _fetch(url):
    seconds = 5 if url.startswith(_AWARD) else 8
    cmd = ["/usr/bin/curl", "-q", "--silent", "--globoff", "--proto", "=https",
           "--connect-timeout", "4", "--max-time", str(seconds), "--max-filesize", str(_LIMIT),
           "--write-out", r"\n%{http_code}", "--url", url]
    try:
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=seconds + 1, env={"LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("TRANSPORT") from None
    check(result.returncode not in (35, 51, 58, 60, 77, 83, 90, 91), "TLS")
    body, _, status = result.stdout.rpartition(b"\n")
    check(result.returncode == 0 and status == b"200", "HTTP")
    return body


def _get(fd, fetch, clock, request):
    kind, url = request
    try:
        raw = fetch(url)
        observed = clock()
        check(type(raw) is bytes and 0 < len(raw) <= _LIMIT, "SIZE")
        key = digest(raw)
        try:
            directory._save(fd, key, raw)
        except FileExistsError:
            check(directory._read(fd, key) == raw, "CACHE")
        return dict(kind=kind, url=url, observed_at=observed, sha256=key)
    except _ERRORS as exc:
        reason = str(exc) if str(exc) in {"TLS", "HTTP", "SIZE", "CACHE"} else "TRANSPORT"
        return dict(kind=kind, url=url, observed_at=clock(), error=reason)


def _name(value):
    # Preserve legal forms, Holdings and subsidiary qualifiers. Never match substrings.
    value = re.sub(r"\bAND\b", "&", value.upper())
    value = re.sub(r"[.,]", "", value)
    value = re.sub(r"^THE\s+|\s+\(THE\)$", "", value.strip())
    for old, new in (("CORPORATION", "CORP"), ("INCORPORATED", "INC"), ("COMPANY", "CO")):
        value = re.sub(r"\b" + old + "$", new, value)
    return " ".join(value.split())


def _rejection(raw, observed, exc):
    """Explain a refused public file only. No company or eligibility can come from here."""
    if str(exc) not in ("DIRECTORY_TIME", "DIRECTORY_ROW"):
        return dict(error="DIRECTORY_FORMAT")
    footer = re.fullmatch(rb"File Creation Time: ([0-9]{10}:[0-9]{2})\|+", raw.splitlines()[-1])
    if not footer:
        return dict(error="DIRECTORY_FOOTER")
    try:
        stamp = datetime.strptime(footer[1].decode("ascii"), "%m%d%Y%H:%M").replace(tzinfo=ET)
    except ValueError:
        return dict(error="DIRECTORY_FOOTER")
    seen = instant(observed).astimezone(ET)
    if str(exc) == "DIRECTORY_ROW":
        reason = "DIRECTORY_ROW"
    elif stamp > seen:
        reason = "DIRECTORY_FUTURE"
    elif stamp.date() != seen.date():
        reason = "DIRECTORY_PREVIOUS_DAY"
    else:
        reason = "DIRECTORY_STALE"
    return dict(error=reason, generated_at=stamp.isoformat())


def _index(fd, sources):
    rows, excluded = {}, Counter()
    for source in sources:
        if source.get("error"):
            continue
        try:
            key = source["kind"]
            raw = directory._read(fd, source["sha256"])
            try:
                info, rows[key] = _read_directory(key, raw, source["observed_at"])
            except ValueError as exc:
                source.update(_rejection(raw, source["observed_at"], exc))
                continue
            source["generated_at"] = info["directory_generated_at"]
        except _ERRORS:
            source["error"] = "CACHE"
    total = sum(map(len, rows.values()))
    coverage = dict(securities=total, screened=0, excluded={}, complete=False)
    if rows.keys() != _URLS.keys() or len({s["generated_at"] for s in sources}) != 1:
        return None, coverage
    index = defaultdict(list)
    duplicate = rows["listed"].keys() & rows["other"].keys()
    for key, body in rows.items():
        for symbol, row in body.items():
            issue = _screen_issue(key, symbol, row)
            title = row["Security Name"].strip()
            shares = _SHARE.search(title)
            if issue or symbol in duplicate or not shares:
                excluded[issue or ("SYMBOL_COLLISION" if symbol in duplicate else "TYPE_UNRESOLVED")] += 1
                continue
            company = title[:shares.start()].rstrip(" -")
            index[_name(company)].append(dict(symbol=symbol, name=company, security_name=title,
                                             directory=key, exchange="Nasdaq" if key == "listed" else "NYSE"))
    coverage.update(screened=total - sum(excluded.values()), excluded=dict(excluded))
    return index, coverage


def _parent_request(item):
    award = item["award_id"]
    if (item.get("supplier_uei") and re.fullmatch(r"CONT_AWD_[A-Z0-9_-]{4,140}", award)
            and item["url"] == "https://www.usaspending.gov/award/" + award):
        return award, _AWARD + award + "/"


def _prioritize(requests, index):
    """Longer common word prefixes order the limited lookups only. Never a match."""
    prefixes = set()
    for name in index:
        words = name.split()
        for n in range(1, min(4, len(words)) + 1):
            prefixes.add(tuple(words[:n]))

    def priority(name):
        words = name.split()
        return -sum(tuple(words[:n]) in prefixes for n in range(1, min(4, len(words)) + 1))

    return [requests[name] for name in sorted(requests, key=priority)[:6]]


def _parent(fd, source, item):
    if not source or "error" in source:
        return None
    try:
        award = decode(directory._read(fd, source["sha256"]))
        party = award["recipient"]
        name = party["parent_recipient_name"]
        if (award["generated_unique_award_id"] == item["award_id"]
                and party["recipient_uei"] == item["supplier_uei"]
                and _name(party["recipient_name"]) == _name(item["supplier"])
                and party["parent_recipient_uei"] and name and _name(name) != _name(item["supplier"])):
            return name
    except _ERRORS:
        pass
    return None


def _companies(fd, proposal, index, details, pins):
    matched, unresolved, customers = {}, [], set()
    for direction in proposal["directions"]:
        news = direction.get("origin") == "buyer_news"
        for item in direction["evidence"]:
            if news and not item["supplier"]:
                unresolved.append(dict(supplier=None, direction=direction["ref"], ref=item["ref"],
                                       parent=None, reason="NO_NAMED_SUPPLIER"))
                continue
            supplier = _name(item["supplier"])
            customers.add(supplier)
            rows = index.get(supplier, [])
            parent = None
            if not rows and not news:
                parent = _parent(fd, details.get(item["award_id"]), item)
                if parent:
                    rows = index.get(_name(parent), [])
            if len(rows) != 1:
                unresolved.append(dict(supplier=item["supplier"], direction=direction["ref"],
                                       ref=item["ref"], parent=parent,
                                       reason="AMBIGUOUS" if rows else "NO_EXACT_MATCH"))
                continue
            listing = rows[0]
            row = matched.setdefault(listing["symbol"], dict(
                **listing, direction=direction["ref"], directions=[], evidence=[],
                status="research_only", start=False, tradability="unknown",
                gaps=["未核正常交易与停牌、主营占比、近四季财务、同业和机构材料。"]))
            if direction["ref"] not in row["directions"]:
                row["directions"].append(direction["ref"])
            row["evidence"].append(dict(item, direction=direction["ref"], parent=parent,
                                        match="parent_name" if parent else "supplier_name"))
    for row in matched.values():
        # A contract is an early demand clue only. Never impute sales, adoption,
        # issuer-level demand from a subsidiary, or scores from the industry tag.
        refs = [e["ref"] for e in row["evidence"] if not e["parent"] and e.get("origin") != "buyer_news"]
        if any(e.get("origin") == "buyer_news" for e in row["evidence"]):
            row["gaps"].append("新闻所列供应商仅核对同名证券，未核发行人身份，不据此评分。")
        basis = {}
        if refs:
            basis["demand_fit"] = dict(stage="early_signal", article_refs=refs,
                                       reason="承约方与证券目录名称一致，仅有采购承诺，未核交付和收入。")
        row["scores"], row["reasons"] = _qualitative(dict(basis=basis, article_refs=refs), {})
        row["source_version"] = ref([proposal["version"], pins, row])
        row["weighted_score"] = None
    return reweight(list(matched.values()), WEIGHTS), unresolved, len(customers)


def choice_rows(proposal, census):
    """Read a sealed census without treating an award's parent field as proof of ownership."""
    originals = {(d["ref"], e["ref"]): e for d in proposal["directions"] for e in d["evidence"]}
    eligible, pending = [], []
    check(census["proposal"] == proposal["version"], "PUBLIC_HANDOFF")
    for company in census["companies"]:
        direct, other = [], []
        for e in company["evidence"]:
            item = originals.get((e["direction"], e["ref"]))
            check(item and e["direction"] in company["directions"]
                  and all(e.get(k) == v for k, v in item.items()), "PUBLIC_EVIDENCE")
            if (e.get("match") == "supplier_name" and "parent" in e and e["parent"] is None
                    and _name(item["supplier"]) == _name(company["name"])):
                direct.append(e)
            else:
                other.append(e)
        if direct:
            directions = list(dict.fromkeys(e["direction"] for e in direct))
            row = dict(company, evidence=direct, direction=directions[0], directions=directions)
            # Mixed rows may cite the same issuer under different directions.
            # Keep only score support attributable to the direct awards.
            if other:
                refs = {e["ref"] for e in direct}
                row["reasons"] = {k: dict(v, article_refs=[r for r in v["article_refs"] if r in refs])
                                  for k, v in company["reasons"].items() if refs.intersection(v["article_refs"])}
                row["scores"] = {k: v if k in row["reasons"] else None for k, v in company["scores"].items()}
                row = reweight([row], census["weights"])[0]
            eligible.append(row)
        if other:
            pending.append(dict(symbol=company["symbol"], name=company["name"], evidence=other))
    return eligible, pending


def _news_review(directions, companies):
    for direction in directions:
        if direction.get("origin") != "buyer_news":
            continue
        items = direction["evidence"]
        key = direction["ref"]
        matched = sorted(c["symbol"] for c in companies
                         if any(e["direction"] == key for e in c["evidence"]))
        yield dict(direction=key, suppliers=len({_name(e["supplier"]) for e in items if e["supplier"]}),
                   unknown=sum(not e["supplier"] for e in items), matched=matched)


def _build(fd, proposal, started, clock, read_batch):
    gaps = []
    has_news = any(d.get("origin") == "buyer_news" for d in proposal["directions"])
    sources = read_batch(_URLS.items())
    index, coverage = _index(fd, sources)
    requests = {}
    if index is None:
        gaps.append("交易所目录缺失、格式不符、过期或两份版本不一致，暂不匹配。")
    else:
        for direction in proposal["directions"]:
            if direction.get("origin") == "buyer_news":
                continue  # Never look for news suppliers in the federal awards API.
            for item in direction["evidence"]:
                key = _name(item["supplier"])
                request = _parent_request(item)
                if key not in index and request:
                    requests.setdefault(key, request)
    # Cap the extra lookup budget. A corporate relation applies only to the
    # actual award/UEI returned by the original service, never a name family.
    details = read_batch(_prioritize(requests, index or {}))
    directory_at = sources[0]["generated_at"] if index is not None else None
    observed = max((s["observed_at"] for s in sources), key=instant) if directory_at else None
    sources.extend(details)
    companies, unresolved, suppliers = _companies(
        fd, proposal, index or {}, {s["kind"]: s for s in details}, ref(sources))
    coverage.update(suppliers=suppliers, matched=len(companies),
                    matched_contracts=sum(len(c["evidence"]) for c in companies),
                    unmatched=len(unresolved),
                    parent_requested=len(details), parent_deferred=max(0, len(requests) - len(details)))
    if any("error" in s for s in details):
        gaps.append("部分合同详情未取到，母公司关系待核。")
    sample = "新闻及联邦采购样本" if has_news else "联邦采购样本"
    gaps.extend([f"仅比对{sample}和 Nasdaq、NYSE 普通证券名称，非行业全覆盖。未命中不代表未上市。",
                 "未核停牌、发行人身份及近四季财务。仅供研究，缺分不排名。"])
    status = "directory_unavailable" if index is None else "research_candidates" if companies else "no_match"
    result = dict(status=status, proposal=proposal["version"], started_at=started, at=clock(),
                  directory_at=directory_at, directory_observed_at=observed,
                  coverage=coverage, sources=sources, companies=companies, unresolved=unresolved,
                  weights=WEIGHTS.copy(), gaps=gaps)
    if has_news:
        coverage["matched_contracts"] = sum(e.get("origin") != "buyer_news"
                                            for c in companies for e in c["evidence"])
        if index is not None:
            result["news_review"] = list(_news_review(proposal["directions"], companies))
    return result


def collect(home, proposal, *, clock=directory._now, fetch=_fetch):
    """Read only the verified upstream batch. All originals stay under the private root."""
    check(public_discovery.verify(home, proposal), "PUBLIC_PROPOSAL")
    root = Path(home) / "companies"
    root.mkdir(mode=0o700, exist_ok=True)
    started = clock()
    check(instant(proposal["at"]) <= instant(started), "PUBLIC_PROPOSAL_TIME")
    with directory._vault(root) as fd, ThreadPoolExecutor(max_workers=3) as pool:
        def load(request):
            return _get(fd, fetch, clock, request)

        result = _build(fd, proposal, started, clock, lambda batch: list(pool.map(load, batch)))
        version = ref(result)
        try:
            directory._save(fd, version + ".json", canonical(result))
        except FileExistsError:
            check(directory._read(fd, version + ".json") == canonical(result), "CACHE")
        return dict(result, version=version)


def verify(home, proposal, result, *, unavailable=False, empty=False):
    """Replay source bytes. Verifying a rejection never verifies companies."""
    try:
        if not public_discovery.verify(home, proposal) or proposal["version"] != result["proposal"]:
            return False
        if not instant(proposal["at"]) <= instant(result["started_at"]) <= instant(result["at"]):
            return False
        data = {k: v for k, v in result.items() if k != "version"}
        version = ref(data)
        check(not (unavailable and empty), "PUBLIC_STATUS")
        expected = "directory_unavailable" if unavailable else "no_match" if empty else "research_candidates"
        if version != result["version"] or result["status"] != expected:
            return False
        with directory._vault(Path(home) / "companies") as fd:
            if directory._read(fd, version + ".json") != canonical(data):
                return False
            for source in result["sources"]:
                if not instant(result["started_at"]) <= instant(source["observed_at"]) <= instant(result["at"]):
                    return False
                if "sha256" in source:
                    key = source["sha256"]
                    if not re.fullmatch("[0-9a-f]{64}", key) or digest(directory._read(fd, key)) != key:
                        return False

            pending = iter(result["sources"])

            def replay(batch):
                rows = []
                for kind, url in batch:
                    original = next(pending, None)
                    check(original and (original["kind"], original["url"]) == (kind, url),
                          "SOURCE_SCOPE")
                    row = dict(kind=kind, url=url, observed_at=original["observed_at"])
                    if "sha256" in original:
                        row["sha256"] = original["sha256"]
                    else:
                        check(original["error"] in {"TLS", "HTTP", "SIZE", "CACHE", "TRANSPORT"},
                              "SOURCE_ERROR")
                        row["error"] = original["error"]
                    rows.append(row)
                return rows

            rebuilt = _build(fd, proposal, result["started_at"], lambda: result["at"], replay)
            if rebuilt["status"] != expected or ref(rebuilt) != version:
                return False
            return not rebuilt["companies"] if unavailable or empty else bool(rebuilt["companies"])
    except _ERRORS:
        return False
