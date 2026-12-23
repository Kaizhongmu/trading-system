"""Local, provisional M0 previews. Caller verifies the evidence file independently."""
from __future__ import annotations

import re
from bisect import bisect_left
from datetime import date
from fractions import Fraction

from .core import ET, canonical, check, digest, instant, validate


# Positional order in the candidate review packet. D41–48 weights in percent.
_WEIGHTS = dict(barrier=25, growth=15, profitability=15, maturity=15,
                demand_fit=20, rule40=10)
_NA = ["growth", "profitability"]


def _total(values, lengths):
    check(type(values) is list and len(values) in lengths and all(
        type(v) is str and re.fullmatch(r"-?[0-9]{1,18}(?:\.[0-9]{1,12})?", v)
        for v in values), "RESEARCH_AMOUNT")
    return sum(map(Fraction, values))


def rule40(entry):
    """Compute only the sixth component. No membership, weights or total implied."""
    revenue = _total(entry["revenue"], (4,))
    income = _total(entry["operating_income"], (4,))
    prior = _total(entry["prior_revenue"], (1, 4))
    check(revenue > 0 and prior > 0, "RESEARCH_REVENUE")
    pct = 100 * (revenue / prior - 1 + income / revenue)
    return pct, 1 + bisect_left((0, 20, 40, 60), pct)


def _row(company, entry, version, session, batch):
    for key in ("candidate_sha256", "ledger_sha256"):
        check(re.fullmatch("[0-9a-f]{64}", entry[key]), "RESEARCH_SOURCE")
    pct, band = rule40(entry)
    items = company["scores"]
    check(type(items) is list and len(items) == len(_WEIGHTS), "RESEARCH_FIELDS")
    scores = {}
    rationales = {}
    for key, item in zip(_WEIGHTS, items):
        value = item["value"]
        check(value is None if key in _NA else type(value) is int and 1 <= value <= 5,
              "RESEARCH_SCORE")
        check(type(item["reason"]) is str and item["reason"].strip(), "RESEARCH_REASON")
        scores[key] = value
        rationales[key] = item["reason"]
    check(scores["rule40"] == band, "RESEARCH_T01")
    points = {k: w * scores[k] for k, w in _WEIGHTS.items() if k not in _NA}
    missing = sum(_WEIGHTS[k] for k in _NA)
    subtotal = sum(points.values())
    row = dict(
        instrument_id=company["symbol"], membership="regular", list_version=version,
        company_snapshot_ref="sha256:" + entry["candidate_sha256"],
        score_version=batch + "-T01-preview", weight_version="D41-48-preview",
        mode="preview", effective_session=session, scores=scores, rule40_pct=float(pct),
        rationales=rationales, weights={k: w / 100 for k, w in _WEIGHTS.items()},
        contributions={k: None if k in _NA else points[k] / 100 for k in _WEIGHTS},
        missing_fields=_NA.copy(), provisional=True, covered_weight=(100 - missing) / 100,
        total=None, provisional_interval=dict(lower=(subtotal + missing) / 100,
                                              upper=(subtotal + 5 * missing) / 100),
        rank=None, precision_eligible=False)
    validate("news.score", row)
    return row


def score_rows(review: dict, evidence: dict, *, list_version: str,
               effective_session: str) -> list[dict]:
    """Use the actual ET preview activation date. Caller enforces live expiry by instant."""
    try:
        check(review["purpose"] == "candidate_review" and type(review["schema"]) is int
              and review["schema"] == 1
              and review["batch"] == evidence["batch"] and list_version.strip()
              and evidence["unit"] == "USD million", "RESEARCH_SCOPE")
        body = {k: v for k, v in evidence.items() if k != "checksum"}
        check(digest(canonical(body)) == evidence["checksum"]
              and digest(canonical(review)) == evidence["review_digest"], "RESEARCH_BINDING")
        quarters = evidence["quarters"]
        check(type(quarters) is list and len(quarters) == 4 and all(
            re.fullmatch(r"[0-9]{4}Q[1-4]", q) for q in quarters), "RESEARCH_QUARTERS")
        periods = [int(q[:4]) * 4 + int(q[-1]) for q in quarters]
        check(periods == list(range(periods[0], periods[0] + 4)), "RESEARCH_ORDER")
        start, end = instant(review["as_of"]), instant(review["valid_until"])
        day = date.fromisoformat(effective_session)
        check(start < end and start.astimezone(ET).date() <= day <= end.astimezone(ET).date(),
              "RESEARCH_SESSION")
        companies = review["companies"]
        entries = evidence["companies"]
        check(type(companies) is list and companies and type(entries) is dict
              and len(companies) == len(entries)
              and {c["symbol"] for c in companies} == set(entries), "RESEARCH_UNIVERSE")
        rows = []
        for company in companies:
            check(instant(company["observation_at"]) <= start, "RESEARCH_FUTURE")
            rows.append(_row(company, entries[company["symbol"]], list_version,
                             effective_session, review["batch"]))
        return rows
    except (KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError("RESEARCH_INPUT") from exc
