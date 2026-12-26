"""Read-only Part 1 review. Pair counts and model evidence remain separate."""
from __future__ import annotations

from collections import Counter

from ..baseline import _number
from ..core import check, instant
from ..desk_inputs import settings as run_settings
from .daily_data import pin


def _data_task(code):
    """Route actionable gaps to the relevant owner through Communicate."""
    if code.startswith("T16_COVERAGE"):
        return "Review", "复核最近已签发的主档覆盖率与风险尺度，保留原始区间"
    if code.startswith(("SHORT_EVENT", "NO_COLD", "NO_IDENTIFIED", "OVERLAP", "PARTIAL_FIRST")):
        return "Agent3", "核对独立母事件、可知时刻、分段残差和冷启动先验依据"
    if code.startswith(("SCORE", "START", "AGENT3")):
        return ("Agent3" if code.startswith("AGENT3") else "Agent2"), "核查当时有效的名单、复核回执和评分缺项"
    if code.startswith(("INSUFFICIENT_CALIBRATION", "SHORT_SIGMA")):
        return "Training", "按交易日顺序积累已封存预测和到期反馈，不补签"
    if code.startswith(("NO_PEERS", "SINGLE_PEER")):
        return "Agent2", "核对主分类中可复验的同业及其有效日期"
    if code == "IV_OFF":
        return "Data", "核实可用的日尺度隐含波动率来源，缺失时保留关闭标记"
    if code == "OFF_CHECKPOINT":
        return "Controller", "部署点单列，按下一次完整检查点继续"
    return "Data", "核对来源、交易时钟、复权、样本窗口和缺口，保留原件"


def review(*, report):
    """Create issue tickets from the actual evaluation, with no research-day credit."""
    instant(report["as_of"])
    counts = Counter()
    affected = {}
    for row in report["days"]:
        for gap in set(row["gaps"]):
            counts[gap] += 1
            affected.setdefault(gap, []).append(row["day"])
    tasks = []
    evidence = pin({k: v for k, v in report.items() if k != "part1_review"})

    def add(owner, code, scope, action, dates=None):
        tasks.append(
            dict(
                owner=owner,
                reason=code,
                scope=scope,
                action=action,
                days=dates or [],
                id=pin([evidence, owner, code, scope]),
            )
        )

    for gap in sorted(counts):
        owner, action = _data_task(gap)
        add(owner, gap, "daily", action, affected[gap])

    targets = {}
    for name in ("overnight", "intraday", "close"):
        result = report[name]
        scores = result["model"]
        comparison = {}
        for control, pair in sorted(result["paired"].items()):
            n, improvement = pair["n"], pair["delta_log_score"]
            check(
                type(n) is int
                and n >= 0
                and n == pair["model"]["n"] == pair["control"]["n"]
                and n <= scores["n"]
                and (
                    improvement is None
                    if not n
                    else _number(improvement) == pair["model"]["log_score"] - pair["control"]["log_score"]
                ),
                "REVIEW_PAIR",
            )
            comparison[control] = dict(
                n=n, delta_log_score=improvement, ahead=improvement > 0 if n else None
            )
            if n and improvement <= 0:
                add(
                    "Review",
                    "NO_LOG_SCORE_ADVANTAGE",
                    name + "/" + control,
                    "按相同预测日分开复核均值误差与波动尺度，登记候选后再检验",
                )
        conformal = result["conformal"]
        band = conformal["90"]
        warning = band["n"] >= 60 and _number(band["coverage"]) < 0.8
        if warning:
            add("Review", "T16_COVERAGE", name, "隔离欠覆盖序列，核对已发区间、IV 开关、量纲和延迟反馈")
        if not scores["n"]:
            add("Data", "NO_MATCHED_OUTCOME", name, "核对发行时钟和实际成交回执，空分母不记胜负")
        targets[name] = dict(
            n=scores["n"],
            log_score=scores["log_score"],
            gaussian90=scores["gaussian90"],
            brier=scores["brier"],
            ece=scores["ece"],
            conformal=conformal,
            coverage_warning=warning,
            comparisons=comparison,
        )
    minimum = run_settings()["shadow_minimum"]
    return dict(
        version="part1-review-1",
        source=evidence,
        as_of=report["as_of"],
        mode=report["mode"],
        targets=targets,
        gap_counts=dict(counts),
        tasks=tasks,
        published=False,
        shadow=dict(
            minimum_sessions=minimum, authorized_sessions=0, reason="RESEARCH_ONLY", promotion=False
        ),
    )
