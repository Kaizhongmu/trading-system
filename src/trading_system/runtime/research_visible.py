"""Read-only local projections. They never add records to an analysis or a journal."""
from __future__ import annotations

from copy import deepcopy
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
import os
from pathlib import Path
import re
from threading import RLock

from ..core import ET, check, decode, instant
from ..desk_inputs import inside
from ..shadow_exchange import private_dir, private_read
from .book import WEIGHTS
from .research_companies import reweight, fiscal_rates, multiple_bases
from .research_evidence import ERRORS
from .research_sources import candidate_records

_CACHE = {}
_LOCK = RLock()
_FAIL = ERRORS + (OSError, ImportError, RecursionError)


def _identity(path):
    st = path.lstat()
    return (
        st.st_dev,
        st.st_ino,
        st.st_ctime_ns,
        st.st_mtime_ns,
        st.st_size,
        st.st_mode,
        st.st_uid,
        st.st_nlink,
    )


def _display(root, name, read):
    """Keep at most one verified *display projection* per panel.

    Polling must not repeatedly open the same private ledgers. Check the files
    and their containing directories before reuse, including identity, ctime,
    permissions and link counts. Never cache source bytes or a caller's object.
    Time, selection and weighting are applied after lookup, not cached.
    """
    root = private_dir(Path(os.path.abspath(root)))
    with _LOCK:
        if name in _CACHE:
            prior, files, value = _CACHE.pop(name)
            if prior == root and all(_identity(p) == state for p, state in files.items()):
                _CACHE[name] = prior, files, value
                return deepcopy(value)
        files = {}

        def watch(path):
            for p in (path.parent, path):
                if p not in files:
                    files[p] = _identity(p)
            return path

        value = read(root, watch)
        check(all(_identity(p) == state for p, state in files.items()), "DISPLAY_CHANGED")
        if value and value.get("companies") != []:
            _CACHE[name] = root, files, deepcopy(value)
        return value


def _citations(line, available):
    """Expand inline references using this company's own source identifiers."""
    refs = []
    for block in re.findall(r"\[([^\]]+)\]", line):
        for part in re.split(r"[,、，]", block):
            part = part.strip()
            if part in available:
                refs.append(part)
                continue
            span = re.fullmatch(r"([a-zA-Z]+)(\d+)\s*[-–—]\s*\1(\d+)", part)
            check(span, "CITATION_FORMAT")
            prefix, a, b = span.groups()
            lo, hi = int(a), int(b)
            check(0 <= hi - lo < len(available), "CITATION_RANGE")
            refs.extend(prefix + str(i) for i in range(lo, hi + 1))
    check(refs and set(refs) <= available.keys(), "CITATION_MISSING")
    return list(dict.fromkeys(refs))


def _amounts(basis, company):
    """Expose only the reviewed amounts used by T01. No implied quarterly split of prior totals."""
    source = basis["companies"][company["symbol"]]
    keys = ("revenue", "operating_income", "prior_revenue")
    prior = source["prior_revenue"]
    per_quarter = len(prior) == 4

    def row(revenue, income, previous):
        growth, margin = fiscal_rates(
            Fraction(revenue), Fraction(income), Fraction(previous) if previous is not None else None
        )
        return dict(
            revenue=revenue,
            operating_income=income,
            prior_revenue=previous,
            growth_pct=float(growth) if growth is not None else None,
            operating_margin_pct=float(margin) if margin is not None else None,
        )

    # score_rows checked type, scale, four consecutive periods and a positive total for both windows.
    with localcontext() as ctx:
        ctx.prec = 40
        totals = [format(sum(map(Decimal, source[key])), "f") for key in keys]
    growth, margin = fiscal_rates(*map(Fraction, totals))
    check(float(growth + margin) == company["detail"]["rule40_pct"], "TRIAL_RATES")
    return dict(
        periods=[
            dict(
                quarter=q,
                **row(
                    source["revenue"][n], source["operating_income"][n], prior[n] if per_quarter else None
                ),
            )
            for n, q in enumerate(basis["quarters"])
        ],
        total=row(*totals),
        prior_detail="quarters" if per_quarter else "total_only",
    )


