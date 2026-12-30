"""Local low-frequency provider activity. A reservation is not an invocation."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
import sqlite3
from threading import Thread, current_thread
from time import monotonic

from ..core import decode, instant
from .clock import date_at
from .inputs import utc
from .outcomes import bind
from .subscription import ROLES

# Two five-second UI polls, with a small allowance for the response. A stuck
# worker cannot renew beyond the client check (10s) + invocation (240s) window.
POLL_TTL = timedelta(seconds=12)
MAX_AGE = timedelta(seconds=250)


@dataclass
class _Call:
    root: Path
    request: str
    started: str
    worker: Thread
    since: float
    active: bool = True


@contextmanager
def track(book, runtime, request, entry, clock):
    """Publish a process-only reference for exactly the dynamic extent of _invoke."""
    if runtime is None or "activity_scope" not in request:
        yield
        return
    call = _Call(book.root, bind(request), clock(), current_thread(), monotonic())
    entry.update(invoked_at=call.started, request_ref=call.request)
    runtime["_agent_activity"] = call
    try:
        yield
    finally:
        call.active = False
        if runtime.get("_agent_activity") is call:
            runtime.pop("_agent_activity")


def _message(book, topic, key, at):
    row = book.conn.execute(
        "SELECT job,at,body,version FROM messages WHERE topic=? AND id=? AND at<=?",
        (topic, key, utc(at)),
    ).fetchone()
    if row:
        job, stamp, raw, version = row
        data = decode(raw)
        prefix, field = (
            ("request/", "requested_at") if topic == "model_request" else ("response/", "finished_at")
        )
        if (
            job == prefix + key
            and version == bind([topic, key, stamp, data])
            and utc(data[field]) == stamp
        ):
            return data
        raise ValueError("ACTIVITY_RECEIPT")
    return None


def _activity(book, runtime, role, scope, day, at):
    key = day + "/" + role
    request = _message(book, "model_request", key, at)
    if not (
        request
        and request.get("activity_scope") == scope
        and request.get("role") == role
        and request.get("mode") == "subscription"
        and request.get("production") is False
        and date_at(request["requested_at"]) == day
    ):
        return
    pin = bind(request)
    usage = _message(book, "usage", key, at)
    if usage:
        if usage.get("request_ref") != pin or any(
            usage.get(k) != v for k, v in request.items() if k != "token_status"
        ):
            return
        start, end = usage.get("invoked_at"), usage["finished_at"]
        if not start or not instant(request["requested_at"]) <= instant(start) <= instant(end) <= instant(
            at
        ):
            return
        states = {
            "leads": ("delivered", "已收到检索线索", "原件核查", None),
            "no_evidence": ("waiting", "检索结束，未找到可核材料", "等待新证据", None),
            "failed": ("blocked", "检索未完成", None, "订阅任务失败或取消"),
        }
        if usage.get("status") not in states:
            return
        state, label, wait, reason = states[usage["status"]]
        return dict(
            at=end,
            started_at=start,
            ended_at=end,
            duration_ms=round((instant(end) - instant(start)).total_seconds() * 1000),
            state=state,
            state_label=label,
            input=pin,
            output=bind(usage),
            waiting=wait,
            reason=reason,
        )

    call = runtime.get("_agent_activity")
    if not (
        isinstance(call, _Call)
        and call.root == book.root
        and call.request == pin
        and runtime.get("subscription") is True
        and runtime.get("status") == "working"
        and runtime.get("job") == role
        and instant(request["requested_at"]) <= instant(call.started) <= instant(at)
        and instant(at) < instant(call.started) + MAX_AGE
        and monotonic() - call.since < MAX_AGE.total_seconds()
        and call.worker.is_alive()
        and call.active
    ):
        return
    return dict(
        at=call.started,
        started_at=call.started,
        ended_at=None,
        duration_ms=None,
        state="running",
        state_label="运行中",
        input=pin,
        output=None,
        waiting=None,
        reason=None,
    )


def apply(book, value, runtime):
    """Augment only the current desk, in its existing read transaction."""
    # These bookkeeping fields are for joins only. Keep the existing usage view shape.
    for row in value.get("usage", []):
        if "activity_scope" in row:
            for name in ("activity_scope", "invoked_at", "request_ref"):
                row.pop(name, None)
            if row.get("reason"):
                row["reason"] = "SESSION_FAILED"
    try:
        _augment(book, value, runtime)
    except (ValueError, KeyError, TypeError, OverflowError, AttributeError, sqlite3.Error):
        # Activity is optional. Do not suppress a confirmed forecast or the base flow.
        return


def _augment(book, value, runtime):
    flow = value.get("agent_flow") or {}
    revision = value.get("selection_revision")
    selection = value.get("selection")
    if not selection and revision == "empty":
        from .owner_flow import discovery_settings

        settings = discovery_settings()
    else:
        settings = selection or {}
    if not (
        book.mode == flow.get("mode") == value.get("mode") == "local"
        and flow.get("current") is True
        and not flow.get("run")
        and not value.get("run")
        and settings
        and flow.get("symbol") == settings["symbol"]
        and flow.get("as_of") == value["as_of"]
        and flow.get("day") == value["day"] == date_at(value["as_of"])
        and revision
        and flow.get("selection_revision") == revision == book.selection_revision(value["as_of"])
        and book.read("selection", revision) == selection
    ):
        return
    flow = dict(flow, nodes=[n.copy() for n in flow["nodes"]])
    nodes = {n["id"]: n for n in flow["nodes"]}
    scope = bind(["agent-activity/1", revision, settings])
    events = []
    public = (value.get("owner_flow") or {}).get("public_research") or {}
    public = public.get("refresh") or public
    since = public.get("active_since")
    role = {"running-agent1": "agent1", "running-agent2": "agent2"}.get(public.get("status"))
    if since and role and date_at(since) == flow["day"] and (
        instant(since) <= instant(flow["as_of"]) < instant(since) + MAX_AGE
    ):
        label = "公开新闻与采购检索中" if role == "agent1" else "核对公开目录与承约方"
        nodes[role].update(scope="全局", state="running", state_label=label, at=since,
                           started_at=since, ended_at=None, duration_ms=None, input=public["version"],
                           output=None, waiting=None, reason=None)
        flow["headline"] = nodes[role]["label"] + " · " + label
        events.append(dict(node=role, at=since, state="running", text=flow["headline"],
                           scope="全局", version=public["version"], started_at=since))
        flow["expires_at"] = min(instant(flow["as_of"]) + POLL_TTL, instant(since) + MAX_AGE).isoformat()
    for role in ROLES:
        if role not in nodes or (not selection and role != "agent1"):
            continue
        try:
            item = _activity(book, runtime or {}, role, scope, flow["day"], flow["as_of"])
        except (ValueError, KeyError, TypeError, OverflowError):
            continue
        if not item:
            continue
        node = nodes[role]
        label = node["label"] + " · " + item["state_label"]
        # Keep newer domain receipts, including a resulting draft waiting for review.
        if item["state"] == "running" or not node["at"] or instant(node["at"]) < instant(item["at"]):
            node.update(item)
        elif item["ended_at"] and node.get("output"):
            # A draft created by this very invocation may already be waiting for
            # verification. Preserve the domain state and show its call timings.
            draft = book.read("research_draft", node["output"]) or {}
            if draft.get("origin") == flow["day"] + "/" + role and draft.get("at") == item["ended_at"]:
                for field in ("started_at", "ended_at", "duration_ms"):
                    node[field] = item[field]
        events.append(
            dict(
                node=role,
                at=item["at"],
                text=label,
                state=item["state"],
                scope=flow["symbol"] or "全局",
                version=item["output"] or item["input"],
                started_at=item["started_at"],
                ended_at=item["ended_at"],
                duration_ms=item["duration_ms"],
            )
        )
        if item["state"] == "running":
            flow["headline"] = label
            flow["expires_at"] = min(
                instant(flow["as_of"]) + POLL_TTL, instant(item["started_at"]) + MAX_AGE
            ).isoformat()
    if events:
        flow["events"] = sorted(flow["events"] + events, key=lambda x: instant(x["at"]), reverse=True)[:5]
        first = flow["events"][0]
        flow["updated_at"] = first["at"]
        if not flow["expires_at"] and first in events:
            flow["headline"] = "最近确认 · " + first["text"]
        value["agent_flow"] = flow
