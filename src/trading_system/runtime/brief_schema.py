"""Closed research dialects. They cannot supply review, receipt or dispatch identities."""
from __future__ import annotations

from ..core import canonical, check, digest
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
    reading = ABSTRACT
    if role == "agent1":
        # Old receipts retain their exact bytes. New readings can identify the
        # actual originator and event even when the outlet rewrote the headline.
        reading = dict(anyOf=[ABSTRACT, obj(
            **ABSTRACT["properties"], originator=optional(S), source_event=optional(S)
        )])
    return obj(
        **({} if role == "learning" else {"readings": arr(reading)}),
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
    for r in readings:
        for k in ("originator", "source_event"):
            if r.get(k) is not None:
                check(len(r[k]) <= 200 and any(c.isalnum() for c in r[k]), "ORIGIN")
    return research


def misplaced_host(domains):
    """A website is a source locator, never the business topic of the document."""
    import re

    return any(
        re.fullmatch(r"(?:https?://)?(?:[a-z0-9-]+\.)+[a-z]{2,24}(?:[/:?#].*)?", name.strip(), re.I)
        for name in domains
    )


# Product methods distilled for a public-only work order. Never interpolate the
# developer files, local archive, selection notes, or untrusted news into it.
INTAKE = "skill1-intake"
TREND_METHOD = "skill2-trend-research"
COMPANY_METHOD = "skill3-company-research"
METHODS = {
    INTAKE: "公开网页检索不能计作 Apple News 阅读。按原出版方、原件与修订分路，同源转载不能互证。"
    "题卡、摘要和部分阅读只作线索，缺原件或时钟逐项写 gaps。事实、作者观点与研究推断分别记录。",
    TREND_METHOD: "跨行业广搜，不由个股反推方向。逐项列大方向 sector、细分 subsector、证据所属主题 category。"
    "读到原始出处时在 readings 填 originator（原始披露者）及 source_event（主体、项目或统计期与事件）。同一事件用同一名称，证据不足填 null。"
    "首轮按来源和日期独立检索，后续只循已登记的公开线索扩查，补充材料也先列入 items、readings 与 sources。"
    "同一事件的转载只算一次。drivers 写需求方证据的出处、时点、阶段及缺项，区分意向、试点、已采购、部署和付费。"
    "缺直接需求证据仅列观察。新闻热度不是有效需求或股价预测。因素按证据开放取舍，不设封闭行业或打分清单。"
    "用 logic 和 expected_window 分列短期与未来约一季度的变化、驱动、需求规模或未知、置信依据、反例和可观察的失效条件。"
    "只提待审假设。由独立复核核对原件及版本，系统将通过的方向自动交给 Agent 2，公司名单由本人最终确认。没有可核趋势时留空并写明缺口。",
    COMPANY_METHOD: "分列手选公司、同业与未上市标杆。核四季独立财报、竞争壁垒、风险与失效依据，"
    "区分公司说法、事实和第三方观点。13F 是滞后季末持仓，拟售不作成交。"
    "壁垒、增长、盈利、成熟度、需求契合和 Rule of 40 的依据缺项留空，不填零，不调权打分。",
}
ROLE_METHODS = {
    "agent1": (INTAKE, TREND_METHOD),
    "agent2": (INTAKE, COMPANY_METHOD),
    "agent3": (INTAKE, COMPANY_METHOD),
    "learning": (),
}


def method(role, route=None):
    """Identify the exact compiled instructions and dialect, not a model execution or review."""
    check(role in ROLE_METHODS, "RESEARCH_ROLE")
    skills = ROLE_METHODS[role]
    if route == "article" or (role == "agent3" and route and route != "related"):
        skills = (INTAKE,)
    return dict(
        role=role,
        skills=list(skills),
        version=digest(canonical([role, instructions(role), report_schema(role)])),
    )


def instructions(role):
    check(role in ROLE_METHODS, "RESEARCH_ROLE")
    rules = []
    for name in ROLE_METHODS[role]:
        scope = "仅适用于 related 的名单外 start 候选。" if role == "agent3" and name == COMPANY_METHOD else ""
        rules.append(f"【{name}】{scope}{METHODS[name]}")
    return "".join(rules) + _fields(role)


def _fields(role):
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
        "8-K Item 2.02 须区分主文与业绩公告。核实关联时 document_id 写 sec-2.02: 后接完整带短横线的申报号，不加空格。"
        "sources 只引主文明列的公告附件或对应公司原文，正文写入事实，首发不明留缺。SEC 受理时间不能填作首发或实收。"
        "已结束期间业绩用 earnings，只有公司明确给出前瞻指引才单列 guidance。同一公告的多个链接放进同一事件。"
        "原件须逐条对应目标公司，传导影响用独立记录，逐份填写 transmission，不能混入直接来源。"
        "expectation 只列已披露的实际值、待比预期指标原名、观察日期与单位。缺项写 null。"
        "structure 只作推断，related 只列名单外强关联公司和传导证据，不能覆盖已选公司的评分。"
    )
