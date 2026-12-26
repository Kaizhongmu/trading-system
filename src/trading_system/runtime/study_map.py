"""Research-only reading map. Anchors point to the owner's 2018 electronic edition.

Numeric thresholds are hypotheses. The central recipe is computed by
signal_factors using the specification's candle rules and closed bars.
No original paragraphs, charts or path names belong in this module.
"""
from __future__ import annotations

METHOD = "local_epub_anchor_check_v2"

# Chapter, anchors, required concepts, application. Unsupported chapters
# stay in the index with a reason and never generate a factor by themselves.
PLAN = (
    (1, 13, 17, ("蜡烛图",), "以价格序列解释图形。章节仅作背景，不能单独推出方向。"),
    (2, 25, 84, ("实体", "影线", "十字星"), "保持连续几何量，区分十字星与小实体，结合当时可见的位置检验。"),
    (3, 85, 201, ("锤子", "流星", "吞噬", "窗口", "启明星"), "严格分离形成、确认与可用时间。缺口与方向形态分开，避免把盘中断流当成窗口。"),
    (4, 202, 232, ("风险", "收益", "趋势", "支撑", "阻力"), "趋势、位置与成本联合检验。禁止以形态自动设定仓位或交易。"),
    (5, 238, 252, ("移动平均", "差异指数", "偏离"), "偏离程度与形态交互，按日波动率归一。盘中十格均值是待验映射。"),
    (6, 253, 294, ("三线反向", "收盘", "突破"), "按价格突破更新的序列不等距。须另外冻结触发时钟和最近三线，不能将一线当成两分钟。"),
    (7, 295, 316, ("砖形", "收盘"), "价格步长会改变样本数量。同价跨多砖不能算多次独立观察，暂不纳入按时段训练。"),
    (8, 317, 361, ("钥匙图", "转向", "收盘"), "转向须用当时已知的价格触发。日后确认的拐点不能标回旧时段，暂不作为盘中方向。"),
)

EXTRA = (
    (
        "c2_lower_long_x_low_distance",
        2,
        79,
        84,
        ("下影线", "支撑", "趋势"),
        "检验长下影线在当时已知日内低点附近的含义。日线支撑不等于两分钟反弹。",
    ),
    ("c2_upper_long_x_high_distance", 2, 79, 84, ("上影线", "阻力", "趋势"), "检验长上影线与截至当前的日内高点距离。不能使用收盘后全日极值。"),
    ("c2_confirmed_hammer", 3, 86, 97, ("锤子", "下影线", "趋势"), "下跌后锤子形需新低与后续向上突破。两分钟趋势、确认和阈值按系统规则另验。"),
    ("c2_confirmed_shooting_star", 3, 98, 105, ("流星", "上影线"), "上涨后流星形需新高与后续向下突破。两分钟强弱不沿用日线胜率。"),
    (
        "c2_confirmed_bullish_engulfing",
        3,
        118,
        143,
        ("吞噬", "实体", "趋势"),
        "以阳实体覆盖阴实体为反转假设。只用收盘确认后可见的数据，剔除跨停牌样本。",
    ),
    (
        "c2_confirmed_bearish_engulfing",
        3,
        118,
        143,
        ("吞噬", "实体", "趋势"),
        "以阴实体覆盖阳实体为反转假设。与看涨方向分检，不能套用长期样本统计。",
    ),
    ("c2_confirmed_morning_star", 3, 183, 191, ("启明星", "实体"), "三根完整蜡烛后再确认。中间实体的数值界限来自系统规则，不能倒推第一根时点。"),
    (
        "c2_doji_body_ratio_x_momentum_15m",
        4,
        214,
        221,
        ("趋势", "十字星", "支撑"),
        "用十五分钟标准化动量表征近端趋势。该交互是盘中假设，不等同于日线趋势。",
    ),
    (
        "c2_doji_body_ratio_x_ma10_distance",
        5,
        241,
        252,
        ("移动平均", "差异指数", "收盘"),
        "用截至当前十格收盘均价构造标准化偏离，检验十字星后的回归。十格与日线须分开验证。",
    ),
)

# Pattern lengths determine the independently planned warm-up, including
# the confirmation candle plus one strictly later decision time.
CONFIRM = {
    "c2_confirmed_hammer": (1, "down>=1.5ATR,low<min10,B/R>0.1,L>=2B,U/R<=0.1", 1),
    "c2_confirmed_shooting_star": (1, "up>=1.5ATR,high>max10,U>=2B,L/R<=0.1", -1),
    "c2_confirmed_bullish_engulfing": (2, "down>=1.5ATR,positive body covers preceding negative body", 1),
    "c2_confirmed_bearish_engulfing": (2, "up>=1.5ATR,negative body covers preceding positive body", -1),
    "c2_confirmed_morning_star": (
        3,
        "negative B1>=0.6ATR and B1/R1>=0.5,B2<=0.30B1,positive C3>(O1+C1)/2",
        1,
    ),
}


def templates():
    for key, (size, rule, sign) in CONFIRM.items():
        boundary = "above pattern high" if sign > 0 else "below pattern low"
        thresholds = (
            ("B2/B1<=0.35", "B2/B1<=0.30", "B2/B1<=0.25")
            if size == 3
            else ("trend>=1.25ATR", "trend>=1.50ATR", "trend>=1.75ATR")
        )
        yield key, (
            "new_factors",
            key,
            f"{sign}*I({rule},next close {boundary},confirmation before decision)",
            "Test continuation of confirmed upside reversal"
            if sign > 0
            else "Test continuation of confirmed downside reversal",
            "Shares trend, ATR and body geometry with other reversals",
            ("OHLC",),
            *thresholds,
        )
    for side, level, letter in (("lower", "low", "L"), ("upper", "high", "U")):
        key = f"c2_{side}_long_x_{level}_distance"
        yield key, (
            "combination_changes",
            key,
            f"I({letter}>B)*(close-session_{level}_so_far)/close*10000/sigma_day_bps",
            "Test rejection near a running " + level,
            "Related to shadow and intraday range",
            ("OHLC", "prior_variance"),
            "shadow/B>0.8",
            "shadow/B>1.0",
            "shadow/B>1.2",
        )
    for right, formula in (
        ("momentum_15m", "log_return_15m_bps/sigma_15m_bps"),
        ("ma10_distance", "(close-MA10)/close*10000/sigma_day_bps"),
    ):
        key = "c2_doji_body_ratio_x_" + right
        yield key, (
            "combination_changes",
            key,
            "I(0<B/R<=0.10)*" + formula,
            "Test exhaustion of the preceding move",
            "Related to Doji and " + right,
            ("OHLC", "prior_variance"),
            "0.15",
            "0.10",
            "0.05",
        )
