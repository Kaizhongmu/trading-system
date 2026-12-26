"""Pair two owner-held or explicitly enabled SEC snapshots. Never infer listing status."""
from __future__ import annotations

from http.client import HTTPException
import re
from time import sleep

from ..core import check, digest, instant
from . import research_sources as sources
from .book import ticker
from .brief_material import read_private
from .inputs import Feed
from .integrity import require_environment
from .research_evidence import ref
from .sec_facts import _cik, _json, project
from .workspace import configure_ca, private, save

LIMIT = 48 * 1024 * 1024


def _download(book, cik):
    from .connections import _check_filings, private_config

    check(book.mode == "local", "OFFLINE_ONLY")
    ids, _, agent = _check_filings(private_config(book.root.parent, "sources.json"))
    check(cik in {_cik(i) for i in ids}, "CIK_SCOPE")
    check(re.search(r"[^\s@]+@[^\s@]+\.[a-zA-Z]{2,}", agent), "SEC_CONTACT_REQUIRED")
    configure_ca()
    root = "https://data.sec.gov/"
    try:
        sub = sources._get(f"{root}submissions/CIK{cik}.json", agent)
        sleep(0.25)
        facts = sources._get(f"{root}api/xbrl/companyfacts/CIK{cik}.json", agent, limit=LIMIT)
        return sub, facts
    except (HTTPException, OSError, ValueError) as exc:
        raise ValueError("SEC_UNAVAILABLE_OR_INVALID") from exc


def _retain(folder, raw):
    path = folder / (digest(raw) + ".json")
    if not path.exists():
        try:
            save(path, raw)
            path.chmod(0o600)
        except FileExistsError:
            pass
    check(read_private(path, limit=LIMIT) == raw, "SEC_RECEIPT_CHANGED")


def receive(book, *, symbol, cik, clock, files=(), download=False):
    """Receive only as of now. A new filing snapshot never backdates a previous conclusion."""
    check(book.mode in ("local", "fixture"), "FINANCIAL_MODE")
    start = clock()
    config = book.latest("selection", start)
    symbol, cik = ticker(symbol), _cik(cik)
    check(config and symbol in (config["symbol"], *config["peers"]), "FINANCIAL_SCOPE")
    check(len(files) == (0 if download else 2), "SEC_PAIR_REQUIRED")
    if download:
        pair = _download(book, cik)
    else:
        pair = tuple(read_private(path, limit=LIMIT, cutoff=start) for path in files)
    fixture = book.mode == "fixture"
    at = clock()
    check(instant(start) <= instant(at), "FINANCIAL_CLOCK")
    for raw in pair:
        require_environment(dict(record=_json(raw), fixture=fixture), book.mode)
    key = ref([symbol, cik, *map(digest, pair)])
    prior = book.read("financial_review", key)
    directory = private((book.root if fixture else book.root.parent) / "financial-receipts")
    if prior:
        for raw in pair:
            _retain(directory, raw)
        return prior
    data = project(*pair, symbol=symbol, received_at=at, as_of=at)
    check(cik == data["cik"], "SEC_CIK_MISMATCH")
    for raw in pair:
        _retain(directory, raw)
    feed = Feed(book)
    leads = {}

    def record():
        for pin, origin in data["origins"].items():
            url = origin["document"]
            if not url:
                continue
            lead = sources._lead(
                "SEC",
                origin["form"] + " · " + origin["accession"],
                url,
                "SEC",
                start,
                at,
                tier="official",
                method="sec_companyfacts",
            )
            lead.update(
                article_id=ref([key, url]),
                accession=origin["accession"],
                financial_receipt=key,
                acceptance_text=origin["accepted_at"],
            )
            leads[pin] = ref(lead)
            feed.put(dict(kind="news", record=lead, available_at=at, fixture=fixture), received=at)
        book.send(
            "financial_review",
            key,
            dict(
                data,
                id=key,
                mode=book.mode,
                lead_refs=leads,
                method="approved_public" if download else "owner_files",
            ),
        )

    book.once("financial/" + key, at, record)
    return book.read("financial_review", key)


