"""Bind reviewed issuer disclosures to Agent 3 without inferring an event from a filing."""
from __future__ import annotations

import re

from ..core import check, instant
from ..news_routes import WEB
from .research_evidence import ref
from .sec_disclosures import bind, indexed

PREFIX = "sec-2.02:"


def candidate(lead, urls, document_id):
    """Discovery only. No filename or accession by itself grants access or proves a release."""
    location = lead.get("source_url") or ""
    if lead.get("method") != "sec_submissions" or "/" not in location:
        return False
    folder = location.rsplit("/", 1)[0] + "/"
    if document_id.startswith(PREFIX):
        return document_id == PREFIX + str(lead.get("accession")) and all(
            u.startswith(folder) for u in urls if u.startswith("https://www.sec.gov/Archives/")
        )
    return any(u.startswith(folder) for u in urls)


def _linked(filing, body, head):
    for link in filing.get("sec_exhibits", []):
        if link.get("issuer_url_ref") == ref(body["source_url"]):
            return True
        other = head.get((WEB, link.get("url")))
        if other and other["body_sha256"] == body["body_sha256"]:
            return True
    return False


def _support(material):
    return dict(article_id="original-" + ref([WEB, material["source_url"]]), edition=material["edition"])


def attach(book, at, job, filings, evidence, lookup, head):
    """Only an explicit reviewed event can use a matched 2.02 primary + separate original."""
    from .connections import private_config

    if job["type"] not in ("earnings", "guidance"):
        return
    document = job["document_id"]
    explicit = document.startswith(PREFIX)
    # An archive exhibit stays pending even if the proposal used a generic
    # web document id. Check every source, including mixed IR / archive packets.
    filings = [lead for lead in filings if indexed(lead)]
    for key in job["article_refs"]:
        url = evidence[key]["source_url"]
        if re.match(r"https://(?:[a-z0-9.-]+\.)?sec\.gov/archives(?:/|$)", url, re.I):
            check(any(candidate(row, {url}, "") for row in filings), "SEC_FILING_REQUIRED")
    matches = {}
    for lead in filings:
        primary = ref(lead)
        material = lookup.get(primary) or {}
        for key in job["article_refs"]:
            article = evidence[key]
            url = article["source_url"]
            same = candidate(lead, {url}, "")
            named = explicit and candidate(lead, set(), document)
            if same and lead.get("form") in ("8-K", "8-K/A"):
                check(url != lead["source_url"], "SEC_RELEASE_REQUIRED")
            if not (
                named
                or (same and lead.get("form") in ("8-K", "8-K/A"))
                or _linked(material, article, head)
            ):
                continue
            check(not explicit or named, "SEC_CONFLICTING_FILINGS")
            matches.setdefault(primary, []).append(key)
    if not matches:
        check(not explicit, "SEC_FILING_REQUIRED")
        return
    check(len(matches) == 1, "SEC_CONFLICTING_FILINGS")
    primary, keys = next(iter(matches.items()))
    check(primary in lookup, "SEC_MATERIAL_REQUIRED")
    home = book.root.parent if book.mode == "local" else book.root
    config = private_config(home, "sources.json")
    releases = []
    dependencies = {primary: _support(lookup[primary])}
    for key in sorted(keys):
        article = evidence[key]
        check(
            article.get("credibility") == "official"
            and article.get("facts")
            and job["symbol"] in article["symbols"],
            "SEC_RELEASE_FACT_REQUIRED",
        )
        proof = bind(
            book,
            at,
            symbol=job["symbol"],
            filing_ref=primary,
            release_ref=article["lead_ref"],
            config=config,
        )
        check(
            proof["body_sha256"] == article["body_sha256"]
            and proof["release_material_ref"] == article["material_ref"]
            and instant(proof["published_at"]) == instant(article["published_at"]),
            "SEC_RELEASE_EDITION",
        )
        if bridge := proof["bridge_material_ref"]:
            # bind verifies the edition against head. A layout-only refresh
            # can leave the original byte witness exclusively in lookup.
            witness = next((v for v in lookup.values() if v["id"] == bridge), None)
            check(witness, "SEC_MATERIAL_REQUIRED")
            dependencies[bridge] = _support(witness)
        releases.append(dict(proof, article_ref=key))
    # Same accession, stable parent for independent earnings and guidance claims.
    main = releases[0]
    job.update(
        document_id=PREFIX + main["accession"],
        window_ref=main["event_key"],
        disclosure=dict(releases=releases, support=list(dependencies.values())),
    )


def reviewed(job, evidence):
    """Recheck the evaluated evidence, including the later of all required receipt clocks."""
    if "disclosure" not in job:
        return {}
    check(job["type"] in ("earnings", "guidance") and job.get("packet_ref"), "SEC_REVIEW")
    proof = job["disclosure"]
    rows = proof["releases"]
    check(rows and proof["support"], "SEC_RELEASE_REQUIRED")
    voted = min(instant(v["at"]) for v in job["ballots"])
    for row in rows:
        check(row["article_ref"] in job["article_refs"], "SEC_REVIEW")
        article = evidence[row["article_ref"]]
        check(
            row["authority"] == "SEC 8-K Item 2.02"
            and row["release_kind"] in ("issuer", "exhibit")
            and re.fullmatch("[0-9a-f]{64}", row["filing_ref"])
            and (
                row["accepted_at"] is None
                or instant(row["accepted_at"]) <= instant(row["filing_received_at"])
            )
            and (
                (row["release_kind"] == "issuer" and row["exhibit_number"] is None)
                or re.fullmatch(r"99\.[0-9]+", row["exhibit_number"])
            )
            and re.fullmatch(r"\d{10}-\d{2}-\d{6}", row["accession"])
            and row["event_key"] == job["window_ref"] == ref(["sec-2.02", row["cik"], row["accession"]])
            and job["document_id"] == PREFIX + row["accession"]
            and article["credibility"] == "official"
            and article["facts"]
            and row["release_ref"] == article["lead_ref"]
            and row["release_material_ref"] == article["material_ref"]
            and row["body_sha256"] == article["body_sha256"]
            and instant(row["published_at"])
            == instant(article["published_at"])
            <= instant(row["release_received_at"])
            <= instant(row["available_at"])
            <= voted
            and instant(row["filing_received_at"]) <= instant(row["available_at"]),
            "SEC_RELEASE_BINDING",
        )
    lead = min(rows, key=lambda r: (r["release_kind"] != "exhibit", r["article_ref"]))
    return dict(
        disclosure=dict(
            accession=lead["accession"],
            filing_ref=lead["filing_ref"],
            accepted_at=lead["accepted_at"],
            filing_received_at=lead["filing_received_at"],
            ready_at=max((row["available_at"] for row in rows), key=instant),
            releases=[
                {
                    k: r[k]
                    for k in (
                        "release_kind",
                        "exhibit_number",
                        "article_ref",
                        "published_at",
                        "release_received_at",
                    )
                }
                for r in rows
            ],
        )
    )
