"""Conservative subject and origin checks shared by draft and ledger admission."""
from __future__ import annotations

from unicodedata import normalize, category
from urllib.parse import urlsplit
import re

from ..core import check, instant
from ..news_routes import APPLE

_ALIASES = {
    "wsj": "wallstreetjournal",
    "thewallstreetjournal": "wallstreetjournal",
    "wsjcom": "wallstreetjournal",
    "barronscom": "barrons",
    "marketwatchcom": "marketwatch",
    "bloombergnews": "bloomberg",
    "bloomberglp": "bloomberg",
    "bloombergbusiness": "bloomberg",
    "bloombergcom": "bloomberg",
    "forbescom": "forbes",
    "yahoofinancecom": "yahoofinance",
    "financeyahoocom": "yahoofinance",
    "reutersnews": "reuters",
    "reuterscom": "reuters",
    "thomsonreuters": "reuters",
    "ussec": "sec",
    "secgov": "sec",
    "ussecuritiesandexchangecommission": "sec",
    "securitiesandexchangecommission": "sec",
}


def publisher(value):
    """Keep the display string unchanged. Collapse typography, format signs and known aliases."""
    check(type(value) is str, "PUBLISHER")
    key = "".join(
        ch for ch in normalize("NFKC", value).casefold() if ch.isalnum() and category(ch) != "Cf"
    )
    check(key, "PUBLISHER")
    return _ALIASES.get(key, key)


def origin_keys(row):
    """Validate provenance on individual intake before aggregating any origins."""
    owner = publisher(row["publisher"])
    keys = {("publisher", owner), ("body", row["body_sha256"])}
    # These extra links can only join reports, never split two previously
    # dependent pieces of evidence. Edition, site and publisher checks remain.
    if row.get("original_publisher") is not None:
        keys.add(("publisher", publisher(row["original_publisher"])))
    if row.get("source_event") is not None:
        keys.add(("event", publisher(row["source_event"])))
    url = row.get("source_url")
    if url:
        parsed = urlsplit(url)
        host = re.sub(r"^www[0-9]*\.", "", parsed.hostname or "")
        keys.add(("document", host + parsed.path))
        # The Apple reader hosts unrelated publications. Preserve the publisher identity.
        if host and row.get("channel") != APPLE:
            keys.add(("host", host))
            alias = publisher(host)
            if alias in _ALIASES.values():
                keys.add(("publisher", alias))
    return keys


def count_origins(rows):
    groups = []
    for row in rows:
        merged = origin_keys(row)
        rest = []
        for group in groups:
            if merged.isdisjoint(group):
                rest.append(group)
            else:
                merged.update(group)
        groups = [*rest, merged]
    return len(groups)


def subjects(job, evidence):
    """A related sector article may explain context, never replace a security-specific fact."""
    kind = job["kind"]
    symbol = job.get("symbol")
    if (
        kind not in ("listing", "company", "indicator", "weak", "structure", "upcoming", "event")
        or symbol is None
    ):
        return
    sources = set(job["article_refs"])

    def direct(key):
        return key in sources and key in evidence and symbol in evidence[key].get("symbols", [])

    if kind in ("event", "upcoming"):
        if all(map(direct, sources)):
            return
        # A transmission statement identifies one indirect origin. It cannot authorize
        # arbitrary unrelated publications to set the timestamp or credibility.
        explanation = job.get("transmission")
        check(
            len(sources) == 1
            and type(explanation) is str
            and 0 < len(explanation.strip()) <= 4096
            and job.get("type") in ("macro", "product", "other")
            and job.get("surprise", "no_baseline") == "no_baseline"
            and not job.get("comparison"),
            "NO_EVENT_LINK",
        )
        return
    if kind in ("indicator", "weak", "structure"):
        if kind == "indicator":
            if symbol == "*" and job.get("purpose") == "measurement" and job.get("scope") == "category":
                check(all(job["category"] in evidence[k]["domains"] for k in sources), "SUBJECT_MISMATCH")
                return
            check(
                job.get("scope", "security") == "security"
                and symbol != "*"
                and all(map(direct, sources)),
                "SUBJECT_MISMATCH",
            )
        check(all(map(direct, sources)), "SUBJECT_MISMATCH")
        if kind == "weak" and job.get("signal_type") == "pead":
            check(direct(job["current_ref"]) and all(map(direct, job["prior_refs"])), "PEAD_SUBJECT")
        return
    check(direct(job["status_ref"]), "LISTING_SUBJECT")
    if job.get("instrument") == "ADR" and job.get("status") == "active" or job.get("liquidity_ref"):
        check(direct(job.get("liquidity_ref")), "LIQUIDITY_SUBJECT")
    if kind == "listing":
        return
    for row in job.get("quarters", []):
        check(direct(row["source_ref"]), "FISCAL_SUBJECT")
    for row in job.get("claims", []):
        if row.get("field") in ("holdings_13f", "insiders", "valuation", "analyst", "guidance"):
            check(
                direct(row["source_ref"])
                and (not row.get("estimate_ref") or direct(row["estimate_ref"])),
                "CLAIM_SUBJECT",
            )
    for row in job.get("basis", {}).values():
        check(any(map(direct, row["article_refs"])), "RATING_SUBJECT")
    for item in job.get("invalidations", []):
        check(direct(item["source_ref"]), "RULE_SUBJECT")