def attach(book, job, documents, at):
    """Attach only a complete, exact set of corresponding filings before review.

    A table never substitutes for a missing source, a qualification assertion or an opinion.
    If a draft explicitly supplied numbers, discrepancies have to be reconciled.
    """
    if job["kind"] != "company" or not job.get("symbol"):
        return None
    from .research_companies import _AMOUNTS, _amount

    history = [data for _, data, _ in book.rows("financial_review", at, descending=True)]
    latest = next((data for data in history if data["symbol"] == job["symbol"]), None)
    observed = {}
    for packet in history:
        for row in packet["quarters"]:
            filing = packet["origins"][row["source_ref"]]
            if filing["document"]:
                observed.setdefault(filing["document"], []).append((packet, row, filing))
    attached = {}
    for key, doc in documents.items():
        matches = observed.get(doc.get("source_url"))
        if not matches:
            continue
        same = [x for x in matches if x[0]["symbol"] == job["symbol"]]
        if not same:
            # An outside company's filing may document the industry, never the target's figures.
            check(
                key != job.get("status_ref")
                and key != job.get("liquidity_ref")
                and all(q["source_ref"] != key for q in job.get("quarters", [])),
                "SEC_FILING_SUBJECT",
            )
            continue
        packet, row, origin = same[0]
        check(
            packet["id"] == latest["id"]
            and doc["credibility"] == "official"
            and job["symbol"] in doc["symbols"],
            "SEC_FILING_SUBJECT",
        )
        check(
            instant(origin["accepted_at"])
            <= instant(doc["published_at"])
            <= instant(doc["available_at"])
            <= instant(at)
            and instant(row["disclosed_at"]) <= instant(doc["available_at"]),
            "SEC_FILING_CLOCK",
        )
        check(row["quarter"] not in attached, "SEC_DOCUMENT_CONFLICT")
        attached[row["quarter"]] = (key, row, origin)
    if not attached:
        return None
    # Validate the intersection before any completeness decision. Missing a fourth filing
    # must never turn off the checks on the other three.
    by_key = {key: q for key, q, _ in attached.values()}
    declared = job.get("quarters", [])
    for raw in declared:
        expected = by_key.get(raw["source_ref"])
        if expected is None:
            check(raw["quarter"] not in attached, "SEC_VALUES_DISAGREE")
            continue
        check(
            all(expected[k] == raw[k] for k in ("quarter", "unit", "period_end", "basis"))
            and all(
                raw.get(k) is None
                or expected.get(k) is not None
                and _amount(raw[k]) == _amount(expected[k])
                for k in _AMOUNTS
            ),
            "SEC_VALUES_DISAGREE",
        )
        doc = documents[raw["source_ref"]]
        check(
            instant(doc["published_at"]) <= instant(raw["disclosed_at"]) <= instant(doc["available_at"]),
            "SEC_FILING_CLOCK",
        )
        raw["financial_origin"] = expected["source_ref"]
    complete = len(attached) == len(latest["quarters"])
    if complete and not declared:
        job["quarters"] = [
            dict(row, source_ref=attached[row["quarter"]][0], financial_origin=row["source_ref"])
            for row in latest["quarters"]
        ]
    job.update(financial_receipt=latest["id"], financial_version=latest["version"])
    return dict(
        version=latest["version"],
        id=latest["id"],
        complete=complete,
        origins=[item[2] for _, item in sorted(attached.items())],
        gaps=latest["gaps"],
        missing_documents=[q["quarter"] for q in latest["quarters"] if q["quarter"] not in attached],
    )


def summary(packet):
    if not packet:
        return
    return {
        k: packet[k]
        for k in (
            "id",
            "version",
            "symbol",
            "cik",
            "received_at",
            "method",
            "status",
            "review_required",
            "lead_refs",
            "quarters",
            "gaps",
            "orders",
            "production",
        )
    }


def current(book, at):
    view = {}
    for _, data, _ in book.rows("financial_review", at, descending=True):
        if data["symbol"] not in view:
            view[data["symbol"]] = summary(data)
    return list(view.values())
