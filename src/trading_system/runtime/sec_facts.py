"""Offline Companyfacts + submissions projection. Nothing here approves an issuer or a score."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, localcontext
import json
import re

from ..core import ET, _unique, canonical, check, digest, instant
from .book import ticker

_FORMS = {"10-Q", "10-Q/A", "10-K", "10-K/A"}
_COLUMNS = ("accessionNumber", "reportDate", "filingDate", "acceptanceDateTime", "form")
_FOCUS = {"Q1": 1, "Q2": 2, "H1": 2, "Q3": 3, "M9": 3, "FY": 4, "Q4": 4}
_FLOW = {
    "revenue": (
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
    ),
    "operating_income": ("OperatingIncomeLoss",),
    "gross_profit": ("GrossProfit",),
    "cash_from_operations": ("NetCashProvidedByUsedInOperatingActivities",),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment",),
    "sbc": ("ShareBasedCompensation",),
}
_CASH = "CashAndCashEquivalentsAtCarryingValue"
_DEBT = ("DebtCurrent", "LongTermDebtNoncurrent")
_TAGS = (*[t for tags in _FLOW.values() for t in tags], _CASH, *_DEBT)
_DAY = timedelta(days=1)


def _json(raw):
    """Preserve decimal amounts before checking the downstream fixed-point limits."""
    check(type(raw) is bytes and raw, "SEC_BYTES")
    try:
        doc = json.loads(
            raw.decode("utf-8-sig"),
            object_pairs_hook=_unique,
            parse_float=Decimal,
            parse_constant=lambda _: check(False, "NONFINITE"),
        )
    except (ValueError, InvalidOperation, RecursionError) as exc:
        raise ValueError("SEC_JSON") from exc
    check(type(doc) is dict, "SEC_OBJECT")
    return doc


def _pin(value):
    return digest(canonical(value))


def _cik(value):
    check(
        type(value) in (str, int) and re.fullmatch(r"[0-9]{1,10}", str(value)) and int(value) > 0,
        "SEC_CIK",
    )
    return f"{int(value):010d}"


def _issuer(sub, facts, symbol):
    cik = _cik(sub.get("cik"))
    check(cik == _cik(facts.get("cik")), "SEC_CIK_MISMATCH")
    names = sub.get("tickers")
    check(
        type(names) is list
        and symbol.replace(".", "-") in {s.replace(".", "-") for s in names if type(s) is str},
        "SEC_SYMBOL_MISMATCH",
    )
    if "symbol" in facts:
        check(
            type(facts["symbol"]) is str
            and facts["symbol"].replace(".", "-") == symbol.replace(".", "-"),
            "SEC_SYMBOL_MISMATCH",
        )
    if sub.get("name") and facts.get("entityName"):
        # Different typography and disclosed legal renamings are not a second issuer.
        aliases = {"incorporated": "inc", "corporation": "corp", "limited": "ltd", "company": "co"}

        def company_name(name):
            check(type(name) is str and name.strip(), "SEC_ENTITY_NAME")
            words = re.findall(r"[^\W_]+", name.casefold())
            return "".join(aliases.get(w, w) for w in words)

        known = {company_name(sub["name"])}
        for previous in sub.get("formerNames") or []:
            if type(previous) is dict and previous.get("name"):
                known.add(company_name(previous["name"]))
        check(company_name(facts["entityName"]) in known, "SEC_NAME_MISMATCH")
    return cik


def _date(s):
    check(type(s) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", s), "SEC_DATE")
    return date.fromisoformat(s)


def _amount(value):
    check(type(value) in (int, Decimal), "SEC_NUMBER")
    number = Decimal(value)
    check(
        number.is_finite() and number.adjusted() < 18 and number.as_tuple().exponent >= -12,
        "SEC_SCALE",
    )
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    check(re.fullmatch(r"-?[0-9]{1,18}(?:\.[0-9]{1,12})?", text), "SEC_SCALE")
    return text if number else "0"


def _filings(sub, seen, cik, gaps):
    filings = sub.get("filings")
    check(type(filings) is dict and type(filings.get("recent")) is dict, "SEC_FILINGS")
    recent = filings["recent"]
    check(all(type(recent.get(k)) is list for k in _COLUMNS), "SEC_COLUMNS")
    n = len(recent["accessionNumber"])
    docs = recent.get("primaryDocument", [None] * n)
    check(
        type(docs) is list and len(docs) == n and all(len(recent[k]) == n for k in _COLUMNS),
        "SEC_COLUMN_LENGTH",
    )
    by_id = {}
    for i in range(n):
        acc, report, filed, accepted, form = (recent[k][i] for k in _COLUMNS)
        if type(form) is not str or form not in _FORMS:
            continue
        check(type(acc) is str and re.fullmatch(r"[0-9]{10}-[0-9]{2}-[0-9]{6}", acc), "SEC_ACCESSION")
        try:
            when = instant(accepted)
            end, filing_day = _date(report), _date(filed)
            check(end <= when.astimezone(ET).date() <= filing_day, "SEC_PERIOD_CLOCK")
        except (TypeError, ValueError):
            gaps.add("INVALID_FILING_CLOCK")
            continue
        if when > seen or filing_day > seen.astimezone(ET).date():
            gaps.add("FILING_NOT_VISIBLE")
            continue
        document = docs[i]
        url = None
        if (
            type(document) is str
            and re.fullmatch(r"[A-Za-z0-9._-]+", document)
            and document not in (".", "..")
        ):
            url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{document}"
        meta = dict(
            accession=acc,
            report_date=report,
            filed=filed,
            accepted_at=accepted,
            form=form,
            amended=form.endswith("/A"),
            document=url,
        )
        check(by_id.setdefault(acc, meta) == meta, "SEC_ACCESSION_CONFLICT")
    return by_id


def _facts(doc, filings, cik, gaps):
    root = doc.get("facts")
    check(type(root) is dict, "SEC_FACTS")
    gaap = root.get("us-gaap", {})
    check(type(gaap) is dict, "SEC_TAXONOMY")
    if not gaap:
        gaps.add("NO_US_GAAP")
    rows, focuses = defaultdict(list), defaultdict(set)
    for tag in _TAGS:
        if tag not in gaap:
            continue
        concept = gaap[tag]
        check(type(concept) is dict and type(concept.get("units")) is dict, "SEC_UNITS")
        for unit, items in concept["units"].items():
            check(type(items) is list, "SEC_FACT_LIST")
            for raw in items:
                check(type(raw) is dict, "SEC_FACT")
                if "cik" in raw:
                    check(_cik(raw["cik"]) == cik, "SEC_CIK_MISMATCH")
                acc = raw.get("accn")
                if type(acc) is not str:
                    gaps.add("INVALID_ACCESSION")
                    continue
                meta = filings.get(acc)
                if not meta:
                    if type(raw.get("form")) is str and raw.get("form") in _FORMS:
                        gaps.add("ACCESSION_NOT_VISIBLE")
                    continue
                if raw.get("form") != meta["form"] or raw.get("filed") != meta["filed"]:
                    gaps.add("FACT_FILING_MISMATCH")
                    continue
                if unit != "USD":
                    gaps.add("NON_USD_EXCLUDED")
                    continue
                try:
                    end = _date(raw["end"])
                    start = _date(raw["start"]) if "start" in raw else None
                    check(
                        end <= _date(meta["report_date"]) and (not start or start <= end),
                        "SEC_PERIOD",
                    )
                    fy, fp = raw["fy"], raw["fp"]
                    check(
                        type(fy) is int
                        and abs(fy - _date(meta["report_date"]).year) <= 1
                        and fp in _FOCUS
                        and (_FOCUS[fp] == 4) == meta["form"].startswith("10-K"),
                        "SEC_FOCUS",
                    )
                    check(bool(start) == (tag not in (_CASH, *_DEBT)), "SEC_DURATION")
                    value = _amount(raw["val"])
                except (ValueError, TypeError, KeyError, InvalidOperation):
                    gaps.add("INVALID_FACT")
                    continue
                q = _FOCUS[fp]
                if raw["end"] == meta["report_date"]:
                    focuses[acc].add((fy, q))
                rows[acc].append(
                    dict(
                        accession=acc,
                        tag=tag,
                        taxonomy="us-gaap",
                        unit=unit,
                        fy=fy,
                        fp=fp,
                        start=raw.get("start"),
                        end=raw["end"],
                        value=value,
                        filed=meta["filed"],
                        form=meta["form"],
                        accepted_at=meta["accepted_at"],
                    )
                )
    return rows, focuses


def _code(index):
    year, quarter = divmod(index, 4)
    return f"{year:04d}Q{quarter + 1}"


def _periods(filings, rows, focuses, gaps):
    """One visible revision per report end. Never patch a new filing with older fields."""
    groups, periods, conflicts = defaultdict(list), {}, set()
    for meta in filings.values():
        groups[meta["report_date"]].append(meta)
    last_report = max(groups, default=None)
    for end, versions in sorted(groups.items()):
        versions.sort(key=lambda f: (instant(f["accepted_at"]), f["accession"]))
        current = versions[-1]
        accession = current["accession"]
        focus = set().union(*(focuses[v["accession"]] for v in versions))
        if len(focus) != 1:
            if focus or end == last_report:
                gaps.add("FISCAL_FOCUS_CONFLICT" if focus else "LATEST_PERIOD_UNRESOLVED")
            continue
        fy, q = focus.pop()
        index = 4 * fy + q - 1
        if index in periods:
            conflicts.add(index)
            continue
        if len(versions) > 1 and (
            not current["amended"]
            or instant(versions[-2]["accepted_at"]) == instant(current["accepted_at"])
        ):
            gaps.add(f"{_code(index)}.AMBIGUOUS_REVISION")
            data = []
        elif not focuses[accession]:
            gaps.add(f"{_code(index)}.NO_CURRENT_FACTS")
            data = []
        else:
            data = [row for row in rows[accession] if (row["fy"], _FOCUS[row["fp"]]) == (fy, q)]
        periods[index] = dict(
            index=index,
            end=end,
            quarter=_code(index),
            q=q,
            filing=current,
            revisions=versions,
            rows=data,
        )
    for index in conflicts:
        periods.pop(index)
        gaps.add(f"{_code(index)}.DUPLICATE_PERIOD")
    return periods


def _span(row, quarters=1):
    duration = (_date(row["end"]) - _date(row["start"])).days + 1
    return abs(duration - 91 * quarters) <= 14


def _adjacent(left, right):
    return 77 <= (_date(right) - _date(left)).days <= 105


def _one(rows):
    distinct = {_pin(r): r for r in rows}
    check(len(distinct) <= 1, "AMBIGUOUS_FACT")
    return next(iter(distinct.values()), None)


def _calculation(method, positive, negative=()):
    with localcontext() as ctx:
        ctx.prec = 48
        amount = sum(Decimal(r["value"]) for r in positive) - sum(Decimal(r["value"]) for r in negative)
        parts = [dict(r, sign=sign) for sign, rows in ((1, positive), (-1, negative)) for r in rows]
        return dict(value=_amount(amount), method=method, unit="USD", components=parts)


def _deduct(rows, current, q, previous):
    """Only subtract an exact prefix presented in the same filing, not another vintage."""
    prefix = _one(
        r
        for r in rows
        if r["start"] == current["start"]
        and r["end"] < current["end"]
        and _span(r, q - 1)
        and _adjacent(r["end"], current["end"])
        and (not previous or r["end"] == previous)
    )
    if prefix:
        return _calculation("annual_less_ytd" if q == 4 else "ytd_less_ytd", [current], [prefix])
    # A filing may instead present each preceding three-month component separately.
    start, pieces = current["start"], []
    for _ in range(q - 1):
        piece = _one(r for r in rows if r["start"] == start and r["end"] < current["end"] and _span(r))
        if not piece:
            return None
        pieces.append(piece)
        start = (_date(piece["end"]) + _DAY).isoformat()
    if (not previous or pieces[-1]["end"] == previous) and _adjacent(pieces[-1]["end"], current["end"]):
        return _calculation("total_less_quarters", [current], pieces)
    return None


def _flow(period, tag, previous=None, *, end=None):
    rows = [r for r in period["rows"] if r["tag"] == tag]
    target = end or period["end"]
    at_end = [r for r in rows if r["end"] == target]
    direct = _one(
        r for r in at_end if _span(r) and (not previous or _date(r["start"]) == _date(previous) + _DAY)
    )
    derived = None
    q = period["q"]
    if q > 1:
        total = _one(r for r in at_end if _span(r, q))
        if total:
            derived = _deduct(rows, total, q, previous)
    if direct:
        check(not derived or direct["value"] == derived["value"], "CONFLICTING_METHODS")
        return _calculation("direct_quarter", [direct])
    return derived


def _prior_revenue(period, periods, tag):
    """Comparative rows belong to their actual dates, never to the filing's fy/fp label."""
    index = period["index"] - 4
    prior, previous = periods.get(index), periods.get(index - 1)
    direct_end = prior["end"] if prior else None
    earlier = previous["end"] if previous else None
    ends = {
        r["end"]
        for r in period["rows"]
        if r["tag"] == tag and 350 <= (_date(period["end"]) - _date(r["end"])).days <= 378
    }
    check(len(ends) <= 1 and (not ends or not prior or direct_end in ends), "COMPARISON_DATE")
    if ends:
        item = _flow(period, tag, earlier, end=next(iter(ends)))
        check(item, "UNVERIFIED_COMPARISON_PERIOD")
        return dict(item, comparison="same_filing")
    if prior:
        check(350 <= (_date(period["end"]) - _date(direct_end)).days <= 378, "COMPARISON_DATE")
        check(
            instant(prior["filing"]["accepted_at"]) <= instant(period["filing"]["accepted_at"]),
            "LATER_COMPARISON_VERSION",
        )
        item = _flow(prior, tag, earlier)
        if item:
            return dict(item, comparison="prior_filing")
    return None


