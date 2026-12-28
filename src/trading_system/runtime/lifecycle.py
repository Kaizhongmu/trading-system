"""Durable product lifecycles. No timers, provider credentials or browser side effects."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from uuid import uuid4
import re

from ..core import ET, canonical, check, digest, instant

TOPIC = "notice_transition"
AGENTS = {
    "controller": "总控", "communicate": "Communicate", "agent1": "Agent 1",
    "agent2": "Agent 2", "agent3": "Agent 3", "check": "事件复核",
    "market": "行情适配", "part1": "Part 1", "part2": "Part 2",
    "evaluation": "标签与评估", "learning": "Learning", "training": "Training",
    "review": "模型复核",
}
STAGES = {
    "service": "工作台服务", "calendar": "交易日历", "intake": "资料收件",
    "discovery": "方向研究", "directions": "方向自动交接", "census": "公司普查",
    "profiles": "公司研究", "roster": "名单确认", "night": "夜间增量",
    "originals": "原件核对", "study": "学习研究", "handoff": "研究交接",
    "prepare": "日卡准备", "preopen": "盘前修订", "activate": "日卡激活",
    "intraday": "盘中研究", "close": "盘后复盘", "settle": "日终结算",
    "train": "候选训练", "backup": "日终备份",
    "cohort": "同类估计", "instrument": "个股基线", "card": "日卡计算",
    "day_inputs": "日线输入核对", "fit_check": "基线变动核对", "responses": "事件响应估计",
    "day_review": "日卡复盘", "adjust": "研究参数调整", "transform": "盘中因子转换",
}
STATES = {
    "started": "开始", "completed": "完成", "waiting": "等待",
    "paused": "暂停", "failed": "失败", "interrupted": "中断",
}
REASONS = {
    "ready": "服务已就绪", "stopped": "服务已正常停止",
    "unconfirmed": "上次运行缺少结束回执", "stop": "服务停止，任务未完成",
    "error": "执行异常", "cancelled": "任务已取消", "late": "错过时限",
    "sources": "来源未齐", "evidence": "等待核实材料", "approval": "等待独立复核",
    "owner": "等待本人确认", "directory": "等待公司目录", "profiles": "等待公司资料",
    "settings": "等待市场与板块设置", "prior": "日卡不可用", "prices": "行情不齐",
    "held": "准入条件未满足", "samples": "有效样本不足", "retained": "保留原版",
    "empty": "暂无新候选", "sent": "已交接", "no_issue": "本段没有可用预测",
    "calendar": "休市", "changed": "委托已变更", "no_update": "没有可交付更新",
    "incomplete": "本段记录不完整",
    "copies": "独立备份未核齐", "partial": "部分时格停报",
}
FIELDS = {"id", "run", "at", "kind", "subject", "state", "reason", "channel"}
_CURRENT = ContextVar("scheduled_product_task", default=None)


def _ref(value):
    return digest(canonical(value))


def transition_id(run, state):
    return _ref(["notice/1", run, "start" if state == "started" else "end"])


def describe(event):
    """Regenerate the allowlisted message. Never forward an exception, a symbol or job ID."""
    try:
        check(type(event) is dict and set(event) == FIELDS, "NOTICE_SHAPE")
        kind, subject, state = event["kind"], event["subject"], event["state"]
        check(kind in ("agent", "stage") and state in STATES and event["channel"] in (
            "unavailable", "test", "connected"
        ), "NOTICE_SCOPE")
        check(re.fullmatch("[0-9a-f]{64}", event["run"])
              and event["id"] == transition_id(event["run"], state), "NOTICE_ID")
        label = (AGENTS if kind == "agent" else STAGES)[subject]
        reason = REASONS[event["reason"]] if event["reason"] is not None else None
        stamp = instant(event["at"]).astimezone(ET).strftime("%m/%d %H:%M:%S ET")
        text = f"{stamp} · {label} · {STATES[state]}"
        return dict(label=label, reason=reason, text=text + (" · " + reason if reason else ""))
    except (TypeError, ValueError, KeyError, AttributeError, OverflowError) as exc:
        raise ValueError("NOTICE_INVALID") from exc


class Session:
    """One application lock holder. Only writable product connections opt in."""

    def __init__(self, book, *, clock, sender=None, project_bridge=None):
        from .notification_delivery import start

        check(book.mode == "local" and not book.conn.in_transaction, "NOTICE_MODE")
        self.instance = uuid4().hex
        self.clock = clock
        self.channel = "test" if sender is not None and getattr(sender, "channel", None) == "test" else "unavailable"
        self.ready = False
        self.closed = False
        self.worker = None
        self.intraday = None
        self.degraded = False
        self.project_bindings = {}
        if project_bridge is not None:
            try:
                from .project_delivery import binding

                project_bridge = (project_bridge, self.instance)
                self.project_bindings = {
                    role: pin for role in AGENTS if (pin := binding(project_bridge, role))
                }
            except Exception:
                self.degraded = True
        self.root = book.root
        book.notices = self
        self._recover(book)
        try:
            self.worker = start(book, sender=sender if self.channel == "test" else None, clock=clock,
                                project_bridge=project_bridge if self.project_bindings else None)
        except Exception:
            self.degraded = True

    def _recover(self, book):
        # Called only under the exclusive application lock. A gap in heartbeat,
        # a late poll or a failed HTTP request can never prove a shutdown.
        try:
            prior = []
            for ident, event, _ in book.rows(TOPIC, self.clock()):
                if event.get("state") != "started" or ident != event.get("id"):
                    continue
                describe(event)
                if not book.read(TOPIC, transition_id(event["run"], "interrupted")):
                    prior.append(event)
            for event in prior:
                self.put(book, event["run"], event["subject"], "interrupted", "unconfirmed",
                         channel=event["channel"])
        except Exception:
            self.degraded = True

    def put(self, book, run, subject, state, reason=None, *, channel=None, occurred=None):
        """Append in the owning transaction or take a short standalone journal turn."""
        if self.closed or book.mode != "local" or book.root != self.root:
            return False
        try:
            at = occurred or self.clock()
            key = transition_id(run, state)
            row = dict(id=key, run=run, at=at, subject=subject,
                       kind="agent" if subject in AGENTS else "stage",
                       state=state, reason=reason, channel=channel or self.channel)
            describe(row)
            if book.read(TOPIC, key):
                return False

            def write():
                if not book.read(TOPIC, key):
                    book.send(TOPIC, key, row)
                    book.notice_pending = True

            if book.job:
                write()
                task = _CURRENT.get()
                if task and task.book is book and state == "started":
                    task.started[run] = (subject, at)
            elif not book.conn.in_transaction:
                book.once("notice/" + key, at, write)
            else:
                return False
            return True
        except Exception:
            # No exception text, raw payload or subscriber identity in the outbox.
            self.degraded = True
            return False

    def finalize(self, book):
        try:
            from .project_report import publish

            publish(book, self)
        except Exception:
            self.degraded = True

    def wake(self):
        if self.worker is not None:
            try:
                self.worker.wake()
            except Exception:
                self.degraded = True

    def on_ready(self, book):
        if not self.ready and not self.closed:
            self.ready = True
            for name in ("service", "controller", "communicate"):
                self.put(book, self.key(name, "instance"), name, "started",
                         "ready" if name == "service" else None)

    def close(self, book, *, orderly):
        if self.closed:
            return
        try:
            if self.intraday:
                end_session(book, "paused" if orderly else "interrupted", "stop" if orderly else "unconfirmed")
            if self.ready:
                for name in ("communicate", "controller", "service"):
                    self.put(book, self.key(name, "instance"), name,
                             "completed" if orderly else "interrupted",
                             ("stopped" if name == "service" else None) if orderly else "unconfirmed")
        finally:
            self.closed = True
            if self.worker is not None:
                try:
                    self.worker.close()
                except Exception:
                    self.degraded = True

    def key(self, subject, scope):
        return _ref(["product-run/1", self.instance, subject, scope])


def attached(book):
    session = getattr(book, "notices", None)
    if isinstance(session, Session) and book.mode == "local" and not session.closed:
        return session


def committed(book):
    if getattr(book, "notice_pending", False) is True:
        book.notice_pending = False
        session = attached(book)
        if session:
            session.wake()


def emit(book, subject, scope, state, reason=None):
    session = attached(book)
    if session:
        return session.put(book, session.key(subject, scope), subject, state, reason)
    return False


@contextmanager
def span(book, subject, scope):
    """A returning call can still be waiting or paused; the caller knows its business outcome."""
    outcome = ["completed", None]

    def result(state, reason=None):
        outcome[:] = [state, reason]

    emit(book, subject, scope, "started")
    try:
        yield result
    except BaseException:
        emit(book, subject, scope, "failed", "error")
        raise
    else:
        emit(book, subject, scope, *outcome)


def _segment_outcome(current, subject):
    if subject == "market":
        if not current["aligned"]:
            return "waiting", "prices"
        return "completed", "partial" if current["aligned"] < current["seen"] else None
    if subject == "evaluation":
        return ("completed", None) if current["matured"] else ("waiting", "samples")
    if subject == "transform":
        if not current["transformed"]:
            return "paused", "held"
        return "completed", "partial" if current["transformed"] < current["seen"] else None
    if not current["issued"]:
        return "paused", "no_issue"
    return "completed", "partial" if current["issued"] < current["seen"] else None


def end_session(book, state=None, reason=None):
    session = attached(book)
    if session and session.intraday:
        current = session.intraday
        for subject in reversed(current["subjects"]):
            outcome = (state, reason) if state else _segment_outcome(current, subject)
            emit(book, subject, current["scope"], *outcome)
        session.intraday = None


_STAGE = {
    "calendar": "calendar", "intake": "intake", "agent3": "night",
    "prepare": "prepare", "activate": "activate", "review": "close", "end": "settle",
}


def _outcome(result, intake):
    status = result.get("status")
    if status == "WAITING_OWNER":
        return "waiting", "owner"
    if status == "ROSTER_SETTINGS_REQUIRED":
        return "waiting", "settings"
    if status == "AGENT3_BLOCKED":
        return "paused", "held"
    if status == "AGENT3_REVIEWED":
        return "completed", "sent"
    if status in ("NO_PRIOR", "NO_V1", "NO_V1_BASELINE"):
        return "paused", "prior"
    if result["task"] == "intake" and (not isinstance(intake, dict) or intake.get("gaps")):
        return "waiting", "sources"
    return "completed", None


class _Task:
    """Observe the job already running. The scheduler remains the only clock owner."""

    def __init__(self, book, task):
        self.book = book
        self.task = task
        self.stage = "preopen" if task.name == "prepare" and task.part == "v2" else _STAGE.get(task.name)
        self.started = {}
        self.legs = {}
        self.received = False
        self.matured = 0
        self.aligned = self.issued = self.transformed = False
        current = attached(book).intraday
        self.scope = current["scope"] if current else [task.target, task.key]

    def commit(self, result, intake=None):
        # Called in Book.once after the business receipt, never from a view or a timer.
        self.received = True
        if self.stage:
            emit(self.book, self.stage, self.task.key, *_outcome(result, intake))
        if self.task.name in ("slot", "settle"):
            count = result.get("matured")
            self.matured = count if type(count) is int else 0
        if self.legs:
            session = attached(self.book)
            for subject, at in self.legs.items():
                session.put(self.book, session.key(subject, self.scope), subject, "started", occurred=at)

    def failed(self):
        # Nested notifications rolled back with their job. Keep evidence of calls
        # that really began, without reporting an uncommitted success.
        session = attached(self.book)
        for subject, at in self.legs.items():
            self.started[session.key(subject, self.scope)] = (subject, at)
        for run, (subject, at) in self.started.items():
            session.put(self.book, run, subject, "started", occurred=at)
            session.put(self.book, run, subject, "failed", "error")
        if self.stage:
            emit(self.book, self.stage, self.task.key, "failed", "error")


@contextmanager
def task_run(engine, task, at, late):
    book = engine.b
    session = attached(book)
    if not session or late or instant(at).astimezone(ET).date() != task.when.date():
        yield None
        return
    if session.intraday and session.intraday["day"] != task.when.date().isoformat():
        end_session(book, "interrupted", "incomplete")
    if task.name == "review" and session.intraday:
        # A review cannot certify that final settlement succeeded.
        end_session(book, "interrupted", "incomplete")
    if task.name == "settle" and not session.intraday:
        yield None
        return
    item = _Task(book, task)
    if item.stage:
        emit(book, item.stage, task.key, "started")
    token = _CURRENT.set(item)
    try:
        yield item
    except BaseException:
        item.failed()
        if task.name in ("slot", "settle"):
            end_session(book, "failed", "error")
        raise
    else:
        if task.name == "slot" and item.received and (session.intraday or item.legs):
            if not session.intraday:
                session.intraday = dict(day=task.target, scope=item.scope, subjects=[],
                                        seen=0, matured=0, issued=0, aligned=0, transformed=0)
            current = session.intraday
            current["subjects"].extend(item.legs)
            current["seen"] += 1
            current["issued"] += int(item.issued)
            current["aligned"] += int(item.aligned)
            current["transformed"] += int(item.transformed)
            current["matured"] += item.matured
        if task.name == "settle" and item.received and session.intraday:
            session.intraday["matured"] += item.matured
            close = engine.dates[task.target].get("close_at")
            if close and task.when >= instant(close):
                end_session(book)
    finally:
        _CURRENT.reset(token)


def leg(subject):
    """Remember first actual entry. Write only after the timing-sensitive issue decision."""
    task = _CURRENT.get()
    if task is None or task.task.name != "slot":
        return
    session = attached(task.book)
    if subject in task.legs or session.intraday and subject in session.intraday["subjects"]:
        return
    try:
        task.legs[subject] = session.clock()
    except Exception:
        session.degraded = True


def slot_result(features, prediction):
    task = _CURRENT.get()
    if task is not None and task.task.name == "slot":
        task.issued = prediction.get("mean_bps") is not None
        task.transformed = bool(features.get("raw")) and not features.get("gaps")
        feeds = (features.get("quality") or {}).get("feeds") or {}
        task.aligned = all((feeds.get(key) or {}).get("bars", 0) for key in ("market", "sector", "symbol"))


@contextmanager
def activity(subject, *, part=None):
    """Only scheduled product work participates. Preview, ad-hoc fits and replay do not."""
    item = _CURRENT.get()
    if item is None:
        yield lambda *_: None
        return
    scope = item.task.key if part is None else [item.task.key, part]
    with span(item.book, subject, scope) as outcome:
        yield outcome
