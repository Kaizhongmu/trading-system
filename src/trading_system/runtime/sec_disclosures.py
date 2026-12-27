"""Read-only Item 2.02 provenance for Agent 3. No retrieval, classification or approval."""
from __future__ import annotations

import re

from ..core import check, instant
from ..news_routes import WEB
from .brief_material import TextProof, source
from .research_evidence import ref
from .research_sources import reference
from .sec_facts import _cik


def filing_items(form, raw):
    """SEC submissions supplies a comma-separated field, not an earnings flag."""
    codes = [v.strip() for v in raw.split(",")] if type(raw) is str else []
    if not codes or not all(re.fullmatch(r"[0-9]{1,2}\.[0-9]{2}", v) for v in codes):
        return None, "unknown"
    if form not in ("8-K", "8-K/A") or "2.02" not in codes:
        return codes, "absent"
    return codes, "original" if form == "8-K" else "amendment"


_RELEASE = re.compile(r"\b(?:press|news|earnings)\s+release\b", re.I)
_ITEM = re.compile(r"\bitem\s+([0-9]{1,2}\.[0-9]{2})\b", re.I)
_NUMBER = re.compile(r"\b99\.[0-9]+\b")


class FilingProof(TextProof):
    """Use the same static visibility rules as the material proof. Never execute HTML."""

    def __init__(self):
        super().__init__()
        self.blocks = []
        self.links = []
        self.words = []
        self.table_row = False
        self.has_base = False
        self.anchor = None

    def handle_starttag(self, tag, attrs):
        if tag == "base":
            self.has_base = True
        super().handle_starttag(tag, attrs)
        if tag == "a" and self.in_body and not self.hidden:
            urls = [v for k, v in attrs if k == "href"]
            if urls:
                self.anchor = (urls[0] if len(urls) == 1 else None, len(self.words))

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor:
            href, start = self.anchor
            self.links.append((href, "".join(self.words[start:])))
            self.anchor = None
        super().handle_endtag(tag)

    def handle_data(self, data):
        super().handle_data(data)
        if self.in_body and not self.hidden:
            self.words.append(data)

    def _boundary(self, tag, params=None):
        super()._boundary(tag, params)
        if tag not in self.BLOCK:
            return
        if tag == "tr" or not self.table_row:
            if self.words:
                self.blocks.append((" ".join("".join(self.words).split()), self.links))
            self.links, self.words, self.anchor = [], [], None
        else:
            self.words.append(" ")
        if tag == "tr":
            self.table_row = params is not None

    def exhibits(self, lead):
        """Require both the Item 2.02 release reference and its unambiguous linked exhibit.

        Item 9.01 and Regulation S-K 601(b)(99) allow other kinds of exhibits. A
        filename, a matching directory, or the number alone is insufficient.
        """
        if lead.get("item_202") not in ("original", "amendment"):
            return []
        folder = _directory(lead)
        check(_document(lead["source_url"], folder), "SEC_PRIMARY")
        if self.has_base or not self.ended:
            return []
        item = None
        cited, files, issuer = set(), {}, set()
        for text, links in self.blocks:
            match = _ITEM.match(text)
            if match:
                item = match[1]
            if not _RELEASE.search(text):
                continue
            numbers = set(_NUMBER.findall(text))
            if item == "2.02" and len(numbers) == 1 and re.search(r"\bexhibit\s+99\.", text, re.I):
                cited.update(numbers)
            if len(links) != 1:
                continue
            href, label = links[0]
            if not href or not (_RELEASE.search(label) or _NUMBER.search(label)):
                continue
            if (
                item == "2.02"
                and _RELEASE.search(label)
                and (link := reference(href))
                and link["host"] != "sec.gov"
                and not link["host"].endswith(".sec.gov")
            ):
                # Gate the host again against the actual issuer configuration at use time.
                issuer.add(ref(href))
            if item not in ("2.02", "9.01") or len(numbers) != 1:
                continue
            if href.startswith("/Archives/"):
                url = "https://www.sec.gov" + href
            elif re.fullmatch(r"[a-zA-Z0-9._-]+", href):
                url = folder + href
            else:
                url = href
            if url != lead["source_url"] and _document(url, folder):
                files.setdefault(next(iter(numbers)), set()).add(url)
        result = [
            dict(number=n, url=next(iter(urls)))
            for n, urls in sorted(files.items())
            if n in cited and len(urls) == 1
        ]
        result.extend(dict(issuer_url_ref=value) for value in sorted(issuer))
        return result


def _directory(lead):
    cik = _cik(lead.get("cik"))
    accession = lead.get("accession")
    check(
        type(accession) is str and re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", accession),
        "SEC_ACCESSION",
    )
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/"


def _document(url, folder):
    return (
        reference(url) and url.startswith(folder) and re.fullmatch(r"[a-zA-Z0-9._-]+", url[len(folder) :])
    )


