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


def _download(book, cik, *, symbol, submissions, clock):
    from .connections import _check_filings, private_config

    check(book.mode == "local", "OFFLINE_ONLY")
    scheduled = submissions is not None
    if scheduled:
        check(type(submissions) is bytes and len(submissions) <= LIMIT, "SEC_BYTES")
    configure_ca()

    def authorized():
        config = private_config(book.root.parent, "sources.json")
        ids, _, agent = _check_filings(config)
        if scheduled:
            value = config.get("financials", {}).get(symbol)
            check(value and _cik(value) == cik, "CIK_SCOPE")
        check(cik in {_cik(i) for i in ids}, "CIK_SCOPE")
        check(re.search(r"[^\s@]+@[^\s@]+\.[a-zA-Z]{2,}", agent), "SEC_CONTACT_REQUIRED")
        scope = book.latest("selection", clock())
        check(scope and symbol in (scope["symbol"], *scope["peers"]), "FINANCIAL_SCOPE")
        return agent

    def fetch(path, **kwargs):
        # The rate-limit pause, a pending index or another request can outlive
        # the operator's permission. Do not cache the scope or contact across calls.
        agent = authorized()
        try:
            return sources._get("https://data.sec.gov/" + path, agent, **kwargs)
        except (HTTPException, OSError, ValueError) as exc:
            raise ValueError("SEC_UNAVAILABLE_OR_INVALID") from exc

    if submissions is None:
        submissions = fetch(f"submissions/CIK{cik}.json")
    else:
        authorized()
    sleep(0.25)
    facts = fetch(f"api/xbrl/companyfacts/CIK{cik}.json", limit=LIMIT)
    authorized()
    return submissions, facts


def _retain(folder, raw):
    path = folder / (digest(raw) + ".json")
    if not path.exists():
        try:
            save(path, raw)
            path.chmod(0o600)
        except FileExistsError:
            pass
    check(read_private(path, limit=LIMIT) == raw, "SEC_RECEIPT_CHANGED")


def receive(book, *, symbol, cik, clock, files=(), download=False, submissions=None):
    """Receive only as of now. A new filing snapshot never backdates a previous conclusion."""
    check(book.mode in ("local", "fixture"), "FINANCIAL_MODE")
    start = clock()
    config = book.latest("selection", start)
    symbol, cik = ticker(symbol), _cik(cik)
    check(config and symbol in (config["symbol"], *config["peers"]), "FINANCIAL_SCOPE")
    check(len(files) == (0 if download else 2), "SEC_PAIR_REQUIRED")
    check(download or submissions is None, "SEC_PAIR_REQUIRED")
    if download:
        pair = _download(book, cik, symbol=symbol, submissions=submissions, clock=clock)
    else:
        pair = tuple(read_private(path, limit=LIMIT, cutoff=start) for path in files)
    fixture = book.mode == "fixture"
    at = clock()
    check(instant(start) <= instant(at), "FINANCIAL_CLOCK")
    for raw in pair:
        require_environment(dict(record=_json(raw), fixture=fixture), book.mode)
    key = ref([symbol, cik, *map(digest, pair)])
    first = book.read("financial_review", key)
    directory = private((book.root if fixture else book.root.parent) / "financial-receipts")
    if first:
        check(instant(first["received_at"]) <= instant(at), "FINANCIAL_CLOCK")
        latest = next(
            row
            for _, row, _ in book.rows("financial_review", at, descending=True)
            if row["symbol"] == symbol
        )
        if latest.get("first_receipt", latest["id"]) == key:
            for raw in pair:
                _retain(directory, raw)
            return latest
        # A → B → A is a new review of the original bytes. Keep all previous
        # clocks and decisions, and give this transition its own receipt.
        key = ref([key, latest["id"], at])
    data = project(*pair, symbol=symbol, received_at=at, as_of=at)
    check(cik == data["cik"], "SEC_CIK_MISMATCH")
    if first:
        data.update(
            first_receipt=first["id"],
            first_received_at=first["received_at"],
            replaced_version=latest["version"],
        )
    for raw in pair:
        _retain(directory, raw)
    feed = Feed(book)
    leads = {}
    originals = {}
    for _, row in feed.envelopes("news", at):
        if (
            row.get("method") in ("sec_submissions", "sec_companyfacts")
            and row.get("publisher") == "SEC"
            and row.get("credibility") == "official"
            and row.get("admission") == "lead"
            and not row.get("is_backfill")
            and not row.get("archive_only")
        ):
            originals.setdefault((row.get("source_url"), row.get("accession")), ref(row))

    def record():
        for pin, origin in data["origins"].items():
            url = origin["document"]
            if not url:
                continue
            existing = originals.get((url, origin["accession"]))
            if existing:
                leads[pin] = existing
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


