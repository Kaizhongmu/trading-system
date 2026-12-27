"""Reviewed, as-of revenue inputs for isolated daily candidates only."""
from __future__ import annotations

from decimal import Decimal, localcontext

from ..core import check, instant
from . import revenue_guidance
from .daily_data import pin
from .research_evidence import ERRORS, _verified

KIND = "revenue_guidance"


def _gap(actual, bounds):
    """Signed departure from the closed range, never the nearest-edge diagnostic."""
    if type(bounds) not in (list, tuple) or len(bounds) != 2:
        return None
    try:
        with localcontext() as ctx:
            ctx.prec = 80
            a, lo, hi = map(Decimal, (actual, *bounds))
            mid = (lo + hi) / 2
            if not all(x.is_finite() for x in (a, lo, hi, mid)) or not (
                0 <= lo < hi and mid > 0 and a >= 0
            ):
                return None
            return float((a - min(hi, max(lo, a))) / mid)
    except (ArithmeticError, TypeError, ValueError):
        return None


def candidate_input(feed, settings, target, cutoff):
    """Recompute the independently reviewed comparison at the daily input cutoff."""
    if feed.book.mode not in ("fixture", "replay"):
        return None
    try:
        scope = pin(settings)
        versions = {}
        for received, record in feed.envelopes(KIND, cutoff):
            subject = record["subject"]
            if subject["target"] == target and subject["selection_ref"] == scope:
                versions.setdefault(pin(record), (received, subject, record["review"]))
        if len(versions) != 1:
            return None
        received, subject, review = next(iter(versions.values()))
        key, receipt = pin(subject), pin(review)
        check(review["subject_kind"] == KIND and review["source_sha256"] == key, "GUIDANCE_REVIEW")
        reviewed, ready = _verified(subject, {key: review}, {key: received, receipt: received})
        result = revenue_guidance.compare(subject["packet"])
        check(
            result["status"] == "research"
            and result["symbol"] == settings["symbol"]
            and pin(result) == subject["comparison_ref"]
            and instant(result["available_at"])
            <= instant(result["as_of"])
            <= instant(subject["available_at"])
            <= instant(reviewed)
            <= instant(received)
            <= instant(cutoff),
            "GUIDANCE_NOT_READY",
        )
        value = _gap(result["actual"], result["bounds"])
        if value is None:
            return None
        return dict(
            value=value,
            quarter=result["quarter"],
            comparison_ref=subject["comparison_ref"],
            review=receipt,
            comparison_available_at=result["available_at"],
            available_at=ready,
            cutoff=cutoff,
        )
    except ERRORS + (ArithmeticError,):
        return None