def _balance(period, tags):
    pieces = []
    for tag in tags:
        row = _one(r for r in period["rows"] if r["tag"] == tag and r["end"] == period["end"])
        if not row:
            return None
        pieces.append(row)
    return _calculation("instant" if len(tags) == 1 else "current_and_noncurrent", pieces)


def _quarter(period, periods, packet, gaps):
    filing, fiscal = period["filing"], period["quarter"]
    previous = periods.get(period["index"] - 1)
    prior_end = previous["end"] if previous else None
    fields, missing = {}, {}

    def take(key, get):
        try:
            result = get()
            if not result:
                missing[key] = "NO_VERIFIED_QUARTER"
            elif key == "capex" and Decimal(result["value"]) < 0:
                missing[key] = "NEGATIVE_CAPEX"
            else:
                fields[key] = result
        except ValueError as exc:
            missing[key] = str(exc)

    def first(tags):
        eligible = []
        for tag in tags:
            result = _flow(period, tag, prior_end)
            if result:
                eligible.append(result)
        check(len({item["value"] for item in eligible}) <= 1, "CONFLICTING_TAGS")
        return eligible[0] if eligible else None

    for key, tags in _FLOW.items():
        take(key, lambda: first(tags))
    take("cash", lambda: _balance(period, (_CASH,)))
    take("debt", lambda: _balance(period, _DEBT))
    if "revenue" in fields:
        tag = fields["revenue"]["components"][0]["tag"]
        take("prior_revenue", lambda: _prior_revenue(period, periods, tag))
    else:
        missing["prior_revenue"] = "NO_CURRENT_REVENUE"
    for key, reason in missing.items():
        gaps.add(f"{fiscal}.{key}.{reason}")
    pending_tags = {t for key in missing for t in _FLOW.get(key, ())}
    if "debt" in missing:
        pending_tags.update(_DEBT)
    if "cash" in missing:
        pending_tags.add(_CASH)
    if "prior_revenue" in missing:
        pending_tags.update(_FLOW["revenue"])
    unresolved = [r for r in period["rows"] if r["tag"] in pending_tags]
    origin = dict(
        **filing,
        symbol=packet["symbol"],
        cik=packet["cik"],
        quarter=fiscal,
        period_end=period["end"],
        available_at=packet["received_at"],
        disclosure_basis="both_files_observed",
        submissions_sha256=packet["submissions_sha256"],
        facts_sha256=packet["facts_sha256"],
        revisions=period["revisions"],
        fields=fields,
        missing=missing,
        unresolved=sorted(unresolved, key=_pin),
        review_required=True,
    )
    source_ref = _pin(origin)
    packet["origins"][source_ref] = origin
    values = {key: item["value"] for key, item in fields.items()}
    values.update(dict.fromkeys(missing))
    growth = None
    if values["prior_revenue"] is not None and Decimal(values["prior_revenue"]) > 0:
        growth = float(100 * (Decimal(values["revenue"]) / Decimal(values["prior_revenue"]) - 1))
    return dict(
        quarter=fiscal,
        unit="USD",
        basis="quarter",
        period_end=period["end"],
        disclosed_at=packet["received_at"],
        source_ref=source_ref,
        growth_pct=growth,
        **values,
    )


