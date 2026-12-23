"""Offline Web Search receipt adapter. Pin the summary independently before use.

The returned trace is for assess_run only, never for replaying network calls.
Run audit_articles on the same originals before comparing a collection. Keep
the original receipt separate: assessment counts empty searches as failures.
Each source_line_sha256 covers the original JSON line without its terminator.
A mapped read means an accessible page; only the original body status can
attest to an article body. Never use the trace as source material for intake.
"""
from collections import Counter
from urllib.parse import urlsplit

from .core import canonical, decode, digest, instant
from .news_receipts import _seconds
from .news_routes import WEB, merge_routes


def _require(condition):
    if not condition:
        raise ValueError("WEB_RECEIPT")


def _text(value):
    return type(value) is str and bool(value.strip())


def _operation(call):
    _require(set(call) == {"k", "args", "approved", "token_usage"}
             and call["approved"] is False and call["token_usage"] is None)
    args = call["args"]
    _require(type(args) is dict and args.get("response_length", "short") in
             ("short", "medium", "long"))
    op, = set(args) - {"response_length"}
    _require(op in ("open", "click", "find", "search_query") and type(args[op]) is list)
    arg, = args[op]
    _require(type(arg) is dict)
    if op == "search_query":
        _require(set(arg) == {"q"} and _text(arg["q"]))
    else:
        _require(_text(arg["ref_id"]))
        if op == "find":
            _require(set(arg) == {"ref_id", "pattern"} and _text(arg["pattern"]))
        elif op == "click":
            _require(set(arg) == {"ref_id", "id"} and type(arg["id"]) is int and arg["id"] >= 0)
        else:
            line = arg.get("lineno", 0)
            _require(set(arg) <= {"ref_id", "lineno"} and type(line) is int and line >= 0)
    return op


def _url(value):
    _require(_text(value) and not any(c.isspace() or ord(c) < 32 for c in value))
    url = urlsplit(value)
    _require(url.scheme == "https" and url.hostname and url.username is None
             and url.password is None and url.port in (None, 443))


def _result(call, result, req, op):
    urls, status, note = result["urls"], result["status"], result["note"]
    _require(set(result) == {"k", "publisher", "start", "observed_at", "seconds",
                            "urls", "empty", "seen", "status", "note"})
    _require(call["k"] == result["k"] and result["seen"] == result["observed_at"]
             and _text(result["publisher"]) and (note is None or _text(note))
             and type(urls) is list and result["empty"] is (not urls))
    for url in urls:
        _url(url)
    fields = {k: result[k] for k in result if k not in ("urls", "seen", "empty")}
    _require(canonical(req) == canonical(dict(fields, url_count=len(urls))))
    if op == "search_query":
        _require(status == ("index" if urls else "empty"))
        return status
    if status == "open_failed":
        # The collector may include the blocked request address, not a hit.
        _require(len(urls) <= 1 and _text(note))
        return status
    _require(status in ("body", "context", "lead") and len(urls) == 1)
    return "read"


def _normalize(raw, summary):
    _require(type(raw) is bytes and type(summary) is dict and summary["queries_sha256"] == digest(raw)
             and summary["channel"] == WEB and summary["token_usage"] is None
             and type(summary["admitted"]) is int and summary["admitted"] == 0)
    lines, requests = raw.splitlines(), summary["requests"]
    _require(type(requests) is list and requests and len(lines) == 2 * len(requests))
    start, end = instant(summary["start"]), instant(summary["finish"])
    _require(instant(summary["window_start"]) <= start and instant(summary["window_end"]) == end
             and end <= instant(summary["audit_cutoff"]))
    _seconds(start, end, summary["elapsed_seconds"])
    _seconds(start, instant(summary["audit_cutoff"]), summary["elapsed_to_audit_seconds"])
    trace, groups, failures, blocked, empty = [], {}, [], [], []
    counts, keys, last = Counter(), set(), start
    for i, req in enumerate(requests):
        left, right = lines[2 * i:2 * i + 2]
        call, result = decode(left), decode(right)
        k, name = call["k"], result["publisher"]
        _require(_text(k) and k == k.strip() and k not in keys)
        keys.add(k)
        op = _operation(call)
        status = _result(call, result, req, op)
        begin, seen = instant(result["start"]), instant(result["seen"])
        _require(last <= begin <= seen <= end)
        _seconds(begin, seen, req["seconds"])
        last = seen
        counts[result["status"]] += 1
        # A reporting category, not an executable reconstruction of click/find.
        args = call["args"]
        mapped = ({"open": [{"ref_id": args[op][0]["ref_id"]}]}
                  if op in ("click", "find") else args)
        trace.append(canonical(dict(call, args=mapped, source_args=args, operation=op,
                                    source_line_sha256=digest(left))))
        urls = [] if status == "open_failed" else result["urls"]
        trace.append(canonical(dict(result, status=status, urls=urls, empty=not urls,
                                    source_status=result["status"], source_urls=result["urls"],
                                    source_line_sha256=digest(right))))
        groups.setdefault(name, {"requests": []})["requests"].append(
            dict(req, status=status, source_status=result["status"], url_count=len(urls)))
        if not urls:
            failure = dict(channel=WEB, publisher=name, observed_at=result["seen"],
                           reason=req["note"] or "NO_RETURN")
            failures.append(dict(failure, k=k))
            if status == "empty":
                empty.append(k)
            else:
                blocked.append(failure)
    for field, expected in (("attempts", len(keys)), ("status_counts", counts),
                            ("empty_count", len(empty)), ("empty_queries", empty),
                            ("failure_count", len(blocked)), ("failures", blocked)):
        _require(canonical(summary[field]) == canonical(expected))
    route = summary["route_summary"]
    _require(canonical(route["bodies"]) == canonical(counts["body"])
             and canonical(route["failures"]) == canonical(len(blocked)))
    return b"\n".join(trace) + b"\n", groups, failures


