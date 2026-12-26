"""Closed research dialects. They cannot supply review, receipt or dispatch identities."""
from __future__ import annotations

from ..core import canonical, check
from ..events import _TIERS, _TYPES
from .research_companies import _AMOUNTS, _BANDS, _FIELDS
from .research_sources import WEB_TOPICS
from .research_market import _MECHANISMS


def obj(**fields):
    return dict(type="object", properties=fields, additionalProperties=False, required=list(fields))


def arr(item):
    return dict(type="array", items=item)


def choice(*values):
    return dict(type="string", enum=list(values))


def optional(kind):
    return dict(anyOf=[kind, dict(type="null")])


S, B, N, I = ({"type": key} for key in ("string", "boolean", "number", "integer"))
STRINGS, INDEXES = arr(S), arr(I)
ABSTRACT = obj(
    item=I,
    translated_title=S,
    domains=dict(STRINGS, description="原文明示的行业或业务主题名称。与所引指标和趋势的 category 逐字对应，不填网站域名、链接或媒体名。"),
    symbols=STRINGS,
    topic=choice(*WEB_TOPICS),
    credibility=choice(*_TIERS),
    facts=STRINGS,
    opinions=arr(obj(speaker=S, opinion=S)),
)
TREND = obj(
    sources=INDEXES,
    category=S,
    sector=S,
    subsector=S,
    logic=S,
    demand_scale=S,
    expected_window=S,
    duration=choice("short_term", "structural"),
    topic=choice("macro", "technology", "demand_gap", "emerging_hotspot", "current_hotspot", "other"),
    drivers=STRINGS,
    falsifiers=STRINGS,
    impact=N,
    probability=N,
    confidence=N,
)
METRIC = obj(
    sources=INDEXES,
    symbol=S,
    category=S,
    metric=S,
    unit=S,
    observed_on=S,
    value=N,
    purpose=choice("measurement", "consensus"),
    scope=choice("security", "category"),
    sector=optional(S),
    subsector=optional(S),
    period=optional(S),
    metric_type=optional(choice("demand", "adoption", "shortage", "incidents")),
)
QUALITATIVE = obj(
    dimension=choice("barrier", "maturity", "demand_fit"),
    stage=choice(*_BANDS),
    reason=S,
    sources=INDEXES,
    customers=STRINGS,
    advantage=optional(S),
)
CLAIM = obj(
    source=I,
    field=choice(*_FIELDS),
    kind=choice("fact", "issuer", "third_party"),
    text=S,
    plan=optional(choice("10b5-1", "outside_plan", "unknown")),
    quarter_end=optional(S),
    ps=optional(N),
    pe=optional(N),
    peg=optional(N),
    impact_rank=optional(I),
    distribution=arr(obj(rating=S, count=I)),
    average_target=optional(N),
    estimate=optional(I),
    expected=optional(S),
    actual=optional(S),
    unit=optional(S),
)
# Older signed submissions omitted observation and methodology. Their source
# edition remains visible, but cannot supply a valuation comparison date.
CLAIM = dict(anyOf=[obj(**CLAIM["properties"], as_of=optional(S), valuation_basis=optional(S)), CLAIM])
CHECK = obj(
    source=I,
    metric=S,
    unit=S,
    condition=S,
    op=choice("lt", "le", "eq", "gt", "ge"),
    threshold=N,
    horizon=I,
)
QUARTER = obj(
    source=I, quarter=S, period_end=S, unit=S, disclosed_at=S, **{name: optional(S) for name in _AMOUNTS}
)
COMPANY = obj(
    sources=INDEXES,
    symbol=optional(S),
    name=S,
    category=S,
    status=choice("active", "halted", "delisted", "unlisted", "expired"),
    exchange=choice("NYSE", "Nasdaq", "unlisted"),
    instrument=optional(choice("ADR", "common")),
    status_source=I,
    liquidity_source=optional(I),
    valid_until=optional(S),
    basis=arr(QUALITATIVE),
    claims=arr(CLAIM),
    invalidations=arr(CHECK),
    quarters=arr(QUARTER),
)
RELATED = obj(
    **COMPANY["properties"],
    related_to=S,
    link=choice("supply_chain", "customer", "competitor", "regulation", "technology_bottleneck"),
    transmission=S,
)
STRUCTURE = obj(
    sources=INDEXES, symbol=S, day=S, mechanism=choice(*_MECHANISMS), text=S, direction=N, confidence=N
)
EXPECTATION = obj(expected_metric=S, observed_on=S, unit=S, actual=S)
EVENT = obj(
    sources=INDEXES,
    symbol=S,
    type=choice(*_TYPES),
    document_id=S,
    window_ref=S,
    reason=S,
    major=B,
    transmission=optional(S),
    expiration=B,
    same_tier_conflict=B,
    expectation=optional(EXPECTATION),
)
UPCOMING = obj(
    sources=INDEXES,
    symbol=S,
    scheduled_day=S,
    type=choice(*_TYPES, "expiry"),
    schedule_ref=S,
    transmission=optional(S),
    major=B,
    cancelled=B,
)
PAPER = obj(source=I, work=S, year=I, chapter_or_page=S, applicability=S, qualitative=B, factor=S)
STREAMS = {
    "agent1": dict(trend=TREND, indicator=METRIC),
    "agent2": dict(company=COMPANY),
    "agent3": dict(
        event=EVENT, upcoming=UPCOMING, indicator=METRIC, structure=STRUCTURE, related=RELATED
    ),
    "learning": dict(paper=PAPER),
}