def _latest(periods, gaps):
    """Keep only a contiguous suffix, without compressing absent fiscal quarters."""
    result = []
    if periods:
        stop = max(periods)
        for index in range(stop, stop - 4, -1):
            item = periods.get(index)
            if not item or (result and not _adjacent(item["end"], result[-1]["end"])):
                gaps.add(f"{_code(index)}.NONCONTIGUOUS_FISCAL")
                break
            result.append(item)
    if len(result) < 4:
        gaps.add("FEWER_THAN_FOUR_QUARTERS")
    return list(reversed(result))


def project(submissions: bytes, facts: bytes, *, symbol, received_at, as_of):
    """Build a pending local research packet from two already acquired immutable snapshots.

    `received_at` is the later local receipt, never the historical report date. No HTTP,
    persistence, default approval or research publication occurs in this function.
    """
    seen, cutoff = instant(received_at), instant(as_of)
    packet = dict(
        symbol=ticker(symbol),
        cik=None,
        received_at=received_at,
        as_of=as_of,
        submissions_sha256=None,
        facts_sha256=None,
        quarters=[],
        origins={},
        gaps=[],
        status="not_received",
        production=False,
        orders=False,
        review_required=True,
    )
    if seen > cutoff:
        packet["gaps"] = ["SNAPSHOT_NOT_RECEIVED"]
        return dict(packet, version=_pin(packet))
    sub, doc = _json(submissions), _json(facts)
    cik = _issuer(sub, doc, symbol)
    packet.update(cik=cik, submissions_sha256=digest(submissions), facts_sha256=digest(facts))
    gaps = set()
    filings = _filings(sub, seen, cik, gaps)
    rows, focuses = _facts(doc, filings, cik, gaps)
    periods = _periods(filings, rows, focuses, gaps)
    for period in _latest(periods, gaps):
        packet["quarters"].append(_quarter(period, periods, packet, gaps))
    if not packet["quarters"]:
        gaps.add("NO_SUPPORTED_QUARTERS")
    packet["status"] = "pending_review" if packet["quarters"] else "no_quarters"
    packet["gaps"] = sorted(gaps)
    return dict(packet, version=_pin(packet))
