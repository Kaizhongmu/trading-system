"""Read-only Part 1 review. Pair counts and model evidence remain separate."""
from __future__ import annotations

from collections import Counter
from datetime import date

from .. import safety
from ..baseline import _number
from ..core import check, instant
from ..desk_inputs import settings as run_settings
from ..trading_clock import calendar_rows
from . import daily_coverage
from .clock import SCHEDULE_NOTICE
from .daily_data import pin


TARGETS = (("on", "overnight"), ("id", "intraday"), ("close", "close"))


def coverage_monitors(snapshot, at):
    """Recompute T16 from dated, aligned pairs. Period totals cannot supply a window."""
    if not snapshot:
        return {name: None for _, name in TARGETS}
    check(
        snapshot["version"] == pin({k: v for k, v in snapshot.items() if k != "version"})
        and instant(snapshot["as_of"]) == instant(at),
        "REVIEW_COVERAGE_VERSION",
    )
    trial, days = snapshot["trial"], snapshot["days"]
    scope = snapshot["scope"]
    scope_ref = pin(scope) if scope else None
    safety._trial(trial)
    check(
        len(days) <= 120
        and (days[-1]["day"] if days else None) == snapshot["last"]
        and bool(trial) == bool(snapshot["selection_ref"]),
        "REVIEW_COVERAGE_WINDOW",
    )
    check(
        scope is None
        or (daily_coverage.valid(scope) and scope["selection_ref"] == snapshot["selection_ref"]),
        "REVIEW_COVERAGE_SCOPE",
    )
    if days:
        calendar = calendar_rows(
            date.fromisoformat(days[0]["day"]),
            date.fromisoformat(snapshot["last"]),
            available_at=SCHEDULE_NOTICE,
        )
        closed = [
            s["session_date"] for s in calendar if s["close_at"] and instant(s["close_at"]) <= instant(at)
        ]
        check([r["day"] for r in days] == closed, "REVIEW_COVERAGE_CALENDAR")
    result = {}
    for key, name in TARGETS:
        hits = [r["hits"][key] for r in days]
        check(
            all(
                v is None
                or (
                    type(v) is bool
                    and scope_ref
                    and row.get("scope_ref") == scope_ref
                    and row.get("evidence")
                    and not row.get("gap")
                )
                for row, v in zip(days, hits)
            ),
            "REVIEW_COVERAGE_HIT",
        )
        counts = [None if hit is None else (int(hit), 1) for hit in hits]
        result[name] = dict(
            safety._coverage(counts, trial),
            first=days[0]["day"] if days else None,
            last=snapshot["last"],
            selection_ref=snapshot["selection_ref"],
            scope_ref=scope_ref,
            gap_pp=trial["T16_gap_pp"] if trial else None,
            source=snapshot["version"],
        )
    return result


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
    monitors = coverage_monitors(report.get("part1_coverage"), report["as_of"])
    for _, name in TARGETS:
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
        monitor = monitors[name]
        check(result.get("T16") == monitor, "REVIEW_T16_MISMATCH")
        warning = monitor["would_alert"] if monitor else None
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
            T16=monitor,
            coverage_warning=warning,
            comparisons=comparison,
        )
    minimum = run_settings()["shadow_minimum"]
    return dict(
        version="part1-review-2",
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