def report_schema(role):
    check(role in STREAMS, "RESEARCH_ROLE")
    return obj(
        **({} if role == "learning" else {"readings": arr(ABSTRACT)}),
        **{k: arr(spec) for k, spec in STREAMS[role].items()},
    )


def output_schema(role, base):
    return obj(**base["properties"], research=report_schema(role))


def validate(role, research, n):
    """Also bound untrusted generated text and use only zero-based local references."""
    from jsonschema import Draft202012Validator

    check(0 <= n <= 32 and len(canonical(research)) <= 100_000, "BRIEF_SIZE")
    check(Draft202012Validator(report_schema(role)).is_valid(research), "BRIEF_SCHEMA")
    stack = [research]
    while stack:
        item = stack.pop()
        if type(item) is str:
            check(
                len(item) <= 1500 and not any(ord(c) < 32 and c not in "\r\n\t" for c in item),
                "BRIEF_TEXT",
            )
        elif type(item) is list:
            check(len(item) <= 80, "BRIEF_SIZE")
            stack.extend(item)
        elif type(item) is dict:
            for k, v in item.items():
                if k == "sources":
                    check(v and len(set(v)) == len(v), "BRIEF_REFERENCES")
                elif (
                    k not in ("source", "item", "status_source", "liquidity_source", "estimate")
                    or v is None
                ):
                    continue
                indexes = v if k == "sources" else [v]
                check(all(type(x) is int and 0 <= x < n for x in indexes), "BRIEF_REFERENCE")
            stack.extend(item.values())
    readings = research.get("readings", [])
    check(len({r["item"] for r in readings}) == len(readings), "DUPLICATE_READING")
    return research


def misplaced_host(domains):
    """A website is a source locator, never the business topic of the document."""
    import re

    return any(
        re.fullmatch(r"(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,24}(?:[/:?#].*)?", name.strip(), re.I)
        for name in domains
    )


def instructions(role):
    lead = "用 items 的从零开始的编号作 source、sources 和 item。无原件或字段不确定，留空数组或 null，禁止推测。"
    if role == "learning":
        from .learn import TEMPLATES

        return lead + "论文必须核到页码或章节，明确频率、机制、证伪条件和局限。只可从这些公式键选择 factor：" + "、".join(sorted(TEMPLATES))
    common = lead + (
        "readings 仅列实际读到的完整原件，摘要写入 finding。标题译成中文，事实和归属观点分列，"
        "domains 逐项写原文支持的行业或业务主题，不填网站域名。每个所引指标和趋势的 category 要逐字列在对应原件的 domains 中。"
        "date 必须是原文精确发布时刻并含时区，不明留空。不得填写审核回执或独立意见。"
        "仅经注明的事前一致预期用 consensus，其余已披露观测用 measurement。"
        "公司指标用 security。行业统计仅可用 measurement、category 和符号 *，写明行业、细分、统计期与指标类型。"
    )
    if role == "agent1":
        return common + "趋势要两份独立来源，名称与 domains 一致。影响、概率和信心只在 0 至 1 内作待复核估计。"
    if role == "agent2":
        return common + (
            "不编造上市资格及有效期，未上市标杆不写证券代码。财报只填独立单季同单位金额的十进制定点字符串，"
            "不得直接用累计值，资本开支用正数。经营、估值、持仓及风险都注明资料编号。由代码计算最终分数。"
            "分析师与估值按原件填观察日 as_of（YYYY-MM-DD），不明留空。估值的 valuation_basis 须含计算口径和期间，"
            "仅明确可比时写 TTM、LTM、NTM 或 FY 加四位年份。PEG 还须按已披露的每股收益增长年数加后缀，"
            "如 TTM / EPS growth forward 3Y 或 TTM / EPS growth trailing 1Y。口径不明留空，不能套用示例。"
            "不同口径分行填写。评级按原分组与人数逐项登记，单项评级不推成共识。"
            "average_target 仅用原件明列的平均目标价，unit 标明币种，缺评级或目标价时分别留空。"
        )
    return common + (
        "已发生与日程分开，保留公告编号和事件窗口，判断直接或传导影响，不能替代三人盲评。"
        "原件须逐条对应目标公司，传导影响用独立记录，逐份填写 transmission，不能混入直接来源。"
        "expectation 只列已披露的实际值、待比预期指标原名、观察日期与单位。缺项写 null。"
        "structure 只作推断，related 只列名单外强关联公司和传导证据，不能覆盖已选公司的评分。"
    )