def changed(packet, latest):
    """A later snapshot that covers the cited filings needs a fresh review."""
    if packet.get("kind") != "company":
        return False
    row = latest.get(packet["job"].get("symbol"))
    if (
        not row
        or row["id"] == packet["job"].get("financial_receipt")
        or instant(row["received_at"]) < instant(packet["at"])
    ):
        return False
    if packet["job"].get("financial_receipt"):
        return True
    links = {x["source_url"] for x in packet["articles"]}
    return any(x.get("document") in links for x in row["origins"].values())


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
            and instant(origin["accepted_at"])
            <= instant(origin["available_at"])
            == instant(row["disclosed_at"])
            == instant(packet["received_at"])
            <= instant(at)
            and origin["disclosure_basis"] == "both_files_observed",
            "SEC_FILING_CLOCK",
        )
        check(row["quarter"] not in attached, "SEC_DOCUMENT_CONFLICT")
        attached[row["quarter"]] = (key, row, origin)
    if not attached:
        return None

    def bind(raw, expected):
        origin = latest["origins"][expected["source_ref"]]
        doc = documents[raw["source_ref"]]
        raw.update(
            financial_origin=expected["source_ref"],
            financial_clock=dict(
                accepted_at=origin["accepted_at"],
                published_at=doc["published_at"],
                original_at=doc["available_at"],
                received_at=latest["received_at"],
                basis_at=max(doc["available_at"], latest["received_at"], key=instant),
            ),
        )
        return raw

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
        bind(raw, expected)
    complete = len(attached) == len(latest["quarters"])
    if complete and not declared:
        job["quarters"] = [
            bind(
                dict(
                    row,
                    source_ref=attached[row["quarter"]][0],
                    disclosed_at=documents[attached[row["quarter"]][0]]["published_at"],
                ),
                row,
            )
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
        **{k: packet[k] for k in ("first_received_at", "replaced_version") if k in packet},
        **{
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
        },
    }


def _usage(book, at, companies, sheets):
    """Trace the selected profile and the separately frozen score to their delivered packets."""
    from .briefs import declared_at

    selected = {
        source: company
        for company in companies
        for source in (company.get("source_version"), company.get("score_source"))
        if source
    }
    if not selected:
        return
    deliveries = {
        row["packet"]: row
        for _, row, _ in book.rows("research_delivery", at)
        if row["kind"] == "company" and row["status"] == "delivered" and row["subject"] in selected
    }
    if not deliveries:
        return
    for _, packet, _ in book.rows("research_packet", at, descending=True):
        binding = packet.get("financials")
        if not binding or binding["id"] not in sheets:
            continue
        packet_id = ref(packet)
        delivered = deliveries.get(packet_id)
        if not delivered:
            continue
        decision = book.read("research_decision", packet_id)
        sheet = sheets[binding["id"]]
        job = packet["job"]
        source = delivered["subject"]
        company = selected[source]
        if not (
            decision
            and decision["decision"] == "approved"
            and decision["packet"] == packet_id
            and decision["receipt"] == delivered["receipt"]
            and packet["draft"] == delivered["draft"]
            and sheet["symbol"] == company.get("symbol") == job["symbol"]
            and job.get("financial_receipt") == sheet["id"]
            and job.get("financial_version") == binding["version"] == sheet["version"]
            and instant(sheet["received_at"])
            <= instant(packet["at"])
            <= instant(decision["reviewed_at"])
            <= instant(delivered["at"])
            <= instant(at)
            and source
            == ref(dict(job, by=packet["by"], available_at=delivered["at"], packet_ref=packet_id))
        ):
            continue
        origins = {x["quarter"]: x["source_ref"] for x in sheet["quarters"]}
        matched = [
            x
            for x in job["quarters"]
            if x.get("financial_origin") and x["financial_origin"] == origins.get(x["quarter"])
        ]
        if not matched:
            continue
        detail = company.get("detail") or {}
        current = source == company.get("source_version") and bool(detail.get("quarters"))
        scored = (
            source == company.get("score_source")
            and bool(company.get("score_version"))
            and (
                len(matched) == 4
                and all(
                    x.get(k) is not None
                    for x in matched
                    for k in ("revenue", "operating_income", "prior_revenue")
                )
                and (company.get("scores") or {}).get("rule40") is not None
            )
        )
        if current or scored:
            yield sheet["id"], dict(
                profile=current,
                scored=scored,
                company_version=source,
                score_version=company["score_version"] if scored else None,
                rule40_points=company["scores"]["rule40"] if scored else None,
                quarters=[q["quarter"] for q in matched],
                packet=packet_id,
                declared_at=declared_at(book, book.read("research_draft", packet["draft"])),
                packet_at=packet["at"],
                reviewed_at=decision["reviewed_at"],
                delivered_at=delivered["at"],
            )


def current(book, at, *, companies=()):
    sheets = {key: data for key, data, _ in book.rows("financial_review", at, descending=True)}
    if not sheets:
        return []
    latest = {}
    for key, data in sheets.items():
        latest.setdefault(data["symbol"], key)
    used = {}
    for key, binding in _usage(book, at, companies, sheets):
        used.setdefault(key, []).append(binding)
    return [
        dict(summary(sheets[key]), latest=key == latest[sheets[key]["symbol"]], usage=used.get(key, []))
        for key in dict.fromkeys([*latest.values(), *used])
    ]
