"""Offline evidence for an indirect company reference in a sealed public census.

Read three pinned, normalized extracts from official pages. Their digests bind the
recorded fields, not the original HTML or the identity of the person recording
them. No network, approval, company selection, scoring or journal writes.
"""
from __future__ import annotations

import re

from ..core import ET, check, decode, digest, instant
from .owner_flow import discovery_settings
from .public_company import _name
from .public_research import project
from .research_evidence import packet_reference, ref, text
from .sec_facts import _cik, _date

VERSION = "subsidiary-disclosure/1"
_COMMON = {"kind", "reading", "recorded_at", "url"}
_FIELDS = {
    "sam_award": {"notice_type", "award", "recipient", "uei", "award_date", "published_at", "precision"},
    "sec_index": {"accession", "cik", "issuer", "accepted_at", "document", "document_type"},
    "sec_subsidiaries": {"issuer", "as_of", "subsidiary", "jurisdiction"},
}


def _extract(read, pin, kind, cutoff):
    check(packet_reference(pin), "EXTRACT_REF")
    raw = read(pin)
    check(type(raw) is bytes and len(raw) <= 8192 and digest(raw) == pin, "EXTRACT_REF")
    row = decode(raw)
    check(type(row) is dict and row.keys() == _COMMON | _FIELDS[kind]
          and row["kind"] == kind and row["reading"] == "official_page_fields", "EXTRACT_KIND")
    check(instant(row["recorded_at"]) <= cutoff, "LATE_EXTRACT")
    return row


def _identity(sam, item):
    check(re.fullmatch(r"https://sam\.gov/opp/[0-9a-f]{32}/view", sam["url"])
          and sam["notice_type"] == "Award Notice (Original)", "SAM_NOTICE")
    award = sam["award"]
    check(re.fullmatch(r"[A-Z0-9-]{1,80}", award) and re.search(r"[A-Z0-9]", award)
          and item["award_id"].startswith("CONT_AWD_")
          and award.replace("-", "") not in {
              part.replace("-", "") for part in item["award_id"][len("CONT_AWD_"):].upper().split("_")
          }, "INDEPENDENT_AWARD")
    check(re.fullmatch(r"[A-Z0-9]{12}", sam["uei"]) and sam["uei"] == item["supplier_uei"]
          and _name(sam["recipient"]) == _name(item["supplier"]), "CONTRACTOR")
    published = instant(sam["published_at"])
    check(sam["precision"] in ("minute", "second")
          and _date(sam["award_date"]) <= published.astimezone(ET).date()
          and published <= instant(sam["recorded_at"]), "AWARD_TIME")


def _relationship(index, exhibit, company, item):
    cik, accession = _cik(index["cik"]), index["accession"]
    document = index["document"]
    check(re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession)
          and index["document_type"] == "EX-21"
          and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,150}\.html?", document), "EXHIBIT")
    base = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/"
    check(index["url"] == base + accession + "-index.htm" and exhibit["url"] == base + document
          and not document.lower().endswith(("-index.htm", "-index.html")),
          "FILING_EDITION")
    accepted = instant(index["accepted_at"])
    check(_date(exhibit["as_of"]) <= accepted.astimezone(ET).date()
          and accepted <= min(instant(index["recorded_at"]), instant(exhibit["recorded_at"])),
          "DISCLOSURE_TIME")
    check(_name(company["name"]) == _name(item["parent"]) == _name(index["issuer"])
          == _name(exhibit["issuer"]) != _name(item["supplier"])
          and _name(exhibit["subsidiary"]) == _name(item["supplier"])
          and text(exhibit["jurisdiction"]), "SUBSIDIARY")
    return cik


def _classify(book, packet, read, at):
    cutoff = instant(at)
    check(book.mode in ("local", "fixture")
          and set(packet) == {"census", "evidence", "sam", "index", "exhibit"}, "RELATION_SCOPE")
    # Reuse the desk's actual scope, expiry and same-edition consumption checks,
    # including a restart or a period change before the next discovery tick.
    settings = book.latest("selection", at) or discovery_settings()
    state = project(book, settings, at, runtime=None)
    check(state.get("status") == "ready" and state["census"]["version"] == packet["census"]
          and instant(state["at"]) <= cutoff < instant(state["next_at"]), "CENSUS_EDITION")
    candidates = [(company, e) for company in state["pending_companies"] for e in company["evidence"]
                  if e["ref"] == packet["evidence"] and e.get("match") == "parent_name"
                  and e.get("origin") != "buyer_news"]
    check(len(candidates) == 1, "INDIRECT_REFERENCE")
    company, item = candidates[0]
    sam = _extract(read, packet["sam"], "sam_award", cutoff)
    index = _extract(read, packet["index"], "sec_index", cutoff)
    exhibit = _extract(read, packet["exhibit"], "sec_subsidiaries", cutoff)
    _identity(sam, item)
    cik = _relationship(index, exhibit, company, item)
    # The earlier list describes its explicit as-of date only. A second award
    # corroborates the contractor's identity and never adds a demand vote.
    available = max(state["at"], *(r["recorded_at"] for r in (sam, index, exhibit)), key=instant)
    return dict(method=VERSION, status="listed_in_exhibit_21", scope="relationship_only",
                proposal=state["proposal"]["version"], handoff=state["handoff"]["version"],
                census=state["census"]["version"],
                evidence=item["ref"], symbol=company["symbol"], issuer_cik=cik,
                supplier=item["supplier"], subsidiary_as_of=exhibit["as_of"], available_at=available,
                sources=[dict(extract=packet[k], url=row["url"], recorded_at=row["recorded_at"])
                         for k, row in (("sam", sam), ("index", index), ("exhibit", exhibit))])


def classify(book, packet, read, *, at):
    """Resolve one existing indirect reference. Missing or conflicting facts stay unknown."""
    try:
        data = _classify(book, packet, read, at)
    except (ValueError, KeyError, TypeError, OSError, OverflowError, AttributeError, RecursionError) as exc:
        code = str(exc) if isinstance(exc, ValueError) else ""
        reason = code if re.fullmatch(r"[A-Z_]{2,40}", code) else "INCOMPLETE_EVIDENCE"
        return dict(method=VERSION, scope="relationship_only", status="unknown", reason=reason)
    return dict(data, version=ref(data))
