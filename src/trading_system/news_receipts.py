"""Compare one pair of collection receipts. No access, approval or business output."""
from collections import Counter
from datetime import timedelta
from decimal import Decimal
from math import isfinite

from .core import canonical, decode, instant
from .news_routes import APPLE, WEB, _MAGAZINES


def _check(ok):
    if not ok:
        raise ValueError("RECEIPT")


def _count(n):
    _check(type(n) is int and n >= 0)
    return n


def _seconds(start, end, stated):
    elapsed = (end - start).total_seconds()
    _check(type(stated) in (int, float) and isfinite(stated) and stated >= 0
           and elapsed >= 0 and abs(Decimal(str(elapsed)) - Decimal(str(stated))) <= Decimal("0.001"))
    return elapsed


def _fraction(n, total):
    return n / total if total else None


def _articles(merged, channel):
    route = merged["routes"][channel]
    records = route["records"]
    latest = [r for r in records if r["latest"] is True]
    _check({r["item"]["article_id"] for r in records} ==
           {r["item"]["article_id"] for r in latest} and
           len(latest) == len({r["item"]["article_id"] for r in latest}))
    for row in records:
        item = row["item"]
        _check(item["channel"] == channel and item["coverage"] in ("complete", "partial")
               and row["observation"] == ("body" if item["evidence_level"] == "body" else "lead"))
    bodies = [r["item"] for r in latest if r["observation"] == "body"]
    full = sum(i["coverage"] == "complete" for i in bodies)
    return dict(full=full, partial=len(bodies)-full, leads=len(latest)-len(bodies),
                body_publishers=len({i["publisher"].replace("’", "'") for i in bodies}))


def _apple(merged, data, at):
    start, end = instant(data["start"]), instant(data["finish"])
    _check(end <= at and data["paid"] is False and _count(data["admitted"]) == 0)
    elapsed = _seconds(start, end, data["elapsed_seconds"])
    views = data["first_view"]
    _check(type(views) is list and len(views) == 7
           and {v["publisher"].replace("’", "'") for v in views} == set(_MAGAZINES)
           and all(start <= instant(v["observed_at"]) <= end for v in views))
    cards = [_count(v["story_cards"]) for v in views]
    _check(sum(cards) == _count(data["first_screen_card_count"]))
    attempts = _count(data["body_attempts"])
    failures = data["failures"]
    _check(type(failures) is list and canonical(failures) == canonical(merged["routes"][APPLE]["failures"])
           and len(failures) <= attempts and type(data["timing_conflicts"]) is list)
    _check(all(start <= instant(f["observed_at"]) <= end for f in failures))
    for r in merged["routes"][APPLE]["records"]:
        if r["observation"] == "body":
            _check(start <= instant(r["item"]["body_seen_at"]) <= end)
    stats = _articles(merged, APPLE)
    _check(stats["partial"] == _count(data["partial_bodies"])
           and stats["full"] == _count(data["complete_texts"])
           and stats["partial"] + stats["full"] + len(failures) <= attempts)
    reasons = Counter(f["reason"].upper() for f in failures)
    sub = reasons["SUBSCRIPTION_REQUIRED"]
    both = reasons["UPDATED_LIST_WRONG_STORY_AND_SUBSCRIPTION_REQUIRED"]
    covered = sum(n > 0 for n in cards)
    stats.update(planned=len(views), covered=covered, coverage_rate=covered / len(views),
                 first_screen_cards=sum(cards), attempts=attempts, failed=len(failures),
                 failure_rate=_fraction(len(failures), attempts),
                 failure_counts=dict(subscription=sub, changed_and_subscription=both,
                                     other=len(failures)-sub-both),
                 timing_conflicts=len(data["timing_conflicts"]), elapsed_seconds=elapsed,
                 reported_seconds=data["elapsed_seconds"])
    return stats, start, end


def _pairs(raw, at):
    _check(type(raw) is bytes)
    pending, pairs = {}, {}
    for line in raw.splitlines():
        row = decode(line)
        k = row["k"]
        _check(type(k) is str and k.strip() and k not in pairs)
        if "args" in row:
            _check(k not in pending and row["approved"] is False and row["token_usage"] is None
                   and not {"seen", "start", "urls"}.intersection(row))
            args = row["args"]
            _check(type(args) is dict and ("open" in args) != ("search_query" in args))
            pending[k] = "open" if "open" in args else "search"
        else:
            mode = pending.pop(k)
            start, seen = instant(row["start"]), instant(row["seen"])
            _check(start <= seen <= at and type(row["urls"]) is list
                   and all(type(s) is str and s.strip() for s in row["urls"]))
            pairs[k] = (mode, row, start, seen)
    _check(not pending)
    return pairs