def comparisons(companies, *, trial=False):
    """Describe peers from one dated snapshot without touching frozen scores.

    Older trial records only have quarter labels. Current filings must also
    match each period end. A multiple requires an explicit observation date
    and a matching stated methodology. Each peer gets one vote per metric.
    """
    from collections import defaultdict
    from statistics import median

    values = defaultdict(lambda: defaultdict(dict))

    def record(metric, period, basis, value, refs):
        if value is None:
            return
        key = (row["category"], metric, period, basis)
        by_value = values[key][row["symbol"]]
        by_value.setdefault(value, set()).update(refs)

    for row in companies:
        # Older previews may carry only the selected symbol. Until a company
        # record arrives it cannot participate in comparisons.
        if (
            not row.get("symbol")
            or row.get("start") is not False
            or row.get("status") != ("preview" if trial else "active")
            or not row.get("category")
            or not row.get("detail")
        ):
            continue
        detail = row["detail"]
        if trial:
            t = detail["rule40_inputs"]
            record("rule40", tuple(t["quarters"]), t["unit"], detail["rule40_pct"], t["source_ids"])
            continue
        quarters = detail.get("quarters", [])
        if len(quarters) == 4 and all(
            q.get("quarter") and q.get("period_end") and q.get("source_ref") and q.get("unit")
            for q in quarters
        ):
            periods = tuple(x["quarter"] + " · " + x["period_end"] for x in quarters)
            record(
                "rule40",
                periods,
                quarters[-1]["unit"],
                (detail.get("financials") or {}).get("rule40"),
                [x["source_ref"] for x in quarters],
            )
        for item in detail.get("claims", {}).get("valuation", []):
            for key, basis in multiple_bases(item).items():
                record(key, item["as_of"], basis, item.get(key), [item["source_ref"]])

    results = defaultdict(list)
    for (_, metric, period, basis), group in sorted(values.items()):
        eligible = {}
        for symbol, observations in sorted(group.items()):
            if len(observations) == 1:
                ((value, refs),) = observations.items()
                if metric == "rule40" or value > 0:
                    eligible[symbol] = dict(symbol=symbol, value=value, sources=sorted(refs))
        for symbol, item in eligible.items():
            peers = [p for s, p in eligible.items() if s != symbol]
            if not peers:
                continue
            x = item["value"]
            sample = [p["value"] for p in peers]
            mid = median(sample)
            results[symbol].append(
                dict(
                    metric=metric,
                    period=list(period) if metric == "rule40" else period,
                    basis=basis,
                    value=x,
                    sources=item["sources"],
                    median=mid,
                    difference=x - mid,
                    below=sum(v < x for v in sample),
                    equal=sum(v == x for v in sample),
                    above=sum(v > x for v in sample),
                    peers=peers,
                )
            )
    return dict(results)


def _trial(folder, watch, stamp):
    # The existing adapter verifies the approved pair of originals per
    # issuer, their ledgers and the full desktop packet, then recalculates T01.
    basis = decode(private_read(watch(folder / "评分依据-v2.json")))
    index = decode(private_read(watch(folder / "本机试阅-证据核对-v1.json"), basis["index_sha256"]))
    watch(folder / "预检" / "review.json")
    originals = watch(folder / "首批候选")
    for name, _, _ in index["approved"]:
        card = inside(originals, name)
        check(len(card.relative_to(originals).parts) == 2 and card.suffix == ".json", "TRIAL_LOCATION")
        watch(card)
        watch(card.with_suffix(".skill1.jsonl"))
    trial = candidate_records(folder, at=stamp)
    if not trial["companies"]:
        return trial
    check(trial["version"] == basis["checksum"], "TRIAL_VERSION")
    for row in trial["companies"]:
        info = row["detail"]
        sources = {r["id"]: r for r in info["sources"]}

        def bind(line):
            ids = _citations(line, sources)
            return dict(
                source_ids=ids, checked_at=max((sources[k]["checked_at"] for k in ids), key=instant)
            )

        info["score_evidence"] = {k: bind(line) for k, line in row["reasons"].items()}
        info["claim_refs"] = {
            block: [dict(number=i, **bind(line)) for i, line in enumerate(info[block], 1)]
            for block in ("facts", "management", "assessment", "watch", "risks")
        }
        info["rule40_inputs"] = dict(
            quarters=basis["quarters"],
            unit=basis["unit"],
            source_ids=info["score_evidence"]["rule40"]["source_ids"],
            formula="四季营收同比增速 + 同期营业利润率",
            **_amounts(basis, row),
        )
        info.update(
            available_at=trial["as_of"],
            valid_until=trial["valid_until"],
            observation_at=row["as_of"],
            publication_verified=False,
        )
    return trial


