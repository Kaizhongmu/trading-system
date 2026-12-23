"""Validate one confirmed card per publication, bounded to a single recovery window."""
from __future__ import annotations

from .core import canonical, check, decode, digest, instant
from .news_receipts import assess_run, _seconds
from .news_routes import APPLE, WEB, _MAGAZINES, merge_routes
from . import web_receipt


def _sample(raw,report):
    """First sample view, not an estimate of the size of a publisher's feed."""
    check(type(raw) is bytes and digest(raw)==report["articles_sha256"] and
          report["orders"] is False and report["day_credit"]==report["admitted"]==0,"CARD_PIN")
    for key in ("day_credit","admitted","sampled","conflicts","body_samples","body_gaps",
                "explicit_times_with_body"):
        check(type(report[key]) is int and report[key]>=0,"CARD_COUNT_TYPE")
    check(report["start_precision"]=="second","CARD_START")
    items = [decode(line) for line in raw.splitlines()]
    check(report["sampled"]==len(items)==len(_MAGAZINES)
          and {a["publisher"].replace("’","'") for a in items}==set(_MAGAZINES)
          and len({a["article_id"] for a in items})==len(items),"CARD_SET")
    start,end = instant(report["start"]),instant(report["finish"])
    _seconds(start,end,report["elapsed_seconds_approx"])
    _seconds(instant(items[0]["first_seen_at"]),end,report["elapsed_from_first_card_seconds"])
    seen = start
    views,missing,conflicts = [],[],[]
    exact = bodies = 0
    for r in items:
        first,opened = instant(r["first_seen_at"]),instant(r["opened_at"])
        check(r["channel"]==APPLE and r["coverage"]=="partial" and
              r["available_at"] is r["first_knowable_at"] is None and not r["events"] and
              seen<=first<=opened<=end and type(r["cards_at_sample"]) is int and r["cards_at_sample"]>0,
              "CARD_OBSERVATION")
        check(r["evidence_level"] in ("body","headline","title_or_snippet","lead")
              and r["time_precision"] in ("unknown","conflict","exact","date_only","update_only","zone_unknown")
              and (r["time_precision"]=="exact")==(r["published_at"] is not None),"CARD_PRECISION")
        if r["time_precision"]=="exact":
            check(instant(r["published_at"])<=first,"CARD_FUTURE")
        views.append(dict(publisher=r["publisher"],story_cards=r["cards_at_sample"],
                          observed_at=r["first_seen_at"]))
        if r["evidence_level"]=="body":
            check(r["admission"]=="pending" and r["limit_observed_at"] is None,"CARD_BODY")
            seen = instant(r["body_seen_at"])
            bodies += 1
            if r["time_precision"]=="conflict":
                check(r["published_at"] is None,"CARD_CONFLICT")
                conflicts.append(r["article_id"])
            if r["time_precision"]=="exact":
                exact += 1
        else:
            check(r["admission"]=="lead" and r["body_seen_at"] is None,"CARD_LEAD")
            seen = instant(r["limit_observed_at"])
            missing.append((r["publisher"],seen))
        check(opened<=seen<=end,"CARD_ORDER")
    reasons = report["failures"]
    check(all(v["channel"]==APPLE and type(v["reason"]) is str and v["reason"].strip() for v in reasons)
          and canonical([r["cards_at_sample"] for r in items])==canonical(report["observed_cards_by_sample"])
          and report["conflicts"]==len(conflicts) and bodies==report["body_samples"]
          and len(missing)==report["body_gaps"] and exact==report["explicit_times_with_body"]
          and [(v["publisher"],instant(v["observed_at"])) for v in reasons]==missing,"CARD_COUNTS")
    return dict(first_view=views,first_screen_card_count=sum(v["story_cards"] for v in views),
        first_screen_denominator="sampled visible cards only; no unique-story or first-load estimate",
        start=report["start"],finish=report["finish"],start_precision=report["start_precision"],
        elapsed_seconds=report["elapsed_seconds_approx"],paid=False,admitted=0,body_attempts=len(items),
        partial_bodies=bodies,complete_texts=0,failures=reasons,timing_conflicts=conflicts)


def apple_log(raw,report):
    try:
        return _sample(raw,report)
    except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError, RecursionError):
        raise ValueError("CARD_RECEIPT") from None


def assess(apple,apple_summary,web,web_summary,trace,original):
    """Preserve all originals. Only the request denominator changes in the derived receipt."""
    a = apple_log(apple,apple_summary)
    requests,groups,blocked,urls = web_receipt.checked_trace(trace,web_summary,web)
    at = original["cutoff"]
    check(instant(web_summary["audit_cutoff"])<=instant(at),"REVIEW_TIME")
    replay = merge_routes(apple,web,cutoff=at,failures=a["failures"]+web_summary["failures"])
    check(canonical(replay)==canonical(original),"REVIEW_PARENT")
    measured = merge_routes(apple,web,cutoff=at,failures=a["failures"]+blocked)
    check(measured["groups"]==original["groups"] and measured["admitted"]==0 and
          all(original["routes"][k]["records"]==measured["routes"][k]["records"] for k in (APPLE,WEB)),
          "REVIEW_SEPARATION")
    coverage = assess_run(measured,apple=a,web=groups,trace=requests,at=at)
    return dict(apple=a,web=groups,trace=requests,report=measured,metrics=coverage,links=urls)