def principal(value):
    check(type(value) is str and 0 < len(value.strip()) <= 4096, "INDEPENDENT_REVIEW")
    key = "".join(
        ch for ch in normalize("NFKC", value).casefold() if not ch.isspace() and category(ch) != "Cf"
    )
    check(key, "INDEPENDENT_REVIEW")
    return key


def independent_person(value):
    check(type(value) is str and re.fullmatch("[a-zA-Z0-9_.-]{2,64}", value), "INDEPENDENT_REVIEW")
    key = principal(value)
    check(
        re.sub(r"[_.-]", "", key)
        not in {
            "agent1",
            "agent2",
            "agent3",
            "learning",
            "model",
            "subscription",
            "unknown",
            "system",
            "reviewer",
            "self",
            "coordinator",
            "learningagent",
            "trainingagent",
            "reviewagent",
            "communicate",
            "systemagent",
            "chatgpt",
            "codex",
            "bot",
            "automatic",
            "auto",
            "",
        },
        "INDEPENDENT_REVIEW",
    )
    return key


def blind(votes, excluded):
    check(type(votes) is list and len(votes) == 3, "VOTE_COUNT")
    names = {principal(value) for value in excluded}
    rooms = set()
    for vote in votes:
        check(vote.get("kind") == "human" and vote.get("independent") is True, "BLIND")
        person = independent_person(vote["judge"])
        room = principal(vote["isolation"])
        check(person not in names and room not in rooms, "BLIND")
        rooms.add(room)
        names.add(person)


def expectation(job, evidence, indicators):
    """A consensus has to be both documented and reviewed strictly before the first publication."""
    from .research_companies import _amount

    item = job.pop("expectation", None)
    if not item:
        return
    reports = [evidence[k] for k in job["article_refs"]]
    if not all(job["symbol"] in r.get("symbols", []) for r in reports):
        job["expectation_gap"] = "EXPECTATION_SUBJECT_MISMATCH"
        return
    first = min(instant(r["published_at"]) for r in reports)
    matches = [
        x
        for x in indicators
        if x.get("purpose") == "consensus"
        and x["symbol"] == job["symbol"]
        and x["metric"] == item["expected_metric"]
        and x["observed_on"] == item["observed_on"]
        and x["unit"] == item["unit"]
        and instant(x["reviewed_at"]) < first
    ]
    if not matches:
        job["expectation_gap"] = "NO_PRE_PUBLICATION_CONSENSUS"
        return
    # A new URL or route can give the same text a later publication clock
    # and another article ref. Never fall back to an older estimate for it.
    bodies = {r["body_sha256"] for r in reports}
    if any(evidence[k]["body_sha256"] in bodies for x in matches for k in x["article_refs"]):
        job["expectation_gap"] = "CONSENSUS_REPRINT"
        return
    latest = max(instant(x["reviewed_at"]) for x in matches)
    rows = [x for x in matches if instant(x["reviewed_at"]) == latest]
    if len({_amount(r["value"]) for r in rows}) != 1:
        job["expectation_gap"] = "CONFLICTING_CONSENSUS"
        return
    prior = rows[0]
    actual, expected = _amount(item["actual"]), _amount(prior["value"])
    check(actual is not None and expected is not None, "EXPECTATION_VALUE")
    job.update(
        surprise="above" if actual > expected else "below" if actual < expected else "inline",
        consensus_ref=prior["article_refs"][0],
        comparison=dict(
            item, expected=prior["value"], indicator_ref=prior["ref"], reviewed_at=prior["reviewed_at"]
        ),
    )
    return prior


def check_event_comparison(row, evidence, indicators):
    """Replay a surprise from the pinned, pre-publication measurement, even for raw imports."""
    if row.get("surprise", "no_baseline") == "no_baseline":
        check(row.get("consensus_ref") is None and row.get("comparison") is None, "NO_BASELINE")
        return
    item = row["comparison"]
    proposal = {k: item[k] for k in ("expected_metric", "unit", "observed_on", "actual")}
    derived = dict(symbol=row["symbol"], article_refs=row["article_refs"], expectation=proposal)
    matching = expectation(derived, evidence, indicators)
    check(
        matching is not None
        and all(derived[k] == row[k] for k in ("surprise", "consensus_ref", "comparison")),
        "EVENT_BASELINE_NOT_VERIFIED",
    )
    return matching