def preview(root, *, at, weights=None):
    """Local, unexpired versions only. A zero-weight gap never grants rank."""
    empty = dict(at=at, companies=[], preview_only=True, precision_eligible=False)
    try:
        now = instant(at)
        trial = _display(root, "trial", lambda p, w: _trial(p, w, at))
        if not trial["companies"]:
            return trial
        if not instant(trial["as_of"]) <= now < instant(trial["valid_until"]):
            return dict(empty, gaps=["CANDIDATE_EXPIRED_OR_FUTURE"])
        rows = reweight(trial["companies"], WEIGHTS if weights is None else weights)
        check(all(r["rank"] is r["total"] is None for r in rows), "PREVIEW_ONLY")
        return dict(trial, at=at, companies=rows, comparisons=comparisons(rows, trial=True))
    except _FAIL:
        return dict(empty, gaps=["CANDIDATE_OR_EVIDENCE_INVALID"])


def history(root, *, at, symbol=None, day=None):
    """Show original dated scope only. Never supply this to a model or replay."""
    from .research_visible_archive import archive, original_updates

    end = instant(at)
    today = end.astimezone(ET).date().isoformat()
    day = today if day is None else day
    check(date.fromisoformat(day).isoformat() == day and day <= today, "DAY")
    result = dict(
        at=at,
        day=day,
        symbol=symbol,
        directions=[],
        items=[],
        changes=[],
        gaps=[],
        archive_only=True,
        usable=False,
        approved_for_prediction=False,
    )
    try:
        past = _display(root, "archive", lambda p, w: archive(p, w, end))
        check(past and instant(past["verified_at"]) <= end, "ARCHIVE_NOT_VERIFIED_AT_QUERY")
        result["verified_at"] = past["verified_at"]
        for group in ("items", "directions"):
            for row in past[group]:
                if _day(row["first_knowable_at"]) > day:
                    continue
                if row.get("selected_at") and _day(row["selection_available_at"]) > day:
                    row.update(
                        selected=False, selected_at=None, selection_available_at=None, selection_ref=None
                    )
                result[group].append(row)
        result["gaps"].extend(past["gaps"])
    except _FAIL as exc:
        result["gaps"].append(
            "ARCHIVE_NOT_VERIFIED_AT_QUERY"
            if str(exc) == "ARCHIVE_NOT_VERIFIED_AT_QUERY"
            else "HISTORY_ORIGINAL_UNVERIFIED"
        )
    if symbol:
        trial = preview(root, at=at)
        for c in trial["companies"]:
            if c["symbol"] == symbol and _day(trial["as_of"]) == day:
                result["changes"].append(
                    dict(
                        symbol=symbol,
                        category=c["category"],
                        kind="company_preview",
                        available_at=trial["as_of"],
                        valid_until=trial["valid_until"],
                        observation_at=c["as_of"],
                        version=trial["version"],
                        facts=c["detail"]["facts"],
                        management=c["detail"]["management"],
                        sources=c["detail"]["sources"],
                        preview_only=True,
                        usable=False,
                    )
                )
        if result["changes"]:
            result["valid_until"] = trial["valid_until"]
            try:
                packet = _display(root, "delivery", lambda p, w: original_updates(p, w, end))
                if packet and instant(packet["sealed_at"]) <= end < instant(packet["valid_until"]):
                    check(
                        packet["version"] == trial["version"]
                        and packet["valid_until"] == trial["valid_until"],
                        "TRIAL_BINDING",
                    )
                    result["changes"].extend(
                        dict(row, release_ref=packet["release_ref"], sealed_at=packet["sealed_at"])
                        for row in packet["rows"]
                        if row["symbol"] == symbol and _day(row["available_at"]) == day
                    )
            except _FAIL:
                result["gaps"].append("OLD_OBSERVATION_UNVERIFIED")
    return result


def _day(stamp):
    return instant(stamp).astimezone(ET).date().isoformat()


