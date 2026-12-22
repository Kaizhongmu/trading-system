"""Q14/Q17 离线事件登记。只核验候选，不签业务复核，不向模型发送。

调用者先通过 communicate 校验版本化输入、身份、许可及交易日历。
原始文件映射和首发窗须由证据确定，本模块不从 URL 相似度或时间差推定。
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
from fractions import Fraction

from .core import canonical, check, decode, digest, instant, validate
from .intake import EvidenceIndex
from .sessions import classify


_TIERS = ("official", "media", "first_party_social", "secondary")
_TYPES = ("earnings", "guidance", "rating", "product", "macro", "personnel", "other")


def _refs(*values):
    check(all(isinstance(v, str) and v and v.strip() == v for v in values), "引用缺失或含首尾空白")


def _ids(company, window, document, kind):
    _refs(company, document)
    check(kind in _TYPES, "未知事件类型")
    # 缺失首发窗仅用于冻结案例投影。独立命名空间，不能当作业务键。
    scope = "case-v1" if window is None else "event"
    parent = digest(canonical([scope, company, window, document]))
    return parent, digest(canonical([parent, kind]))


@dataclass(frozen=True)
class EventKey:
    company_id: str
    event_type: str
    first_public_window_ref: str
    source_document_id: str

    def ids(self):
        """返回同稿母 ID 和分类型事件 ID。证券在版本链上另外区分。"""
        _refs(self.first_public_window_ref)
        return _ids(self.company_id, self.first_public_window_ref,
                    self.source_document_id, self.event_type)


def _number(value, low, high):
    check(type(value) in (float, int) and low <= value <= high, "分数或极差越界")
    # 按十进制表示精确比较，避免二进制相减把等号送复核。
    return Fraction(str(value))


def direction_group(direction):
    """S09 工程分档。保留原始方向分，边界计入中性。"""
    score = _number(direction, -1, 1)
    if abs(score) <= Fraction("0.05"):
        return "neutral"
    return "positive" if score > 0 else "negative"


def disagreements(direction_spread, intensity_spread, same_tier_conflict):
    """S02/S03 和 R11 的工程起点。返回触发原因与恰等阈值的分项。"""
    check(type(same_tier_conflict) is bool, "同级冲突状态不明")
    triggers = ["same_tier_conflict"] if same_tier_conflict else []
    boundary = []
    for name, width, threshold in (
        ("direction", _number(direction_spread, 0, 2), Fraction("0.6")),
        ("intensity", _number(intensity_spread, 0, 1), Fraction("0.3")),
    ):
        if width > threshold:
            triggers.append(name)
        elif width == threshold:
            boundary.append(name)
    return tuple(triggers), tuple(boundary)


@dataclass(frozen=True)
class BlindBallot:
    """受控票据索引的已核信息。不同评委/隔离回执不能证明模型相互独立。"""
    judge_ref: str
    isolation_ref: str
    subject_digest: str
    submitted_at: str
    direction: float
    intensity: float


def ballot_subject(event):
    """绑定具体提案、证据版本和规则，不把他人评分或结果交给评委。"""
    fields = ("event_id", "instrument_id", "membership", "revision", "list_version", "scoring_version",
              "article_refs", "primary_evidence_ref", "point_in_time_evidence_ref",
              "credibility", "first_published_at", "first_known_at", "first_affected_session",
              "session_type", "surprise", "consensus", "prior_revision_ref", "revised_at",
              "revision_reason", "is_backfill", "same_tier_conflict")
    return digest(canonical({k: event[k] for k in fields}))


def _audit_votes(event, ballots, ready, end):
    refs = event["blind_ballot_refs"]
    check(len(refs) == 3 and all(r in ballots for r in refs), "S01 盲评票数或引用不符")
    _refs(*refs)
    votes = [ballots[r] for r in refs]
    subject = ballot_subject(event)
    for vote in votes:
        check(isinstance(vote, BlindBallot) and vote.subject_digest == subject, "盲评对象或规则不符")
        _refs(vote.judge_ref, vote.isolation_ref)
        check(ready <= instant(vote.submitted_at) <= end, "盲评时序不符")
    check(len({v.judge_ref for v in votes}) == len({v.isolation_ref for v in votes}) == 3,
          "评委或隔离回执重复")
    for metric, low in (("direction", -1), ("intensity", 0)):
        ordered = sorted(_number(getattr(v, metric), low, 1) for v in votes)
        width = _number(event[metric + "_spread"], 0, 1 - low)
        check(_number(event[metric], low, 1) == ordered[1] and width == ordered[-1] - ordered[0],
              "中位数或极差不符")
    reasons, boundaries = disagreements(event["direction_spread"], event["intensity_spread"],
                                        event["same_tier_conflict"])
    _refs(*event["review_reasons"])
    check(not reasons or event["review_reasons"], "缺复核原因")
    return reasons, boundaries


def point_subject(event):
    """时点核查和盲评共用提案，另绑定首发文件、事件类型和母事件。"""
    return digest(canonical([ballot_subject(event), event["parent_event_id"],
                             event["source_document_id"], event["event_type"],
                             event["first_public_window_ref"]]))


def _point_receipt(ref, subject, refs, points, frozen):
    """只读本机核查岗的原件和独立摘要。拒绝悬空、复用或缺来源的引用。"""
    _refs(ref)
    pair = points.get(ref) if isinstance(points, Mapping) else None
    check(type(pair) is tuple and len(pair) == 2 and digest(pair[0]) == pair[1],
          "POINT_RECEIPT")
    receipt = decode(pair[0])
    check(set(receipt) == {"point_in_time_evidence_ref", "subject_digest", "sources", "verified_at"}
          and receipt["point_in_time_evidence_ref"] == ref and receipt["subject_digest"] == subject,
          "POINT_SUBJECT")
    sources = receipt["sources"]
    check(type(sources) is dict and sources and len(sources) == len(refs) and set(sources) == set(refs),
          "POINT_SOURCES")
    verified = instant(receipt["verified_at"])
    check(frozen <= verified, "POINT_FREEZE")
    return sources, verified


def _claim_time(proof, article, registration, verified):
    """首次看到标题给下界。只有核过同版正文中相应事实或具名观点才有观察时刻。"""
    check(type(proof) is dict and set(proof) == {
        "envelope_hash", "snapshot_hash", "claim_hash", "observed_at"
    } and all(proof[k] == registration[k] for k in ("envelope_hash", "snapshot_hash")),
          "POINT_SOURCE")
    check(any(proof["claim_hash"] == digest(canonical([kind, claim]))
              for kind, key in (("fact", "facts"), ("opinion", "attributed_opinions"))
              for claim in article[key]), "POINT_CLAIM")
    observed = instant(proof["observed_at"])
    check(instant(article["first_seen_at"]) <= observed <= instant(article["available_at"])
          <= verified, "POINT_CLOCK")
    return observed


def _origin_clock(known_at, revised_at, times, cutoff):
    known = instant(known_at)
    if revised_at is None:
        check(known == min(times) <= cutoff, "首次可知时间无据")
    else:
        # 首次可知时间由独立原件绑定，入库时与前件再次比对。更正不重置起点。
        check(max(known, min(times)) <= instant(revised_at) <= cutoff, "修订时刻越界")


def _sources(event, articles: EvidenceIndex, as_of, points=None):
    """只接受事先核过权限的条目快照。主证据须对应最高可信级。"""
    check(type(articles) is EvidenceIndex, "须使用经准入预检的来源索引")
    cutoff = instant(as_of)
    first = instant(event["first_published_at"])
    refs = event["article_refs"]
    _refs(*refs, event["primary_evidence_ref"])
    check(event["primary_evidence_ref"] in refs, "主证据不在本次引用中")
    sources, verified = _point_receipt(event["point_in_time_evidence_ref"], point_subject(event),
                                       refs, points, instant(articles.freeze(as_of)))
    seen = set()
    tiers = {}
    publication_times, known_times = [], []
    for ref in refs:
        # require 只返回同一冻结索引中已验原始字节的最新合格版。
        article = articles.require(ref, as_of)
        name = article["article_id"]
        _refs(name, article["source_record_ref"])
        check(type(article["revision"]) is int and ref == f"{name}@{article['revision']}"
              and name not in seen, "错引或重计来源版本")
        seen.add(name)
        check(article["admission"] == "evidence" and article["summary"].strip(), "材料不可定向")
        published = instant(article["published_at"])
        seen_at = instant(article["first_seen_at"])
        available = instant(article["available_at"])
        check(first <= published <= seen_at <= available <= cutoff, "来源时间倒置或超过信息截止")
        tiers[ref] = article["credibility"]
        publication_times.append(published)
        known_times.append(_claim_time(sources[ref], article, articles.registration(ref, as_of), verified))
    primary = tiers[event["primary_evidence_ref"]]
    check(primary == event["credibility"] == min(tiers.values(), key=_TIERS.index), "主证据可信级不符")
    if event["revision"] == 1:
        check(first == min(publication_times), "首发时间无据")
    _origin_clock(event["first_known_at"], event["revised_at"], known_times, cutoff)
    return verified


def verify_point(event, *, articles: EvidenceIndex, as_of: str, points):
    """事件、观测与交付共同复核已验结构的事件，返回盲评最早可用时刻。

    points 由独立核查岗从本机受控原件提供，按 point_in_time_evidence_ref
    索引 (原始字节, 外部核准摘要)。核查岗须先确认触发内容、观察时间与
    原稿版本的对应关系，修订还须核对旧起点。不得从候选自行生成凭据。
    """
    ready = _sources(event, articles, as_of, points)
    check(instant(event["first_published_at"]) <= instant(event["first_known_at"])
          and ready <= instant(event["available_at"]) <= instant(event["effective_from"]),
          "POINT_FREEZE")
    return ready


def check_event_clock(event, *, session, as_of):
    """Recheck the immutable release clock on both admission and daily reuse."""
    first = instant(event["first_published_at"])
    known = instant(event["first_known_at"])
    available = instant(event["available_at"])
    cutoff = instant(as_of)
    check(first <= known <= cutoff and available <= instant(event["effective_from"]), "事件时序倒置")
    period = classify(event["first_published_at"], session, as_of)
    later = period == "closed" or first >= instant(session["close_at"])
    check(period == event["session_type"]
          and event["first_affected_session"] == session["next_session" if later else "session_date"],
          "首发时段或首个受影响交易日不符")
    if event["consensus"] is not None:
        base = event["consensus"]
        _refs(base["source_ref"], base["comparison_ref"])
        check(instant(base["as_of"]) < first, "一致预期不早于公开首发")
    return available


def audit_event(key: EventKey, event: dict, *, articles: EvidenceIndex,
                ballots: dict, session: dict, as_of: str, points=None):
    """核对未签发的候选版本，返回复核触发项和边界。as_of 限定事实而非计算时间。"""
    validate("news.event", event)
    check(event["model_eligible"] is False and event["review_status"] == "pending",
          "工程核验不接受业务签结或模型放行")
    check(type(event["revision"]) is int and isinstance(key, EventKey), "修订号或事件键无效")
    parent, child = key.ids()
    check(child == event["event_id"] and key.source_document_id == event["source_document_id"]
          and key.first_public_window_ref == event["first_public_window_ref"]
          and key.event_type == event["event_type"], "事件识别键不匹配")
    if key.event_type in ("earnings", "guidance") or event["parent_event_id"] is not None:
        check(event["parent_event_id"] == parent, "母事件引用错误")
    _refs(event["instrument_id"], event["list_version"], event["point_in_time_evidence_ref"],
          event["scoring_version"], event["reason"])
    available = check_event_clock(event, session=session, as_of=as_of)
    ready = verify_point(event, articles=articles, as_of=as_of, points=points)
    if event["revision"] > 1:
        _refs(event["revision_reason"], event["prior_revision_ref"])
    return _audit_votes(event, ballots, ready, available)


class EventLedger:
    """调用方专用的 SQLite 内存库。每个版本按正文规范化字节摘要衔接。"""

    def __init__(self, db: sqlite3.Connection):
        check(all(not row[2] for row in db.execute("PRAGMA database_list"))
              and db.execute("PRAGMA main.journal_mode").fetchone()[0] == "memory",
              "须使用独立内存连接")
        self.db = db
        db.execute("""
            CREATE TABLE event_revisions (
                event_id TEXT NOT NULL, instrument TEXT NOT NULL, revision INTEGER NOT NULL,
                origin BLOB NOT NULL, effective TEXT, content BLOB NOT NULL,
                PRIMARY KEY(event_id, instrument, revision)
            )""")

    def _append(self, event_id, instrument, revision, previous, origin, effective, content):
        latest = self.db.execute("""
            SELECT revision, origin, effective, content FROM event_revisions
            WHERE event_id=? AND instrument=? ORDER BY revision DESC LIMIT 1
        """, (event_id, instrument)).fetchone()
        if latest and revision == latest[0]:
            check(latest[1] == origin and latest[2] == effective and latest[3] == content,
                  "同一版本内容冲突")
            return False
        if latest:
            check(revision == latest[0] + 1 and previous == digest(latest[3]), "版本未衔接")
            check(origin == latest[1], "禁止重置事件起点")
            check((effective is None) == (latest[2] is None), "不得混用投影与业务时钟")
            if effective is not None:
                check(effective > latest[2], "不得回溯生效")
        else:
            check(revision == 1 and previous is None, "缺首版")
        self.db.execute("INSERT INTO event_revisions VALUES (?, ?, ?, ?, ?, ?)",
                        (event_id, instrument, revision, origin, effective, content))
        return True

    def append(self, key: EventKey, event: dict, *, articles: EvidenceIndex,
               ballots: dict, session: dict, as_of: str, points=None):
        """仅追加已核过语义的待复核版本。上一版引用取 digest(canonical(旧事件))。"""
        audit_event(key, event, articles=articles, ballots=ballots, session=session, as_of=as_of,
                    points=points)
        if event["revision"] > 1:
            previous = self.db.execute("""
                SELECT content FROM event_revisions
                WHERE event_id=? AND instrument=? AND revision=?
            """, (event["event_id"], event["instrument_id"], event["revision"] - 1)).fetchone()
            check(previous and instant(json.loads(previous[0])["available_at"]) <= instant(event["revised_at"]),
                  "修订早于前件或缺少前件")
        origin = canonical([event[k] for k in ("parent_event_id", "first_published_at",
                                               "first_known_at", "first_affected_session", "session_type")])
        return self._append(event["event_id"], event["instrument_id"], event["revision"],
                            event["prior_revision_ref"], origin,
                            instant(event["effective_from"]).isoformat(), canonical(event))

    def at(self, event_id: str, instrument: str, when: str):
        """仅供工程重放。跳过无生效时刻的结构投影，不产生可交易记录。"""
        row = self.db.execute("""
            SELECT content FROM event_revisions
            WHERE event_id=? AND instrument=? AND effective <= ?
            ORDER BY revision DESC LIMIT 1
        """, (event_id, instrument, instant(when).isoformat())).fetchone()
        return None if row is None else json.loads(row[0])


def _case_links(text):
    links = re.findall(r"^- \[([^\]]+)\]\((https://[^\s)]+)\)$", text, re.MULTILINE)
    check(len(links) == len(dict(links)) == len({url for _, url in links}) == 3, "案例引用不完整")
    return links


def _filing(url):
    match = re.fullmatch(r"https://www\.sec\.gov/Archives/edgar/data/(\d+)/(\d{18})/[^/]+", url)
    check(match is not None, "缺明确的申报主体与文件标识")
    return match.groups()


def probe_cases(c01: str, c02: str) -> dict:
    """仅接收已核 v1 的两份文本。按获批关系投影，不推断首发窗、证券、评分或可知时间。"""
    ((ir, release), (index, filing), (attachment, exhibit)) = _case_links(c01)
    check((ir, index, attachment) == ("发行人公告", "EDGAR 索引", "SEC 附件"), "C01 引用角色错误")
    issuer, document = _filing(exhibit)
    check(_filing(filing) == (issuer, document), "C01 附件与索引不符")
    ((original, before), (change, note), (correction, after)) = _case_links(c02)
    company, source = _filing(before)
    amended = _filing(after)
    check(original.startswith("原稿附件 ") and change.startswith("更正说明 ") and correction == "更正稿附件"
          and _filing(note) == amended and amended[0] == company and amended[1] != source,
          "C02 更正关系不符")
    with closing(sqlite3.connect(":memory:")) as db:
        book = EventLedger(db)
        parents, children = set(), set()
        replay_added = 0
        # v1 显式确认 IR 与 SEC 指向同稿。两条来源同存，重复访问不产生第二份事件。
        aliases = {release: document, exhibit: document}
        for visit, canonical_document in enumerate(aliases.values()):
            for kind in ("earnings", "guidance"):
                parent, child = _ids(issuer, None, canonical_document, kind)
                parents.add(parent)
                children.add(child)
                added = book._append(child, issuer, 1, None, canonical(parent), None,
                                     canonical([parent, kind, release, exhibit]))
                if visit:
                    replay_added += int(added)
        parent, child = _ids(company, None, source, "earnings")
        old = canonical([parent, before])
        new = canonical([parent, note, after])
        book._append(child, company, 1, None, canonical(parent), None, old)
        book._append(child, company, 2, digest(old), canonical(parent), None, new)
        rows = db.execute("""
            SELECT event_id, content FROM event_revisions
            WHERE event_id=? AND instrument=? ORDER BY revision
        """, (child, company)).fetchall()
        return {
            "C01": {"parents": len(parents), "children": len(children), "replay_added": replay_added},
            "C02": {"events": len({row[0] for row in rows}), "revisions": len(rows),
                    "old_preserved": [row[1] for row in rows] == [old, new]},
        }
