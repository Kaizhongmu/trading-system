"""Read-only, cursor-bound product receipts. No file access, timers or inferred execution."""
from __future__ import annotations

import re

from ..core import ET, decode, instant
from .book import ticker
from .clock import date_at, et
from .engine import Engine
from .inputs import utc
from .outcomes import bind
from .signal_kernel import verified

ROLES = {
    "agent1": ("Agent 1", "新闻核查与趋势", "Skill 1 · Skill 2"),
    "agent2": ("Agent 2", "公司研究与评分", "Skill 3"),
    "agent3": ("Agent 3", "每日增量与事件库", None),
    "check": ("事件复核", "独立核对事件与投票", None),
    "part1": ("Part 1", "同类先验、个股基线与日卡", None),
    "market": ("行情适配", "核对三路已闭分钟柱", None),
    "part2": ("Part 2", "分钟特征与六分钟预测", None),
    "evaluation": ("标签与评估", "到期配对与盘后评估", None),
    "learning": ("Learning", "提出候选因子", None),
    "training": ("Training", "同样本训练与比较", None),
    "review": ("独立 Review", "核验候选与生效授权", None),
    "controller": ("总控", "交易日历、派发与恢复", None),
    "communicate": ("Communicate", "交接、版本与持久化", None),
}
STATES = dict(
    unobserved="未观察",
    waiting="等待输入",
    queued="已排队",
    review="等待审核",
    delivered="已交接",
    blocked="停报或阻塞",
    closed="休市",
    scheduled="未到时间",
    design="设计依赖",
    missing="无回执",
)
LINKS = (
    "agent1 agent2",
    "agent2 agent3",
    "agent3 check",
    "check part1",
    "market part2",
    "part1 part2",
    "part2 evaluation",
    "evaluation learning",
    "learning training",
    "training review",
    "review part1",
    "review part2",
)
DESIGN = (
    "controller agent3",
    "controller part1",
    "controller training",
    "communicate agent1",
    "communicate agent3",
    "communicate part1",
    "communicate part2",
    "communicate review",
)


def _pin(value):
    return value if isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) else None


def _reason(codes):
    for key, text in (
        ("HALT", "停牌或交易中断"),
        ("INACTIVE", "标的交易资格受限"),
        ("PERMISSION", "行情权限不足"),
        ("LATE", "行情或任务迟到"),
        ("MISSING_OR_DUPLICATE_MINUTE", "缺柱或分钟重复"),
        ("NO_MINUTES", "缺少分钟行情"),
        ("NO_USABLE_PRIOR", "没有可用日卡"),
        ("HOLD", "保护性停报"),
    ):
        if any(key in code for code in codes if isinstance(code, str)):
            return text
    return "未满足签发条件"