def daily(research, *, symbol):
    """Resolve Agent 3 references in its own window, preserving pending status."""
    q = research.get("quality") or {}
    at, start = research.get("at"), q.get("session_start")
    out = dict(
        start=start,
        at=at,
        symbol=symbol,
        items=[],
        pending=[],
        late=[],
        events=[],
        observations=[],
        inferences=[],
        gaps=[],
        version=research.get("version"),
    )
    try:
        if not at or not start:
            return dict(out, gaps=["RESEARCH_NOT_AVAILABLE"])
        begin, end = instant(start), instant(at)
        check(begin <= end == instant(q["session_end"]), "DAILY_CLOCK")
        (obs,) = (row for row in research["observations"] if row["symbol"] == symbol)
        refs = set(obs["article_refs"])
        check(len(refs) == len(obs["article_refs"]), "DAILY_REFERENCE_DUPLICATE")
        seen, versions = set(), set()
        for r in research["news"]:
            if symbol not in r["symbols"]:
                continue
            observed, arrived = instant(r["observed_at"]), instant(r["transport_at"])
            in_window = begin <= observed
            check(
                r["ref"] not in versions
                and r["in_window"] is in_window
                and (r["ref"] in refs) == in_window
                and not r.get("archive_only")
                and observed <= arrived <= end,
                "DAILY_SOURCE",
            )
            versions.add(r["ref"])
            if in_window:
                seen.add(r["ref"])
            if not r["latest"]:
                continue
            item = {
                k: r.get(k)
                for k in (
                    "ref",
                    "channel",
                    "publisher",
                    "title",
                    "article_id",
                    "revision",
                    "observed_at",
                    "registered_at",
                    "transport_at",
                    "published_at",
                    "first_knowable_at",
                    "available_at",
                    "reference",
                    "coverage",
                    "evidence_level",
                    "status",
                )
            }
            if r.get("updated_at") and (r.get("published_at") or r["usable"] is True):
                check(instant(r["published_at"]) <= instant(r["updated_at"]) <= observed, "DAILY_REVIEW")
                item["updated_at"] = r["updated_at"]
            if r["usable"] is True:
                check(
                    r["status"] == "reviewed"
                    and r["evidence_level"] == "body"
                    and r["coverage"] == "complete"
                    and instant(r["published_at"])
                    <= instant(r["first_seen_at"])
                    <= instant(r["body_seen_at"])
                    == observed
                    <= instant(r["first_knowable_at"])
                    <= instant(r["registered_at"])
                    <= arrived
                    <= instant(r["available_at"])
                    <= end,
                    "DAILY_REVIEW",
                )
                item.update(facts=r["facts"], attributed_opinions=r["attributed_opinions"])
            if not in_window:
                if arrived >= begin or r["usable"] is True and instant(r["available_at"]) >= begin:
                    out["late"].append(item)
            elif r["usable"] is True:
                out["items"].append(item)
            else:
                out["pending"].append(item)
        check(refs == seen, "DAILY_LINK")
        for e in research["event_delta"]:
            if symbol in e["symbols"]:
                check(instant(e["available_at"]) <= end, "DAILY_EVENT")
                out["events"].append(
                    {
                        k: e.get(k)
                        for k in (
                            "event_id",
                            "version",
                            "revision",
                            "type",
                            "available_at",
                            "article_refs",
                            "first_day",
                            "exclusions",
                            "review_reasons",
                        )
                    }
                )
        for row in obs["days"]:
            check(
                row["day"] <= _day(at)
                and all(instant(row[k]) <= end for k in ("available_at", "post_at") if row.get(k)),
                "DAILY_BAR",
            )
        check(all(instant(row["available_at"]) <= end for row in obs["inferences"]), "DAILY_INFERENCE")
        out.update(observations=obs["days"], inferences=obs["inferences"], gaps=obs["gaps"])
        return deepcopy(out)
    except ERRORS:
        return dict(
            out,
            items=[],
            pending=[],
            late=[],
            events=[],
            observations=[],
            inferences=[],
            gaps=["DAILY_EVIDENCE_GAP"],
        )


def event_coverage(research, work):
    """Bound the absence claim to the selected symbol, reviewed window and visible queue."""
    from ..news_routes import APPLE, WEB

    try:
        symbol, at = research["symbol"], research["at"]
        ledger, daily, quality = research["event_status"], research["daily_news"], research["quality"]
        check(
            ledger["version"] == research["version"] == daily["version"]
            and daily["symbol"] == symbol
            and quality["session_end"] == at == ledger["at"] == daily["at"]
            and quality["session_start"] == daily["start"]
            and instant(daily["start"]) <= instant(at)
            and not ledger.get("gap")
            and not {"DAILY_EVIDENCE_GAP", "RESEARCH_NOT_AVAILABLE"}.intersection(daily["gaps"]),
            "EVENT_COVERAGE",
        )
        gaps = []
        linked = {item["channel"] for item in daily["items"]}
        for channel in (APPLE, WEB):
            route = quality["routes"][channel]
            if route["without_body"] or not route["bodies"]:
                gaps.append(dict(channel=channel, stage="source", missing=len(route["without_body"])))
            elif route["usable"] < route["bodies"]:
                gaps.append(dict(channel=channel, stage="review"))
            elif channel not in linked:
                # Full route counts can consist entirely of other companies.
                gaps.append(dict(channel=channel, stage="symbol"))
            if route["failures"]:
                gaps.append(dict(channel=channel, stage="failure"))
        active = [e for e in ledger["rows"] if symbol in e["symbols"]]
        if active:
            state = "recorded"
        elif gaps or not daily["items"]:
            state = "uncovered"
        elif work or daily["pending"] or daily["late"] or quality["errors"]:
            state = "unresolved"
        else:
            state = "no_known"
        return dict(
            state=state,
            symbol=symbol,
            version=research["version"],
            routes=gaps,
            reviewed=len(daily["items"]),
            events=len(active),
            work=work,
        )
    except ERRORS:
        return None


