"""Read-only source preferences and effective availability for the existing worker."""
from __future__ import annotations

from .subscription import ROLES
from .connections import _check_filings, private_config

_LABELS = {
    "agent1": ("Agent 1 · 公开新闻", "按研究周期广搜，不带股票或行业。"),
    "agent2": ("Agent 2 · 公司资料", "限已交接方向、目录内待补的已选公开代码。"),
    "agent3": ("Agent 3 · 公司事件", "限本人已冻结名单中的已选公开代码。"),
    "learning": ("Learning · 公开论文", "检索公开研究，不更换模型。"),
}


def enabled_roles(subscription, requested):
    if not subscription:
        return ()
    if requested is None:
        return ROLES
    return tuple(role for role in ROLES if role in requested)


def source_gap(home):
    """No fetch or material reservation before the private allowlist is usable."""
    try:
        ids, hosts, _ = _check_filings(private_config(home, "sources.json"))
        if not (ids or hosts):
            return "缺少获准的发行人或申报范围。"
    except (ValueError, OSError, TypeError, KeyError, OverflowError) as exc:
        return {
            "CONFIG_MISSING": "未配置获准的公告来源。需发行人地址或 SEC 申报范围及公开联系标识。",
            "SEC_CONTACT_REQUIRED": "缺少获准用于 SEC 请求的公开联系标识。",
            "OWNER_ONLY_CONFIG": "来源文件未通过本机私有权限检查。",
        }.get(str(exc), "来源配置不合格，需核对授权范围。")
    return None


def _blocked(reason):
    if reason == "SUBSCRIPTION_HOLD":
        return "订阅额度触及停派线。"
    if reason.startswith(("QUOTA_", "WEEKLY_LIMIT_", "USAGE_LIMIT_")):
        return "订阅额度无法核实，暂停外部检索。"
    if reason in ("CHATGPT_SESSION_REQUIRED", "NO_SUBSCRIPTION_CLIENT", "LOGIN_CHECK_TIMEOUT"):
        return "本机订阅客户端或会话不可用。"
    return "订阅检索暂停，详见夜间研究记录。"


def status(runtime, selected, gap):
    """Return only fixed local labels. No URLs, symbols, contacts or provider error text."""
    rows = []

    def row(key, label, enabled, option, reason, state="ready"):
        rows.append(dict(key=key, label=label, enabled=bool(enabled), state=state if enabled else "off",
                         reason=reason if enabled else "本次启动已关闭。",
                         flag="--no-" + option if option else None))

    row("daily", "匿名日线", runtime["automatic_daily"], "fetch-daily",
        "仅取研究范围内的日线，收件结果见行情记录。" if selected else "等选股后取价。",
        "ready" if selected else "waiting")
    row("reader", "本机读报", runtime["reader"], "reader", "仅读取已保存的卡片，正文和覆盖另核。")
    for role, (label, note) in _LABELS.items():
        reason = runtime.get("subscription_error")
        state = "waiting"
        if reason:
            state, note = "blocked", _blocked(reason)
        elif role != "agent1" and not selected:
            note = "当前没有选股，夜间仅检查 Agent 1。"
        else:
            note += "20:00–23:00 ET 按条件核对会话与额度，实际启动看回执。"
        row(role, label, role in runtime["search_roles"], role + "-search", note, state)
    row("filings", "SEC 与公司公告", runtime["public_filings"], "public-filings",
        gap or ("限核准索引。财务快照另核映射。" if selected else "待选股后按核准范围收件。"),
        "blocked" if gap else "ready" if selected else "waiting")
    row("originals", "公告原件", runtime["collect_originals"], "collect-originals",
        gap or "20:00–23:00 ET 核对当日草稿和授权来源，原件另送审。", "blocked" if gap else "waiting")
    # The optional host callback is distinct from the subscription and file inbox.
    rows.append(dict(key="topics", label="逐题 Web Search", enabled=False, state="blocked", flag=None,
                     reason="未连接逐题检索宿主。可接收已授权批次，订阅检索单独记账。"))
    return rows