class _Flow:
    def __init__(self, book, value):
        self.book, self.value = book, value
        self.day, self.at = value["day"], value["as_of"]
        self.settings = value.get("selection") or {}
        try:
            self.symbol = ticker(self.settings.get("symbol"))
        except ValueError:
            self.symbol = None
        self.stamps = {}
        self.events = []
        self.nodes = {}
        for key, (label, role, skill) in ROLES.items():
            scope = "全局" if key in ("controller", "communicate") or not self.symbol else self.symbol
            self.nodes[key] = dict(
                id=key,
                label=label,
                role=role,
                skill=skill,
                scope=scope,
                started_at=None,
                ended_at=None,
                duration_ms=None,
            )
            self.set(key, "unobserved")
        self.edges = {}
        for edge in LINKS + DESIGN:
            self.link(*edge.split(), state="design" if edge in DESIGN else "missing")

    def set(self, key, state, at=None, output=None, text=None, *, source=None, waiting=None, reason=None):
        node = self.nodes[key]
        if at:
            at = instant(at).astimezone(ET).isoformat()
            if instant(at) > instant(self.at):
                return
        node.update(
            state=state,
            state_label=STATES[state],
            at=at,
            input=_pin(source),
            output=_pin(output),
            waiting=waiting,
            reason=reason,
        )
        if at and text:
            self.events.append(
                dict(
                    node=key,
                    at=at,
                    text=node["label"] + " · " + text,
                    state=state,
                    scope=node["scope"],
                    version=_pin(output),
                )
            )

    def link(self, start, end, at=None, version=None, review=None, state="delivered"):
        if state == "delivered" and (not _pin(version) or not at or instant(at) > instant(self.at)):
            return
        self.edges[start, end] = {
            "from": start,
            "to": end,
            "at": at,
            "version": _pin(version),
            "review": review,
            "state": state,
            "state_label": STATES[state],
        }

    def read(self, topic, key, *, job=None, through=None):
        """The clock on the journal, not merely the declared clock in the payload."""
        if not key:
            return {}
        row = self.book.conn.execute(
            "SELECT job,at,body,version FROM messages WHERE topic=? AND id=? AND at<=?",
            (topic, key, min(utc(self.at), utc(through or self.at))),
        ).fetchone()
        if not row or job is not None and row[0] != job:
            return {}
        data = decode(row[2])
        if bind([topic, key, row[1], data]) != row[3]:
            return {}
        if data.get("at") and instant(data["at"]) > instant(row[1]):
            return {}
        self.stamps[topic, key] = instant(row[1]).astimezone(ET).isoformat()
        return data

    def decision(self, item):
        """A final event vote and independent decision must bind the same delivery."""
        key = item["draft"]
        at = item["at"]
        packet = item.get("packet")
        d = self.read("research_delivery", key, job="research/review/" + str(packet), through=at)
        # The packet index excludes its issue clock. Decisions pin the entire dated packet.
        p = next(
            (
                row
                for _, row, _ in self.book.rows(
                    "research_packet", at, after=item["created"], descending=True
                )
                if row.get("draft") == key and bind(row) == packet
            ),
            {},
        )
        a = self.read("research_decision", packet, job="research/review/" + str(packet), through=at)
        if not (
            packet
            and bind(p) == packet == d.get("packet") == a.get("packet")
            and p.get("draft") == d.get("draft") == key
            and p.get("symbol") == self.symbol
            and p.get("kind") == d.get("kind") == "event"
            and p.get("role") == "agent3"
            and p.get("mode") == a.get("mode") == self.book.mode
            and d.get("at") == a.get("at") == at
            and a.get("reviewer")
            and a["reviewer"].casefold()
            not in {
                p.get("by", "").casefold(),
                *(v["judge"].casefold() for v in p["job"].get("ballots", [])),
            }
            and instant(p["at"]) <= instant(a["reviewed_at"]) <= instant(at)
            and _pin(a.get("receipt"))
            and a["receipt"] == d.get("receipt")
        ):
            return None
        if a["decision"] == "rejected" and d["status"] == "rejected":
            return "blocked", p["at"]
        if (
            a["decision"] == "approved"
            and p["stage"] == "poll"
            and d["status"] == "delivered"
            and _pin(d.get("subject"))
            and d["subject"] == item.get("subject")
            and p["job"].get("symbol") == self.symbol
        ):
            poll = self.read("research_poll", key, through=p["at"])
            votes = p["job"].get("ballots", [])
            if not (
                poll
                and bind(poll) == p.get("poll")
                and len(votes) == 3
                and all(v.get("poll") == p["poll"] and v.get("independent") is True for v in votes)
            ):
                return
            # The role output is a separate input, linked to the final dated approval.
            for (raw,) in self.book.conn.execute(
                "SELECT data FROM inputs WHERE kind='news' AND ready=?", (utc(at),)
            ):
                record = decode(raw).get("record", {})
                if record.get("packet_ref") == packet and bind(record) == d["subject"]:
                    return "delivered", p["at"]

    def research(self, research, card, when):
        # Only the specific event whose reviewed assessment was consumed can light both edges.
        symbol = self.symbol
        events = {e["assessment_ref"]: e for e in research.get("events", []) if symbol in e["symbols"]}
        firm = next((r for r in research.get("companies", []) if r.get("symbol") == symbol), {})
        trends = {r["ref"] for r in research.get("trends", []) if r.get("assessed")}
        if trends:
            self.set("agent1", "delivered", when, sorted(trends)[0], "趋势已登记")
        if _pin(firm.get("score_version")) and firm.get("rank") is not None:
            self.set(
                "agent2",
                "delivered",
                when,
                firm["score_version"],
                "评分已登记",
                source=firm.get("source_version"),
            )
        items = (self.value.get("briefs") or {}).get("rows", [])
        scoped = []
        for item in items:
            if item.get("symbol") != symbol or item.get("role") not in ("agent2", "agent3"):
                continue
            if item.get("kind") not in ("company", "event") or item.get("status") == "superseded":
                continue
            if instant(item["at"]) > instant(self.at):
                continue
            subject = item.get("subject")
            if date_at(item["at"]) != self.day and not (
                subject and (subject in events or subject == firm.get("source_version"))
            ):
                continue
            draft = self.read("research_draft", item.get("draft"), through=item["at"])
            if (
                not draft
                or bind(draft) != item["draft"]
                or draft.get("symbol") != symbol
                or draft.get("mode") != self.book.mode
                or draft.get("proposal", {}).get("symbol") != symbol
            ):
                continue
            context = draft.get("context") or {}
            if context.get("scope") and context["scope"] != Engine.research_scope(self.settings):
                continue
            if item["role"] == "agent2":
                for direction in context.get("directions", []):
                    if direction in trends and item.get("subject") == firm.get("source_version"):
                        self.link("agent1", "agent2", draft["at"], direction)
                continue
            if item["kind"] == "event":
                scoped.append((item, context))
        if not scoped:
            self.set("agent3", "waiting", waiting="等待事件输入或复核回执")
            return
        item, context = max(scoped, key=lambda pair: instant(pair[0]["at"]))
        at = item["at"]
        subject = item.get("subject")
        packet = item.get("packet") or item.get("draft")
        if context.get("company") and context["company"] == firm.get("source_version"):
            self.link("agent2", "agent3", item["created"], context["company"])
        status = item["status"]
        if status in ("awaiting_review", "awaiting_blind_votes"):
            wait = "等待独立投票" if status == "awaiting_blind_votes" else "等待独立复核"
            self.set("agent3", "review", at, packet, wait, waiting=wait)
            self.set("check", "review", at, source=packet, waiting=wait)
            return
        if status not in ("delivered", "rejected"):
            state = {"pending": "queued", "awaiting_source": "waiting"}.get(status, "blocked")
            self.set(
                "agent3",
                state,
                at,
                packet,
                STATES[state],
                waiting="等待原件" if state != "blocked" else None,
                reason="事件原件或版本不可用" if state == "blocked" else None,
            )
            return
        evidence = self.decision(item)
        if not evidence:
            self.set("check", "blocked", reason="缺少匹配的独立审核回执")
            self.set("agent3", "waiting", waiting="等待事件复核凭据")
            return
        state, issued = evidence
        self.set("agent3", "delivered", issued, packet, "事件已送核", source=context.get("company"))
        self.link("agent3", "check", at, packet, "复核通过" if state == "delivered" else "复核退回")
        if state == "blocked":
            self.set("check", "blocked", at, packet, "复核退回", reason="独立复核退回")
            return
        self.set("check", "delivered", at, subject, "复核通过", source=packet)
        event = events.get(subject)
        if not event or not card or instant(at) > instant(card["at"]):
            return
        for impact in card.get("events", {}).get("impacts", []):
            if impact.get("event_id") == event["event_id"] and impact.get("version") == bind(event):
                self.link("check", "part1", when, bind(event), "已核事件已入日卡")
                self.nodes["part1"]["input"] = bind(event)
                break

    def prior(self):
        daily = self.read("daily", self.day)
        if daily and (daily.get("settings") != self.settings or daily.get("symbol") != self.symbol):
            self.set("part1", "waiting", waiting="选股已变更，等待下次准备")
            return {}
        lock = daily.get("checkpoint")
        for key, cp, _ in self.book.rows("checkpoint", self.at, descending=True, limit=12):
            if cp.get("settings") != self.settings or cp.get("target") != self.day or lock and cp != lock:
                continue
            if not self.read("checkpoint", key, job=key):
                break
            r = self.read("research", cp.get("research"))
            a = self.read("agent3_review", key, job=key)
            card = self.read("prior", cp.get("card"))
            if not (
                r
                and bind(r) == cp.get("research") == a.get("research")
                and r.get("review")
                and r["review"] == a.get("review")
                and r.get("symbol") == self.symbol
                and r.get("selection_ref") == bind(self.settings)
                and r.get("target") == a.get("target") == self.day
                and card
                and bind(card) == cp.get("card")
                and card.get("research_version") == r.get("version")
                and card.get("version") == bind({k: v for k, v in card.items() if k != "version"})
                and card.get("symbol") == self.symbol
                and card.get("target") == self.day
            ):
                self.set("part1", "blocked", reason="先验交接回执不完整")
                return {}
            when = self.stamps["checkpoint", key]
            if (
                not (a["review"].get("allow_prior") and cp.get("eligible"))
                or daily
                and not self.value.get("activated")
            ):
                self.set(
                    "part1",
                    "blocked",
                    when,
                    cp["card"],
                    "未启用日卡",
                    reason=_reason(self.value.get("day_gaps", [])),
                )
                self.research(r, {}, when)
                return {}
            self.set("part1", "delivered", when, card["version"], "日卡已登记", source=cp["research"])
            self.research(r, card, when)
            return card
        self.research({}, {}, None)
        self.set("part1", "waiting", waiting="等待日卡准备回执")
        return {}

    def intraday(self, card):
        slot = self.value.get("slot_status") or {}
        status = slot.get("state")
        if (
            slot.get("symbol") != self.symbol
            or slot.get("day") != self.day
            or (self.value.get("active_settings") and self.value["active_settings"] != self.settings)
        ):
            self.set("part2", "waiting", waiting="等待当前标的日卡")
            return
        if status in ("CLOSED", "BEFORE", "FIRST_SLOT", "DAILY_ONLY"):
            for key in ("market", "part2"):
                self.set(
                    key,
                    "closed" if status == "CLOSED" else "scheduled",
                    waiting={
                        "CLOSED": "非交易日",
                        "BEFORE": "等待开盘",
                        "FIRST_SLOT": "等待首格闭合",
                        "DAILY_ONLY": "仅日频回放",
                    }[status],
                )
            return
        live = self.value.get("live") or {}
        row = self.read("slot", self.day + "/" + str(slot.get("slot")))
        if not (
            row
            and row.get("selection") == bind(self.settings)
            and row.get("symbol") == live.get("symbol") == self.symbol
            and row.get("day") == live.get("day") == self.day
            and row.get("slot") == live.get("slot")
            and row.get("at") == live.get("at")
        ):
            if slot.get("closing") and instant(self.at) >= instant(slot["closing"]):
                self.set("part2", "closed", waiting="已收盘")
                self.set("market", "closed", waiting="已收盘")
            elif status in ("MISSED", "FAULT", "NO_RECEIPT") and self.value.get("active_settings"):
                self.set(
                    "part2",
                    "blocked",
                    reason={"MISSED": "已错过时格", "FAULT": "计算失败", "NO_RECEIPT": "应发时格无回执"}[status],
                )
            elif status == "NO_RECEIPT":
                self.set("part2", "waiting", waiting="尚未收到当日准备回执")
            elif status == "PROCESSING":
                self.set("part2", "waiting", waiting="等待时格回执")
            return
        p = live["prediction"]
        when = row["at"]
        if p.get("mean_bps") is not None and not card:
            self.set("part2", "unobserved", reason="缺少日卡交接证据")
            return
        if p.get("mean_bps") is None:
            reason = _reason(p.get("gaps", []))
            if any(x in reason for x in ("分钟", "停牌", "行情", "缺柱")):
                self.set("market", "blocked", when, reason=reason)
            if row["prediction"].get("mean_bps") is None:
                self.set("part2", "blocked", when, bind(row["prediction"]), "已停报", reason=reason)
            else:
                self.set("part2", "blocked", reason=reason)
            return
        if p.get("expires_at") and instant(p["expires_at"]) <= instant(self.at):
            self.set(
                "part2",
                "closed"
                if slot.get("closing") and instant(slot["closing"]) <= instant(self.at)
                else "waiting",
                waiting="上次结果已过期",
            )
            return
        f = row["features"]
        feeds = f.get("quality", {}).get("feeds", {})
        if not (
            verified(f)
            and verified(row["prediction"])
            and p.get("card_version") == card.get("version") == f.get("card_version")
            and f.get("card_digest") == bind(card)
            and p.get("features_digest") == f.get("digest")
            and p.get("digest") == row["prediction"].get("digest")
            and _pin(p.get("digest"))
            and all(
                feeds.get(k, {}).get("bars", 0) > 0
                and instant(feeds[k]["end"]) == instant(row["end"])
                and instant(feeds[k]["available_at"]) <= instant(row["input_cutoff"])
                for k in ("symbol", "market", "sector")
            )
        ):
            self.set("part2", "blocked", reason="日卡或分钟版本未核实")
            return
        self.set("market", "delivered", when, f["digest"], "三路闭柱已交接")
        self.link("market", "part2", when, f["digest"])
        self.link("part1", "part2", when, card["version"])
        self.set("part2", "delivered", when, p["digest"], "已登记六分钟研究预测", source=card["version"])

    def later(self):
        if self.value.get("active_settings") == self.settings:
            # A label references an earlier slot, never the fresh prediction alongside it.
            pair = next(
                self.book.rows(
                    "slot",
                    self.at,
                    after=et(self.day, "00:00").isoformat(),
                    descending=True,
                    labeled=True,
                    limit=1,
                ),
                None,
            )
            if pair:
                key, row, y = pair
                p = row["prediction"]
                if (
                    y
                    and verified(p)
                    and row.get("selection") == bind(self.settings)
                    and row.get("symbol") == self.symbol
                    and row.get("day") == self.day
                    and key == self.day + "/" + str(row["slot"])
                    and p.get("mean_bps") is not None
                    and instant(p["horizon_end"]) == instant(y["end"])
                    and instant(y["end"]) <= instant(y["available_at"]) <= instant(self.at)
                ):
                    self.set(
                        "evaluation",
                        "delivered",
                        y["available_at"],
                        bind(y),
                        f"六分钟标签已成熟 · {instant(row['end']).astimezone(ET):%H:%M}"
                        f"–{instant(y['end']).astimezone(ET):%H:%M}",
                        source=p["digest"],
                    )
                    self.link("part2", "evaluation", y["available_at"], p["digest"])
            elif self.nodes["part2"]["state"] == "delivered":
                self.set("evaluation", "waiting", waiting="等待六分钟标签成熟")
            review = self.read("review", self.day)
            if (
                review.get("mode") == self.book.mode
                and review.get("first") == review.get("last") == self.day
            ):
                self.set(
                    "evaluation", "delivered", self.stamps["review", self.day], bind(review), "盘后评估已登记"
                )
        for key, t, _ in self.book.rows("training", self.at, descending=True, limit=8):
            if t.get("target") != self.day and date_at(t["at"]) != self.day:
                continue
            cp = self.read("checkpoint", key, job=key)
            learning = self.read("learning", key, job=key)
            if (
                not cp
                or cp.get("settings") != self.settings
                or not learning
                or not self.read("training", key, job=key)
            ):
                continue
            model = self.read("model", cp.get("model"))
            if not (
                model
                and bind(model) == cp["model"]
                and model.get("version") == t.get("model_version")
                and model.get("candidate_decisions", []) == t.get("decisions", [])
                and learning.get("target") == t["target"] == cp.get("target")
                and learning.get("at") == t["at"] == cp.get("at")
            ):
                continue
            at = self.stamps["training", key]
            self.set(
                "learning",
                "delivered",
                at,
                bind(learning),
                "已提出候选" if learning.get("cards") else "本轮无新候选",
                source=learning.get("prior"),
            )
            self.link("learning", "training", at, bind(learning))
            decisions = t.get("decisions", [])
            pending = any(r.get("status") == "PENDING" for r in decisions)
            rejected = any(r.get("status") == "REJECTED" for r in decisions)
            action = "候选待验" if pending else "候选未通过" if rejected else "训练结果已登记"
            self.set(
                "training",
                "delivered",
                at,
                t["model_version"],
                action,
                source=bind(learning),
                reason="预热样本不足"
                if any("S31_S34_WARMUP" in r.get("reasons", []) for r in decisions)
                else None,
            )
            if decisions:
                self.set("review", "waiting", waiting="等待可验样本" if pending else "等待独立审核回执")
            break

    def discovery(self):
        """Project actual broad desk receipts, independent of the chart's cursor."""
        owner = self.value.get("owner_flow") or {}
        if not owner or self.book.mode == "replay" or date_at(self.at) != self.day:
            return

        def edition(topic, key):
            record = self.read(topic, key)
            if record and record.get("version") == key == bind(
                [topic, {k: v for k, v in record.items() if k != "version"}]
            ):
                return record
            return {}

        def event(role, state, when, version, message):
            if date_at(when) != self.day:
                return
            latest = self.nodes[role].get("at")
            if not latest or instant(when) >= instant(latest):
                self.nodes[role]["scope"] = "全局"
                self.set(role, state, when, version, message,
                         waiting=message if state in ("review", "waiting") else None)

        research = owner.get("public_research") or {}
        research = research.get("refresh") or research
        state = edition("public_cycle", research.get("version"))
        if state and state["status"] == research["status"] and date_at(state["at"]) == self.day:
            handoff = edition("direction_handoff", state.get("handoff"))
            check_row = edition("public_source_check", handoff.get("review"))
            used = edition("public_consumed", state.get("consumed"))
            if (handoff and handoff.get("actor") == "communicate"
                    and handoff.get("batch") == check_row.get("batch") == state["batch"]
                    and handoff.get("proposal") == check_row.get("proposal") == state.get("proposal")
                    and check_row.get("passed") is True):
                event("agent1", "delivered", handoff["at"], handoff["version"], "公开需求依据已核，方向自动交接")
                if (used and used.get("actor") == "agent2" and used.get("handoff") == handoff["version"]
                        and used.get("proposal") == handoff["proposal"]
                        and used.get("census") == state.get("census") and state["status"] == "ready"):
                    self.link("agent1", "agent2", used["at"], handoff["version"])
                    count, pending = research.get("matched"), research.get("pending_count")
                    detail = (f"已核同版目录，可选 {count} 家，关系待核 {pending} 家（可重叠）"
                              if count is not None and pending is not None else "已核同版目录，匹配资格待查")
                    event("agent2", "delivered", used["at"], used["census"], detail)
                elif state.get("checked") and state["status"] == "blocked":
                    checked = edition("public_news_checked", state["checked"])
                    if (checked.get("actor") == "agent2" and checked.get("handoff") == handoff["version"]
                            and checked.get("proposal") == handoff["proposal"] and checked.get("news_review")
                            and instant(handoff["at"]) <= instant(checked["at"]) <= instant(state["at"])):
                        # The lookup consumed this proposal even when no companies qualified.
                        self.link("agent1", "agent2", checked["at"], handoff["version"])
            if state["status"] == "blocked":
                event("agent2" if handoff else "agent1", "blocked", state["at"],
                      state["version"], state["reason"])

        night = owner.get("last_night") or {}
        if (night.get("status") == "ROSTER_SETTINGS_REQUIRED"
                and night.get("roster") == owner.get("roster")
                and self.read("roster_night", night["cutoff"]) == night):
            event("agent3", "waiting", night["at"], night["roster"], "名单已冻结，等待单股与市场、板块基准")
        for item in owner.get("pending", ()):
            if item.get("packet") and date_at(item["at"]) == self.day:
                event("agent1", "review", item["at"], item["packet"], "趋势稿已送独立复核")
                break
        if owner["status"] in ("expired", "withdrawn"):
            return
        proposal = edition("direction_proposal", owner.get("proposal"))
        if not proposal:
            return
        key = proposal["version"]
        notice = self.read("desk_notice", key)
        if notice.get("subject") != key or notice.get("channel") != "desk":
            return
        automatic = owner.get("automatic") is True
        choice = edition("direction_handoff" if automatic else "direction_choice", owner.get("choice"))
        if choice.get("proposal") != key:
            event("agent1", "waiting", notice["at"], key, "方向等待复核与版本核对")
            return
        if automatic:
            receipt = self.read("desk_notice", choice["version"])
            if (choice.get("actor") != "communicate" or owner.get("handoff") != choice["version"]
                    or receipt.get("subject") != choice["version"] or receipt.get("channel") != "desk"
                    or receipt.get("status") != "handed-to-agent2"):
                return
            event("agent1", "delivered", choice["at"], choice["version"], "方向复核通过，已自动交给 Agent 2")
        census = edition("company_census", owner.get("census"))
        if census.get("choice") != choice["version"]:
            return
        when = census["at"]
        if date_at(when) == self.day:
            self.link("agent1", "agent2", when, choice["version"])
        waiting = owner["status"] != "tracking"
        message = {
            "awaiting-directory": "等待完整目录及逐项核对",
            "awaiting-profiles": "等待公司证据与复核",
            "awaiting-company-selection": "已通知，等本人选择公司",
        }.get(owner["status"], "公司页已交付")
        event("agent2", "waiting" if waiting else "delivered", when, census["version"], message)
        if (not waiting and night.get("status") != "ROSTER_SETTINGS_REQUIRED"
                and night.get("roster") == owner.get("roster")
                and self.symbol in night.get("symbols", ()) and date_at(night["at"]) == self.day
                and self.read("roster_night", night["cutoff"]) == night):
            self.link("agent2", "agent3", night["at"], night["roster"])

    def result(self, current):
        v = self.value
        events = sorted(self.events[::-1], key=lambda e: instant(e["at"]), reverse=True)[:5]
        last = events[0] if events else {}
        if last:
            self.set("communicate", "delivered", last["at"], last["version"])
        status = self.nodes["part2"]
        headline = "最近确认 · " + last["text"] if last else "未观察到交接"
        if status["state"] in ("blocked", "closed") and (
            not last or status["at"] and instant(status["at"]) >= instant(last["at"])
        ):
            headline = "Part 2 · " + (status["reason"] or status["state_label"])
        if not last and self.nodes["agent3"]["state"] == "waiting" and status["state"] == "waiting":
            headline = "Agent 3 · 等待事件输入"
        if self.nodes["agent3"]["state"] == "review":
            headline = "Agent 3 · " + self.nodes["agent3"]["waiting"]
        if self.edges["check", "part1"]["state"] == "delivered":
            hint = "Agent 3 → 独立复核 → Part 1"
        elif self.edges["agent3", "check"]["state"] == "delivered":
            hint = "Agent 3 → " + self.edges["agent3", "check"]["review"]
        else:
            hint = self.nodes["agent3"]["waiting"] or self.nodes["part1"]["waiting"] or "尚无可核实的事件交接"
        study = v.get("study_key")
        revision = v.get("selection_revision")
        return dict(
            version="agent-flow/1",
            symbol=self.symbol,
            mode=self.book.mode,
            mode_label={"fixture": "隔离样例", "local": "本机研究", "replay": "历史回放"}[self.book.mode],
            day=self.day,
            run=study
            if self.book.mode == "replay" and re.fullmatch("[0-9a-f]{24}", study or "")
            else None,
            selection_revision="empty" if revision == "empty" else _pin(revision),
            as_of=self.at,
            current=bool(current and self.book.mode != "replay"),
            expires_at=None,
            updated_at=last.get("at"),
            headline=headline,
            hint=hint,
            nodes=list(self.nodes.values()),
            edges=list(self.edges.values()),
            events=events,
        )


def project(book, value, *, current):
    """Consume the desk's read transaction. Missing legacy evidence stays unobserved."""
    flow = _Flow(book, value)
    if value.get("mode") == book.mode and flow.symbol and date_at(flow.at) == flow.day:
        if book.latest("selection", flow.at) == flow.settings:
            if value.get("selection_revision") and value["selection_revision"] != book.selection_revision(
                flow.at
            ):
                return flow.result(False)
            calendar = flow.read("calendar", flow.day)
            if calendar:
                flow.set(
                    "controller",
                    "delivered",
                    flow.stamps["calendar", flow.day],
                    bind(calendar),
                    "当日日历已登记",
                )
            try:
                card = flow.prior()
                flow.intraday(card)
                flow.later()
            except (KeyError, ValueError, TypeError, IndexError, AttributeError, OverflowError):
                # Missing legacy fields cannot prove a handoff or take down the desk.
                missing = _Flow(book, value).result(current)
                missing["headline"] = "运行回执不完整"
                return missing
    if current:
        flow.discovery()
    return flow.result(current)