def event_status(research, card=None):
    """Current assessment per event at the research cutoff. Never infer use from past admission."""
    from .research_evidence import ref
    from ..events import direction_group

    if "event_ledger" not in research:
        return None
    try:
        at = instant(research["at"])
        accepted = {(e["event_id"], e["version"]): e for e in research["events"]}
        changed = {(e["event_id"], e["version"]) for e in research["event_delta"]}
        loaded = bool(
            card
            and card.get("research_version") == research["version"]
            and card.get("symbol") == research["symbol"]
            and card.get("target") == research["target"]
            and card.get("version") == ref({k: v for k, v in card.items() if k != "version"})
        )
        impacts = {(x["event_id"], x["version"]): x for x in card["events"]["impacts"]} if loaded else {}
        ready = research["review"].get("allow_prior") is True
        current = []
        for row in research["event_ledger"]:
            key = (row["event_id"], row["version"])
            original = {k: v for k, v in row.items() if k not in ("admitted", "exclusions")}
            check(
                instant(row["available_at"]) <= at
                and instant(row["first_known_at"]) <= at
                and row["version"] == ref({k: v for k, v in original.items() if k != "version"}),
                "EVENT_VERSION",
            )
            status = "withheld"
            entry = accepted.get(key)
            reasons = list(row["exclusions"])
            if entry is not None:
                check(
                    original == entry
                    and not reasons
                    and row.get("admitted") is True
                    and not row.get("review_reasons")
                    and not row.get("is_backfill"),
                    "EVENT_LINK",
                )
                status = "eligible" if ready else "review_blocked"
            else:
                check(bool(reasons), "EVENT_EXCLUSION")
            receipt = None
            if status == "eligible" and loaded and card["symbol"] in row["symbols"]:
                pin = ref(entry)
                effect = impacts.get((row["event_id"], pin))
                receipt = dict(
                    day=card["target"],
                    card=card["version"],
                    input=pin,
                    effect=deepcopy(effect),
                    direction_group=direction_group(entry["direction"]),
                )
            current.append(
                dict(
                    **{
                        k: row[k]
                        for k in (
                            "event_id",
                            "version",
                            "revision",
                            "type",
                            "symbols",
                            "first_day",
                            "first_published_at",
                            "first_known_at",
                            "available_at",
                            "relation",
                            "reason",
                            "article_refs",
                            "direction",
                            "intensity",
                            "direction_spread",
                            "intensity_spread",
                            "source_tier",
                            "surprise",
                        )
                    },
                    changed=key in changed,
                    **({"disclosure": row["disclosure"]} if "disclosure" in row else {}),
                    reprints=[
                        dict(
                            available_at=duplicate["available_at"],
                            article_refs=list(duplicate["article_refs"]),
                            source_tier=duplicate["source_tier"],
                            conflict=duplicate["conflict"],
                            **(
                                {"resolved_at": duplicate["resolved_at"]}
                                if duplicate.get("resolved_at")
                                and instant(duplicate["resolved_at"]) <= at
                                else {}
                            ),
                        )
                        for duplicate in research.get("event_reprints", {}).get(row["event_id"], ())
                        if instant(duplicate["available_at"]) <= at
                    ],
                    status=status,
                    exclusions=reasons,
                    receipt=receipt,
                )
            )
        check(
            len(accepted) == len(research["events"]) == sum(x["status"] != "withheld" for x in current)
            and len({r["event_id"] for r in current}) == len(current),
            "EVENT_COUNT",
        )
        return dict(
            at=research["at"],
            version=research["version"],
            rows=sorted(
                current,
                key=lambda x: (
                    not x["changed"],
                    research["symbol"] not in x["symbols"],
                    -instant(x["available_at"]).timestamp(),
                    x["event_id"],
                ),
            ),
        )
    except ERRORS:
        return dict(rows=[], gap="EVENT_STATUS_UNAVAILABLE")