def _counts(attempts, hits):
    return dict(attempts=attempts, covered=hits, failed=attempts-hits,
                failure_rate=_fraction(attempts-hits, attempts))


def _web(merged, web, trace, at):
    pairs = _pairs(trace, at)
    spans, missing, opened = [], [], set()
    attempts, hits, failures = Counter(), Counter(), Counter()
    legacy = False
    for name, group in web.items():
        _check(type(group["requests"]) is list)
        for req in group["requests"]:
            k = req["k"]
            mode, res, start, seen = pairs.pop(k)
            spans.append((start, seen))
            _seconds(start, seen, req["seconds"])
            n = _count(req["url_count"])
            _check(n == len(res["urls"]))
            attempts[mode] += 1
            hits[mode] += int(n > 0)
            status = res.get("status")
            _check(("status" in res) == ("status" in req) and status == req.get("status"))
            if "status" not in res:
                legacy = True
                status = "unknown"
            elif mode == "open":
                _check(status == "read" if n else status in ("open_failed", "denied"))
            else:
                _check(status == ("index" if n else "empty"))
            # Status-free logs attest to an open result, never to access rights.
            if mode == "open" and n:
                opened.update((url, seen) for url in res["urls"])
            if not n:
                failures[status] += 1
                item = dict(channel=WEB, publisher=name, reason=req["note"] or "NO_RETURN",
                            observed_at=res["seen"])
                if "status" in res:
                    item["k"] = k
                missing.append(item)
    _check(not pairs and Counter(map(canonical, missing)) ==
           Counter(map(canonical, merged["routes"][WEB]["failures"])))
    total, returned = sum(attempts.values()), sum(hits.values())
    for r in merged["routes"][WEB]["records"]:
        if r["observation"] == "body":
            item = r["item"]
            _check((item["source_url"], instant(item["body_seen_at"])) in opened)
    stats = _articles(merged, WEB)
    stats.update(_counts(total, returned), planned=total, coverage_rate=_fraction(returned, total),
                 search=_counts(attempts["search"], hits["search"]),
                 open=_counts(attempts["open"], hits["open"]),
                 failure_counts={k: failures[k] for k in ("empty", "open_failed", "denied", "unknown")})
    return stats, sorted(spans), legacy


def _timing(stats, spans, start, end):
    if not spans:
        stats.update(elapsed_seconds=None, active_seconds=None, request_seconds=None)
        return dict(wall_seconds=None, overlap_seconds=None, overlap_active_seconds=None)
    union = []
    for a, b in spans:
        if union and union[-1][1] >= a:
            union[-1] = (union[-1][0], max(b, union[-1][1]))
        else:
            union.append((a, b))
    first, last = union[0][0], union[-1][1]
    zero = timedelta()
    stats.update(elapsed_seconds=(last-first).total_seconds(),
                 active_seconds=sum((b-a for a, b in union), zero).total_seconds(),
                 request_seconds=sum((b-a for a, b in spans), zero).total_seconds())
    crossing = (max(zero, min(end, b)-max(start, a)) for a, b in union)
    return dict(wall_seconds=(max(last, end)-min(first, start)).total_seconds(),
                overlap_seconds=max(zero, min(end, last)-max(start, first)).total_seconds(),
                overlap_active_seconds=sum(crossing, zero).total_seconds())


def assess_run(merged, *, apple, web, trace, at):
    """Input is a freshly replayed merge_routes result, never a substitute for its source pins."""
    stage = "BATCH"
    try:
        limit = instant(at)
        _check(instant(merged["cutoff"]) <= limit and _count(merged["admitted"]) == 0)
        stage = "APPLE"
        left, start, end = _apple(merged, apple, limit)
        stage = "WEB"
        right, spans, legacy = _web(merged, web, trace, limit)
        gaps = []
        if legacy:
            gaps.append("WEB_STATUS_UNRECORDED")
        if not spans:
            gaps.append("NO_WEB_REQUESTS")
        if not left["attempts"]:
            gaps.append("NO_APPLE_OPENS")
        if left["timing_conflicts"]:
            gaps.append("APPLE_TIMING_CONFLICT")
        return dict(apple=left, web=right, gaps=gaps, **_timing(right, spans, start, end))
    except (KeyError, TypeError, ValueError, AttributeError, IndexError, ArithmeticError, RecursionError):
        raise ValueError("NEWS_RECEIPT_" + stage) from None