def _material(book, at, key, lookup, head):
    lead, received = source(book, key, at)
    check(
        lead["channel"] == WEB
        and lead.get("admission") == "lead"
        and not lead.get("missing_original_clock")
        and not lead.get("observation_only"),
        "SEC_LEAD",
    )
    material = lookup.get(key)
    check(material, "SEC_MATERIAL_REQUIRED")
    url = material["source_url"]
    check(
        material["channel"] == WEB
        and lead.get("source_url") == url == lead.get("locator")
        and head[(WEB, url)]["edition"] == material["edition"],
        "SEC_MATERIAL_CHANGED",
    )
    check(
        instant(lead["first_seen_at"])
        <= instant(lead["available_at"])
        <= instant(received)
        <= instant(material["body_seen_at"])
        <= instant(material["at"])
        <= instant(at),
        "SEC_RECEIPT_CLOCK",
    )
    return lead, material


def bind(book, at, *, symbol, filing_ref, release_ref, config):
    """Bind a release to a filing as of a cutoff. Return evidence only, never an event."""
    from .brief_build import material_sources
    from .connections import _check_filings

    check(book.mode in ("local", "fixture"), "SEC_MODE")
    _, issuers, _ = _check_filings(config)
    mapped = config.get("financials", {}).get(symbol)
    check(mapped, "SEC_SYMBOL_SCOPE")
    lookup, head = material_sources(book, at)
    lead, filing = _material(book, at, filing_ref, lookup, head)
    cik = _cik(mapped)
    check(
        lead.get("method") == "sec_submissions"
        and lead.get("publisher") == "SEC"
        and lead.get("cik") == cik
        and _document(filing["source_url"], _directory(lead))
        and re.fullmatch("[a-f0-9]{64}", lead.get("request_sha256") or ""),
        "SEC_PRIMARY",
    )
    names = lead.get("sec_tickers")
    check(
        type(names) is list
        and symbol.replace(".", "-") in {s.replace(".", "-") for s in names if type(s) is str},
        "SEC_SYMBOL_MISMATCH",
    )
    check(lead.get("form") != "8-K/A", "SEC_AMENDMENT_REVIEW")
    check(
        lead.get("form") == "8-K"
        and lead.get("item_202") == "original"
        and type(lead.get("items")) is list
        and "2.02" in lead["items"],
        "SEC_ITEM_202_REQUIRED",
    )
    release_lead, release = _material(book, at, release_ref, lookup, head)
    url = release["source_url"]
    link = reference(url)
    check(
        link
        and url != filing["source_url"]
        and release_lead.get("method") in ("web_search", "subscription_web", "issuer_feed"),
        "SEC_RELEASE_SOURCE",
    )
    published = release.get("published_at")
    check(published and instant(published) <= instant(release_lead["first_seen_at"]), "SEC_RELEASE_CLOCK")
    links = filing.get("sec_exhibits", [])
    number = None
    bridge = None
    if link["host"] == "www.sec.gov":
        matched = [r["number"] for r in links if r.get("url") == url]
        check(len(matched) == 1 and _document(url, _directory(lead)), "SEC_EXHIBIT_UNLINKED")
        number = matched[0]
        kind = "exhibit"
    else:
        check(
            link["host"] != "sec.gov"
            and not link["host"].endswith(".sec.gov")
            and any(i["approved_host"] == link["host"] for i in issuers),
            "SEC_ISSUER_SCOPE",
        )
        kind = "issuer"
        if not any(r.get("issuer_url_ref") == ref(url) for r in links):
            # Same publisher, date or headline does not establish the same event.
            matches = []
            for entry in links:
                current = head.get((WEB, entry.get("url")))
                if current and current["body_sha256"] == release["body_sha256"]:
                    matches.append((entry["number"], current))
            check(len(matches) == 1, "SEC_ISSUER_UNLINKED")
            number, current = matches[0]
            _, bridge = _material(book, at, current["lead"], lookup, head)
    # Optional SEC transport metadata is not a publication or intake clock.
    try:
        stamp = instant(lead.get("acceptance_text"))
        accepted = stamp.isoformat() if stamp <= instant(lead["first_seen_at"]) else None
    except ValueError:
        accepted = None
    clocks = [filing["at"], release["at"]]
    if bridge:
        clocks.append(bridge["at"])
    return dict(
        authority="SEC 8-K Item 2.02",
        event_key=ref(["sec-2.02", cik, lead["accession"]]),
        cik=cik,
        accession=lead["accession"],
        filing_ref=filing_ref,
        release_ref=release_ref,
        filing_material_ref=filing["id"],
        release_material_ref=release["id"],
        accepted_at=accepted,
        filing_received_at=filing["at"],
        release_received_at=release["at"],
        bridge_material_ref=bridge["id"] if bridge else None,
        published_at=published,
        available_at=max(clocks, key=instant),
        release_kind=kind,
        body_sha256=release["body_sha256"],
        exhibit_number=number,
    )
