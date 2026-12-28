"""Versioned, minimal project-channel reports. No free text crosses this boundary."""
from __future__ import annotations

import re

from ..core import ET, canonical, check, decode, digest, instant
from .lifecycle import STATES, TOPIC, describe, transition_id

REPORT = "project_notice"
_FORMAT = "project-report/1"
_PIN = re.compile("[a-f0-9]{64}")
# Same-job sources only. The links never leave the private journal.
_RECEIPTS = {
    "agent1": ("direction_proposal", "research_notes", "usage"),
    "agent2": ("company_census", "research_notes", "usage"),
    "agent3": ("research_notes", "usage", "roster_night", "roster_consumed"),
    "check": ("research_decision", "roster_review", "roster_consumed"),
    "part1": ("checkpoint",),
    "evaluation": ("task",),
    "learning": ("research_notes", "usage", "learning"),
    "training": ("training",),
    "review": ("training",),
}
# These are responsibility labels, not claims of successful handoff.
_ROLES = {
    "controller": ("总控调度", "本次服务实例", "启动后按交易日历继续，未到点的任务不会提前执行"),
    "communicate": ("版本交接与记账", "本次服务实例", "各模块读取已提交的版本，投递另查回执"),
    "agent1": ("新闻与方向研究", "获准的公开资料", "核对原件和独立复核通过后，合格方向自动交给 Agent 2"),
    "agent2": ("公司资料研究", "获准范围内的公司资料", "资料和目录核齐后，等待本人确认名单"),
    "agent3": ("公司增量研究", "本次获准研究范围", "核对增量后才可交给日卡流程"),
    "check": ("事件核对", "本次待核材料", "以审核结果决定交接或退回"),
    "market": ("闭合分钟行情核对", "本次连续盘中时段", "仅合格时格可供 Part 2 计算"),
    "part1": ("先验与日卡准备", "当次截止时可用材料", "盘前及激活环节另行核验"),
    "part2": ("盘中预测计算", "本次连续盘中时段", "到期后由评估环节配对标签"),
    "evaluation": ("标签与评估", "已登记的研究结果", "仅已成熟且合格的标签可进入训练"),
    "learning": ("学习与提案", "本次可用研究材料", "候选须交训练及复核，不直接启用"),
    "training": ("训练与比较", "截至本次任务的样本", "候选须独立复核，不能由训练自行批准"),
    "review": ("模型复核", "本次候选及对照材料", "复核不等于已获授权切换模型"),
}


def _pin(value):
    return digest(canonical(value))


def _count(value):
    if isinstance(value, (list, dict)):
        value = len(value)
    return str(value) if type(value) is int and 0 <= value <= 99999999 else "未知"


def _fact(event, topic, source, segment):
    """Only small aggregate counts and enums, never private decisions or identifiers."""
    role = event["subject"]
    if topic == "direction_proposal":
        return f"已登记 {_count(source.get('directions'))} 个独立复核合格的方向"
    if topic == "company_census":
        return (f"普查 {_count(source.get('groups'))} 个方向，"
                f"可选公司 {_count(source.get('eligible'))} 家，资料待补 {_count(source.get('needed'))} 家")
    if topic in ("research_notes", "usage"):
        check(source.get("role") == role, "REPORT_ROLE")
        if topic == "usage":
            return "订阅任务有运行回执，未核得研究结果"
        return (f"公开线索 {_count(source.get('checks'))} 条，"
                f"资料缺口 {_count(source.get('gaps'))} 项。线索尚待原件核对")
    if topic == "roster_night":
        return (f"观察记录 {_count(source.get('observations'))} 条，"
                f"新增事件 {_count(source.get('events'))} 条，缺项 {_count(source.get('gaps'))} 项")
    if topic == "roster_consumed":
        return "已记录盘前复核结果，沿用此前确认范围"
    if topic == "roster_review":
        return f"审核阻塞项 {_count(source.get('holds'))} 项"
    if topic == "research_decision":
        return "已核得交接决定" if source.get("decision") == "approved" else "未获交接许可"
    if topic == "checkpoint":
        result = "已登记研究日卡" if source.get("eligible") is True else "日卡未通过准入"
        return f"{result}，输入限制 {_count(source.get('prior_gaps'))} 项"
    if topic == "learning":
        return f"研究材料 {_count(source.get('evidence'))} 份，候选 {_count(source.get('cards'))} 项"
    if topic == "training":
        return (f"训练样本 {_count(source.get('samples'))} 条，"
                f"候选处理记录 {_count(source.get('decisions'))} 条，缺项 {_count(source.get('gaps'))} 项")
    if topic == "task" and role == "evaluation":
        counts = source.get("review") or {}
        return f"盘中可评 {_count(counts.get('slots'))} 条，日频可评 {_count(counts.get('daily'))} 条"
    if segment:
        return (f"已处理 {_count(segment.get('seen'))} 个时格，三路行情齐备 {_count(segment.get('aligned'))} 格，"
                f"可用研究预测 {_count(segment.get('issued'))} 条，"
                f"成熟标签 {_count(segment.get('matured'))} 条")
    if role in ("controller", "communicate"):
        return "以本次启动与停止回执为准，各项任务另记结果"
    return "本次没有可核对的覆盖量，未推定为零"


