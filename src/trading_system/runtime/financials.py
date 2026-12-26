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
    latest = next(
        (
            data
            for _, data, _ in book.rows("financial_review", at, descending=True)
            if data["symbol"] == job["symbol"]
        ),
        None,
    )
    if not latest or not latest["quarters"]:
        return None
    rows = []
    origins = []
    for q in latest["quarters"]:
        pin = q["source_ref"]
        origin = latest["origins"][pin]
        links = [
            k
            for k, r in documents.items()
            if r["source_url"] == origin["document"]
            and r["credibility"] == "official"
            and job["symbol"] in r["symbols"]
            and instant(q["disclosed_at"]) <= instant(r["available_at"]) <= instant(at)
        ]
        if len(links) != 1:
            return None
        row = dict(q, source_ref=links[0], financial_origin=pin)
        rows.append(row)
        origins.append(origin)
    if job.get("quarters"):
        from .research_companies import _AMOUNTS, _amount

        check(
            len(rows) == len(job["quarters"])
            and all(
                all(_amount(a.get(k)) == _amount(b.get(k)) for k in _AMOUNTS)
                and all(a[k] == b[k] for k in ("unit", "quarter", "period_end", "source_ref"))
                for a, b in zip(rows, job["quarters"])
            ),
            "SEC_VALUES_DISAGREE",
        )
    job.update(quarters=rows, financial_receipt=latest["id"], financial_version=latest["version"])
    return dict(version=latest["version"], id=latest["id"], origins=origins, gaps=latest["gaps"])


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
