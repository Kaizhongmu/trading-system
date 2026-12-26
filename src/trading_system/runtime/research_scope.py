"""Translate reviewed topic evidence into local company work without expanding the trading basket."""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from ..core import instant, ET
from .book import ticker
from .research_evidence import ref


def coverage(settings, at, articles, trends, companies, states):
    """Mentions are leads only. A covered public universe cannot be inferred from news."""
    chosen = settings["category"]
    limit = instant(at)
    since = limit.astimezone(ET) - timedelta(weeks=settings["weeks"])
    exclude = {settings["sector"], settings["market"]}
    interests = {settings["symbol"], *settings["peers"]}
    sources = defaultdict(lambda: defaultdict(set))
    trend_refs = defaultdict(set)
    for trend in trends:
        trend_refs[trend["category"]].add(trend["ref"])
    for key, item in articles.items():
        if not since <= instant(item["published_at"]) <= instant(item["reviewed_at"]) <= limit:
            continue
        for name in set(item.get("symbols", [])) - exclude:
            try:
                ticker(name)
            except ValueError:
                continue
            for group in set(item.get("domains", [])):
                sources[group][name].add(key)
    assigned = {c["symbol"]: c for c in companies if c.get("symbol")}
    rows = []
    for symbol in sorted(interests | set(assigned) | set(sources.get(chosen, {}))):
        if symbol in exclude:
            continue
        company = assigned.get(symbol)
        keys = sorted(sources.get(chosen, {}).get(symbol, []))
        state = states.get(symbol, {})
        actual = company and company.get("source_version")
        status = company["status"] if company else state.get("status", "unverified")
        if actual and company["start"]:
            phase = "related"
        elif actual and status != "active":
            phase = "restricted"
        elif actual and company.get("rank") is not None:
            phase = "ranked"
        elif actual:
            phase = "incomplete"
        else:
            phase = "discovered" if keys else "manual"
        rows.append(
            dict(
                symbol=symbol,
                category=company["category"] if actual else chosen,
                origin="selected"
                if symbol == settings["symbol"]
                else "peer"
                if symbol in interests
                else "research",
                stage=phase,
                status=status,
                article_refs=keys,
                company_ref=company.get("source_version") if company else None,
                latest_at=max((articles[k]["reviewed_at"] for k in keys), key=instant, default=None),
                rank=company.get("rank") if company else None,
            )
        )
    groups = set(sources) | set(trend_refs) | ({chosen} if chosen else set())
    topics = [
        dict(
            category=group,
            mentions=len(sources[group]),
            trend_refs=sorted(trend_refs[group]),
            selected=group == chosen,
        )
        for group in sorted(groups)
    ]
    work = [
        dict(
            owner="Agent2",
            reason="VERIFY_COMPANY_MEMBERSHIP",
            scope=r["symbol"],
            article_refs=r["article_refs"],
            category=chosen,
            action="核对主体、业务方向和美国上市资格，未上市标杆另列",
            id=ref([chosen, r["symbol"], r["article_refs"]]),
        )
        for r in rows
        if r["stage"] == "discovered"
    ]
    return dict(
        at=at,
        category=chosen,
        topics=topics,
        companies=rows,
        benchmarks=[
            x["detail"]["name"] for x in companies if not x["symbol"] and x["status"] == "unlisted"
        ],
        ranked=sum(r["stage"] == "ranked" for r in rows),
        tasks=work,
        market_complete=False,
        market_denominator=None,
        scope="reviewed_sources_and_manual_selection",
    )