def public_fields(event):
    """Rebuild all publishable text and the sender from a checked transition."""
    safe = describe(event)
    state, role = event["state"], event["subject"]
    when = instant(event["at"]).astimezone(ET).strftime("%Y-%m-%d %H:%M:%S ET")
    agent = event["kind"] == "agent"
    action = ({"started": "开工", "completed": "完工"}.get(state) if agent else None) or STATES[state]
    title = f"{safe['label']}｜{action}"
    if role == "service" and state == "interrupted":
        title = "工作台服务｜结束未核实"
    # A group receives no decision, symbol, company count, source, report URL
    # or private workflow reason. Never serialize the private report to a sender.
    notice = {
        "started": "本次工作已开始。", "completed": "本次处理已结束。",
        "waiting": "等待后续条件。", "paused": "本次工作已暂停。",
        "failed": "本次执行失败。", "interrupted": "本次未确认正常结束。",
    }[state]
    if role == "service" and event["reason"] in ("ready", "stopped"):
        notice = safe["reason"] + "。"
    if role == "directions" and state == "completed" and event["reason"] == "sent":
        notice = "复核通过的方向已自动交给 Agent 2。"
    return dict(title=title, public_summary=when + " · " + notice, sender=role if agent else "controller")


def _render(event, topic, source, segment):
    reason = describe(event)["reason"]
    state, role = event["state"], event["subject"]
    when = instant(event["at"]).astimezone(ET).strftime("%Y-%m-%d %H:%M:%S ET")
    summary = when + (" · " + reason if reason else "")
    detail = None
    if event["kind"] == "agent" and state != "started":
        duty, scope, handoff = _ROLES[role]
        fact = _fact(event, topic, source, segment)
        summary += " · " + fact
        if state in ("failed", "interrupted"):
            handoff = "请核对这次运行回执，未确认下游接收"
        if state == "paused":
            handoff = "待阻塞项解除后按原流程继续"
        result = STATES[state] + (" · " + reason if reason else "")
        limit = reason or "仅列本次可核实的执行记录，不代表正式放行"
        detail = "\n".join((
            f"工作内容　{duty}", f"来源与覆盖　{scope}。{fact}",
            f"处理结果　{result}", f"限制　{limit}", f"后续　{handoff}",
        ))
    return dict(summary=summary, detail=detail)


def _parts(event, sources, session):
    if event["state"] == "started" or event["kind"] != "agent":
        return None, None
    for topic in _RECEIPTS.get(event["subject"], ()):
        if topic in sources:
            return sources[topic], None
    segment = session.intraday
    if segment and event["subject"] in segment["subjects"]:
        return None, {k: segment[k] for k in ("seen", "aligned", "issued", "matured")}
    return None, None


