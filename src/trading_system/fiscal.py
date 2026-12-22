"""Point-in-time company checks shared by M1, M2 and both research pages.

Use after validating news.company. The independent reviewer supplies the fiscal
calendar, field observations and verified digest. A digest alone grants no access.
"""
from __future__ import annotations

from dataclasses import dataclass

from .core import ET, canonical, check, digest, instant
from .statement_index import _day


@dataclass(frozen=True, repr=False)
class FiscalCheck:
    pin: str
    units: tuple  # (period_end, metric, approved display multiplier)
    originals: tuple  # (publisher, channel, target, immutable version, checksum)
    cells: tuple = ()  # local only, never projected or used in a message


def check_batch(checks):
    """Before releasing any part of one batch, check each immutable edition once."""
    seen, columns, positions, measures = {}, {}, {}, {}
    for reviewed in checks:
        check(type(reviewed) is FiscalCheck, "FISCAL_BATCH")
        for publisher, channel, target, version, sha in reviewed.originals:
            key = publisher, channel, target, version
            check(seen.setdefault(key, sha) == sha, "DOCUMENT_CONFLICT")
        for key, cell, direct in reviewed.cells:
            sha, pos = key
            check(columns.setdefault(key, cell) == cell
                  and positions.setdefault((sha, cell), pos) == pos, "FISCAL_AMBIGUOUS")
            # A missing vendor mapping cannot borrow authority from another
            # share class. Compare the explicit absence in either order.
            check(measures.setdefault(key, direct) == direct, "FISCAL_DIRECT_REUSE")


def _scope(company):
    keys = ("company_id", "instrument_id", "list_version", "research_as_of")
    return {k: company[k] for k in keys}


def _present(s):
    return type(s) is str and bool(s.strip())


def _research_clock(cutoff, research, evidence, disclosures):
    at = instant(research)
    check(at <= cutoff and all(instant(t) <= at for t in evidence)
          and all(instant(t) <= at for t in disclosures), "FUTURE_RESEARCH")
    return at


def _disclosure(end, disclosed_at):
    stamp = instant(disclosed_at)
    check(_day(end) <= stamp.astimezone(ET).date(), "PERIOD_AFTER_DISCLOSURE")
    return stamp


def _timeline(company, cutoff):
    evidence, quarters = company["evidence"], company["quarters"]
    holdings = company["institutional_holdings"]
    at = _research_clock(cutoff, company["research_as_of"],
                         (e["available_at"] for e in evidence),
                         (v["disclosed_at"] for rows in (quarters, holdings) for v in rows))
    day = at.astimezone(ET).date()
    analyst = company["analyst_snapshot"]
    check(_day(company["valuation"]["as_of"]) <= day
          and (analyst is None or _day(analyst["as_of"]) <= day), "RESEARCH_SNAPSHOT")
    sources = {}
    for e in evidence:
        available = instant(e["available_at"])
        source_day = _day(e["source_date"])
        check(_present(e["field"]) and _present(e["source_ref"])
              and source_day <= available.astimezone(ET).date(), "RESEARCH_EVIDENCE")
        sources.setdefault(e["source_ref"], []).append((source_day, available))
    # A single fund-independent corporate window does not apply to 13F.
    for holding in holdings:
        check(_present(holding["change_ref"]), "HOLDING_REF")
        _disclosure(holding["quarter_end"], holding["disclosed_at"])
    seen = set()
    for row in quarters:
        end = row["period_end"]
        check(end not in seen, "DUPLICATE_FISCAL_PERIOD")
        seen.add(end)
        disclosed = _disclosure(end, row["disclosed_at"])
        check(_present(row["currency"]) and row["source_ref"] in sources and any(
            disclosed <= available for _, available in sources[row["source_ref"]]),
            "QUARTER_SOURCE")
    return at, sources


def review_digest(company, manifest):
    """Preimage specification for the independent verifier, never an approval."""
    return digest(canonical(["fiscal-review-v1", company, manifest]))


def check_company(company, cutoff, *, proof=None):
    """Recheck the decoded snapshot, its reported gaps and trusted fiscal inputs.

    The parent must authenticate the off-channel pin and verify the original
    envelope and bytes. The M4 manifest additionally covers those packet hashes.
    """
    try:
        at, sources = _timeline(company, cutoff)
        gaps = company["missing_fields"]
        check(all(_present(s) for s in gaps), "MISSING_REASON")
        if not company["quarters"] and proof is None:
            check("quarters" in gaps, "NO_QUARTER_EVIDENCE")
            return FiscalCheck(digest(canonical(["no-fiscal-rows-v1", company])), (), ())
        check(type(proof) is dict and proof.keys() == {"manifest", "verified_digest"},
              "MISSING_FISCAL_PROOF")
        manifest = proof["manifest"]
        pin = review_digest(company, manifest)
        check(pin == proof["verified_digest"], "FISCAL_BINDING")
        check(type(manifest) is dict and manifest["scope"] == _scope(company), "FISCAL_SCOPE")
        if not company["quarters"]:
            check(manifest.keys() == {"scope", "quarter_gap"}
                  and manifest["quarter_gap"] in gaps, "NO_QUARTER_EVIDENCE")
            return FiscalCheck(pin, (), ())
        from .fiscal_evidence import verified_fields
        units, originals, cells = verified_fields(company, at, sources, manifest)
        return FiscalCheck(pin, units, originals, cells)
    except (KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        raise ValueError("FISCAL_INPUT") from None