def normalize(raw: bytes, summary: dict) -> tuple[bytes, dict, list]:
    """Convert alternating, serial request/response records into assessment inputs."""
    try:
        return _normalize(raw, summary)
    except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError, RecursionError):
        raise ValueError("WEB_RECEIPT") from None


def _audit(trace, summary, articles):
    _require(summary["articles_sha256"] == digest(articles))
    merged = merge_routes(b"", articles, cutoff=summary["finish"], failures=summary["failures"])
    _require(canonical(merged["summary"][WEB]) == canonical(summary["route_summary"]))
    lines = trace.splitlines()
    responses, earliest = {}, {}
    for i in range(0, len(lines), 2):
        call, row = decode(lines[i]), decode(lines[i + 1])
        responses[row["k"]] = (i, call["operation"], row)
        for url in row["urls"]:
            earliest.setdefault(url, row["k"])
    unbound, bodies, seen, precisions = [], set(), set(), Counter()
    records = merged["routes"][WEB]["records"]
    _require(len({r["item"]["article_id"] for r in records}) == len(records))
    for record in records:
        item = record["item"]
        precisions[item["time_precision"]] += 1
        # This source format identifies the first index and the final access.
        first_key, arrow, key, *_ = item["locator"].split()
        j, _, first = responses[first_key]
        i, op, last = responses[key]
        url = item["source_url"]
        _require(arrow == "→" and j < i and key not in seen
                 and first["source_status"] in ("index", "context")
                 and first["seen"] == item["first_seen_at"] and url in last["source_urls"]
                 and item.get("available_at") is None and item.get("first_knowable_at") is None
                 and item["coverage"] == "partial"
                 and (item["time_precision"] == "exact") == (item.get("published_at") is not None))
        seen.add(key)
        if url not in first["urls"]:
            # A click out of an index can be observed without a saved direct
            # link. Preserve the gap; do not move a subsequent URL backwards.
            _require(op == "click" and earliest.get(url) == key)
            unbound.append(dict(article_id=item["article_id"], first_key=first_key,
                                reported_at=first["seen"], direct_key=key, direct_at=last["seen"]))
        else:
            _require(earliest[url] == first_key)
        if item["evidence_level"] == "body":
            _require(last["source_status"] == "body" and last["seen"] == item["body_seen_at"]
                     and item["admission"] == "pending")
            bodies.add(key)
        else:
            _require(last["source_status"] in ("lead", "open_failed")
                     and item["admission"] == "lead" and item.get("body_seen_at") is None)
    _require(len(bodies) == summary["status_counts"].get("body", 0)
             and canonical(precisions) == canonical(summary["time_precision_counts"]))
    return dict(observations=len(records), bodies=len(bodies), leads=len(records) - len(bodies),
                first_seen_url_matches=len(records) - len(unbound), first_seen_unbound=unbound)


def checked_trace(raw: bytes, summary: dict, articles: bytes) -> tuple:
    """Validate and derive both views in one pass over the original request pairs."""
    try:
        trace, groups, failures = normalize(raw, summary)
        return trace, groups, failures, _audit(trace, summary, articles)
    except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError, IndexError, RecursionError):
        raise ValueError("WEB_ARTICLE") from None


def audit_articles(raw: bytes, summary: dict, articles: bytes) -> dict:
    """Check source-level evidence before assessment. Never promote leads or infer clocks."""
    return checked_trace(raw, summary, articles)[3]