def publish(book, session):
    """Seal with its producing job, before COMMIT. Never enqueue from a GET."""
    check(book.mode == "local" and book.job and book.notice_floor, "REPORT_CONTEXT")
    sources, events = {}, []
    for seq, topic, ident, version in book.conn.execute(
        "SELECT seq,topic,id,version FROM messages WHERE seq>=? AND job=? ORDER BY seq",
        (book.notice_floor, book.job),
    ):
        if topic == TOPIC:
            events.append((book.read(topic, ident), version))
        else:
            sources[topic] = [seq, version]
    for event, receipt in events:
        source, segment = _parts(event, sources, session)
        role = event["subject"] if event["kind"] == "agent" else "controller"
        route = session.project_bindings.get(role)
        if route and event["state"] != "started" and not _same_opening(
                book, event, route, max(book.at, event["at"], key=instant)):
            # Keep a local record of interruptions, including those from older instances.
            route = None
        body = dict(schema=_FORMAT, id=event["id"], event=receipt, job=_pin(book.job),
                    binding=route, source=source, segment=segment)
        book.send(REPORT, event["id"], dict(body, version=_pin(body)))


def _receipt(book, where, args, at):
    row = book.conn.execute(
        "SELECT job,topic,id,at,body,version FROM messages WHERE " + where, args
    ).fetchone()
    check(row and instant(row[3]) <= instant(at), "REPORT_CUTOFF")
    job, topic, ident, stamp, raw, version = row
    body = decode(raw)
    check(_pin([topic, ident, stamp, body]) == version, "REPORT_SOURCE")
    return job, topic, body, version


def _same_opening(book, event, route, at):
    """Several stages share the controller. Check the actual start, not only the bot."""
    key = transition_id(event["run"], "started")
    try:
        job, _, opening, proof = _receipt(book, "topic=? AND id=?", (TOPIC, key), at)
        owner, _, notice, _ = _receipt(book, "topic=? AND id=?", (REPORT, key), at)
        describe(opening)
        return (opening["id"] == key and opening["state"] == "started"
                and all(opening[k] == event[k] for k in ("run", "kind", "subject"))
                and instant(opening["at"]) <= instant(event["at"])
                and job == owner and notice["id"] == key and notice["event"] == proof
                and notice["binding"] == route)
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def read(book, key, at, *, public=False):
    """Return an approved field projection only. Do not use latest research or selection."""
    if book.mode != "local" or book.job:
        return None
    try:
        job, _, payload, _ = _receipt(book, "topic=? AND id=?", (REPORT, key), at)
        version = payload.pop("version")
        check(set(payload) == {"schema", "id", "job", "event", "binding", "source", "segment"}
              and payload["schema"] == _FORMAT and version == _pin(payload)
              and payload["id"] == key and payload["job"] == _pin(job)
              and (payload["binding"] is None or _PIN.fullmatch(payload["binding"])), "REPORT_VERSION")
        origin, _, event, proof = _receipt(book, "topic=? AND id=?", (TOPIC, key), at)
        check(origin == job and event["id"] == key and proof == payload["event"]
              and instant(event["at"]) <= instant(at), "REPORT_TRANSITION")
        topic, source = None, None
        if payload["source"] is not None:
            seq, pin = payload["source"]
            check(type(seq) is int, "REPORT_SEQUENCE")
            parent, topic, source, stored = _receipt(book, "seq=?", (seq,), at)
            check(parent == job and stored == pin and topic in _RECEIPTS[event["subject"]],
                  "REPORT_JOB")
        segment = payload["segment"]
        if segment is not None:
            check(event["subject"] in ("market", "evaluation", "part2")
                  and set(segment) == {"seen", "aligned", "issued", "matured"}
                  and all(type(n) is int and n >= 0 for n in segment.values())
                  and max(segment["issued"], segment["aligned"]) <= segment["seen"], "REPORT_SEGMENT")
        result = public_fields(event)
        if public and payload["binding"] and event["state"] != "started":
            check(_same_opening(book, event, payload["binding"], at), "REPORT_OPENING")
        if not public:
            result.update(_render(event, topic, source, segment))
        return dict(result, id=key, version=version, binding=payload["binding"])
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        return None
