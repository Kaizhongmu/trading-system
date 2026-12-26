"""Communicate routes for structured, low-frequency research.

Keep dispatch, content, review and model-visible receipts on separate clocks.
Neither drafts nor detached approvals are read from a replay environment.
"""
from __future__ import annotations

from collections import Counter
from datetime import timedelta
import re

from ..core import check, decode, instant
from . import brief_review as review
from .brief_build import assemble, material_sources, pending_papers
from .brief_material import read_private, source
from .brief_schema import STREAMS, misplaced_host, validate
from .inputs import Feed
from .research_evidence import ERRORS, ref, register, text


def dispatch(book, role, at, research, lead_refs, items, *, origin, symbol):
    """Only the application assigns the author, route, operation and submission time."""
    check(book.mode in ("local", "fixture") and book.job and role in STREAMS, "DRAFT_MODE")
    check(len(lead_refs) == len(items), "BRIEF_LINKS")
    validate(role, research, len(items))
    readings = {r["item"]: r for r in research.get("readings", [])}
    output = {"drafts": [], "gaps": []}
    used = {
        n for kind in STREAMS[role] for proposal in research[kind] for n in proposal.get("sources", [])
    }
    tasks = {k: research[k] for k in STREAMS[role]}
    tasks["article"] = [{"sources": [i]} for i in readings if i not in used]
    for route, proposals in tasks.items():
        for proposal in proposals:
            kind = "company" if route == "related" else route
            if route == "related":
                proposal = dict(proposal, start=True)
            keys = proposal["sources"] if kind != "paper" else [proposal["source"]]
            if kind != "paper" and any(i not in readings for i in keys):
                output["gaps"].append("MISSING_READING")
                continue
            refs = [
                dict(
                    index=i,
                    lead=lead_refs[i],
                    reading=readings.get(i),
                    finding=items[i]["finding"],
                    reported_date=items[i].get("date"),
                )
                for i in keys
            ]
            draft = dict(
                role=role,
                by=role,
                kind=kind,
                at=at,
                symbol=symbol,
                origin=origin,
                references=refs,
                proposal=proposal,
                mode=book.mode,
            )
            key = ref(draft)
            if not book.read("research_draft", key):
                book.send("research_draft", key, draft)
            output["drafts"].append(key)
    return output


def submit(book, role, path, *, clock):
    """An authorized local role can refer to existing leads without retyping any receipts."""
    at = clock()
    check(book.mode in ("local", "fixture") and role in STREAMS, "DRAFT_MODE")
    data = decode(read_private(path, limit=160000, cutoff=at))
    settings = book.latest("selection", at)
    check(
        settings
        and data.keys() == {"mode", "symbol", "role", "lead_refs", "findings", "research"}
        and data["mode"] == book.mode
        and data["role"] == role
        and data["symbol"] == settings["symbol"],
        "DRAFT_SCOPE",
    )
    refs, findings = data["lead_refs"], data["findings"]
    check(
        type(refs) is type(findings) is list
        and len(refs) == len(findings) <= 32
        and all(text(x) for x in findings)
        and all(text(x) for x in refs)
        and len(set(refs)) == len(refs),
        "BRIEF_LINKS",
    )
    for key in refs:
        source(book, key, at)
    items = [dict(finding=s) for s in findings]
    ident = ref(data)
    prior = book.read("research_submission", ident)
    if prior:
        _renew(book, at)
        copies = [_successor(book, k, at) for k in prior["drafts"]]
        return dict(prior, drafts=copies)
    arrived = clock()
    check(instant(arrived) >= instant(at), "DRAFT_CLOCK")

    def work():
        sent = dispatch(
            book, role, arrived, data["research"], refs, items, origin=ident, symbol=settings["symbol"]
        )
        check(sent["drafts"] and not sent["gaps"], "INCOMPLETE_DRAFT")
        book.send("research_submission", ident, dict(sent, at=arrived, role=role))

    book.once("research/submit/" + ident, arrived, work)
    return book.read("research_submission", ident)


def _successor(book, key, at):
    while True:
        record = book.read("research_replacement", key)
        if not record or instant(record["at"]) > instant(at):
            return key
        key = record["replacement"]


def _renew(book, at):
    """Reopen a delivered packet or frozen poll when its source edition changes."""
    bound = {r["draft"]: r["packet"] for _, r, _ in book.rows("research_poll", at)}
    bound.update({key: r["packet"] for key, r, _ in book.rows("research_delivery", at)})
    if not bound:
        return
    head = {(r["channel"], r["source_url"]): r for _, r, _ in book.rows("research_material", at)}
    packets = {ref(p): p for _, p, _ in book.rows("research_packet", at)}
    active = None
    for key, ident in bound.items():
        if book.read("research_replacement", key):
            continue
        old = packets[ident]
        used = old["materials"]
        newest = [head[k["channel"], k["source_url"]] for k in used]
        matched = old.get("consensus_inputs")
        comparison = old["job"].get("comparison")
        consensus_current = True
        if comparison:
            if active is None:
                _, evidence, _, jobs, _, _ = register(
                    Feed(book).records("news", at), at=at, start=instant(at) - timedelta(weeks=52)
                )
                active = {x["ref"]: x for x in jobs["indicator"]}
            prior = active.get(comparison["indicator_ref"])
            consensus_current = bool(
                prior and (not matched or matched["articles"] == prior["article_refs"])
            )
        if consensus_current and all(
            x.get("edition", x["id"]) == y.get("edition", y["id"]) for x, y in zip(used, newest)
        ):
            continue
        draft = book.read("research_draft", key)
        # Inherit only the proposal. Its earlier approvals and ballots are not reusable.
        refs = [dict(r, lead=m["lead"]) for r, m in zip(draft["references"], newest)]
        update = dict(draft, replaces=key, at=at, references=refs)
        updated = ref(update)
        record = dict(at=at, previous=key, replacement=updated)

        def save_reissue():
            book.send("research_draft", updated, update)
            book.send("research_replacement", key, record)

        book.once("research/reopen/" + key, at, save_reissue)


def _packet(book, packet):
    # Same evidence + same proposal -> keep the first immutable issue clock.
    content = {k: v for k, v in packet.items() if k != "at"}
    key = ref(content)
    prior = book.read("research_packet", key)
    if prior:
        check(instant(prior["at"]) <= instant(packet["at"]), "PACKET_CLOCK")
        return prior
    book.once("research/issue/" + key, packet["at"], lambda: book.send("research_packet", key, packet))
    return packet


def _receipt(row, approved, at):
    return dict(
        kind="verification",
        source_sha256=ref(row),
        decision="approved",
        reviewer=approved["reviewer"],
        review_ref=ref([approved["receipt"], ref(row)]),
        packet_ref=approved["packet"],
        checked_at=approved["reviewed_at"],
        available_at=at,
    )


def _commit(book, packet, approved, at):
    """Validate the exact prospective receipt graph, then commit it in one transaction."""
    feed = Feed(book)
    fixture = book.mode == "fixture"

    def deliver(kind, row):
        feed.put(dict(kind=kind, record=row, available_at=at, fixture=fixture), received=at)

    if packet["kind"] == "paper":
        result = dict(
            packet["job"],
            verified_ref=approved["receipt"],
            verified_at=at,
            applicability_checked=True,
            packet_ref=ref(packet),
            reviewer=approved["reviewer"],
        )
        deliver("learning", result)
        return ref(result)
    raw = feed.records("news", at)
    start = instant(at) - timedelta(weeks=52)
    current = register(raw, at=at, start=start)[1]
    pending = []
    for row in packet["articles"]:
        if ref(row) in current:
            continue
        check(packet["stage"] != "poll", "STALE_ORIGIN")
        pending.extend((row, _receipt(row, approved, at)))
    subject = None
    if packet["kind"] not in ("event", "article") or packet["stage"] == "poll":
        subject = dict(packet["job"], by=packet["by"], available_at=at, packet_ref=ref(packet))
        if subject["kind"] == "event":
            draft = book.read("research_draft", packet["draft"])
            while draft.get("replaces"):
                parent = draft["replaces"]
                previous = book.read("research_delivery", parent)
                if previous and previous.get("subject"):
                    subject["replaces_assessment"] = previous["subject"]
                    break
                draft = book.read("research_draft", parent)
        pending.extend((subject, _receipt(subject, approved, at)))
    _, active, _, jobs, _, _ = register(raw + pending, at=at, start=start)
    check(all(ref(row) in active for row in packet["articles"]), "INVALID_OR_SUPERSEDED_MATERIAL")
    if subject:
        checked = next((x for x in jobs[subject["kind"]] if x["ref"] == ref(subject)), None)
        check(checked, "REJECTED_SUBJECT")
        if subject["kind"] == "event":
            from .research_events import _poll

            check(checked["current"], "POLL_SUPERSEDED")
            _poll(checked, [active[k] for k in subject["article_refs"]])
    for row in pending:
        deliver("news", row)
    if packet["kind"] == "article":
        return ref(packet["articles"][0])
    if not subject:
        poll = dict(
            at=at,
            packet=ref(packet),
            reviewer=approved["reviewer"],
            by=packet["by"],
            mode=book.mode,
            articles=packet["articles"],
            job=packet["job"],
            draft=packet["draft"],
        )
        book.send("research_poll", packet["draft"], poll)
        return None
    return ref(subject)


def _accept(book, packet, approved, at):
    key = packet["draft"]

    def work():
        check(not book.read("research_delivery", key), "ALREADY_DELIVERED")
        book.send("research_decision", ref(packet), approved)
        subject = None
        if approved["decision"] == "approved":
            subject = _commit(book, packet, approved, at)
            if not subject:
                return
        book.send(
            "research_delivery",
            key,
            dict(
                at=at,
                subject=subject,
                draft=key,
                packet=ref(packet),
                kind=packet["kind"],
                status="delivered" if subject else "rejected",
                receipt=approved["receipt"],
                production=False,
                orders=False,
            ),
        )

    book.once("research/review/" + ref(packet), at, work)


def _step(book, draft, at):
    key = ref(draft)
    poll = book.read("research_poll", key)
    packet = assemble(book, draft, at)
    if poll:
        check(
            instant(poll["at"]) <= instant(at)
            and poll["articles"] == packet["articles"]
            and poll["job"] == packet["job"],
            "POLL_SUPERSEDED",
        )
        votes = review.ballots(book, poll, at)
        if not votes:
            return dict(status="awaiting_blind_votes", poll=ref(poll))
        packet.update(stage="poll", poll=ref(poll), job=dict(packet["job"], ballots=votes))
    packet = _packet(book, packet)
    approval = review.decision(book, packet, at)
    if not approval:
        return dict(status="awaiting_review", packet=ref(packet), stage=packet["stage"])
    _accept(book, packet, approval, at)
    result = book.read("research_delivery", key)
    if result:
        return dict(status=result["status"], packet=result["packet"], subject=result["subject"])
    return _step(book, draft, at)


def _status(book, key, at, data, previous):
    if previous and previous["state"] == data:
        return
    row = dict(draft=key, at=at, state=data)
    identity = ref([row, previous])
    book.once("research/status/" + identity, at, lambda: book.send("research_status", identity, row))


def _pending_detail(draft, latest, originals, at, *, show_value):
    """Show the proposed statistical subject and source clocks, never private article text."""
    from ..news_routes import WEB

    detail = {}
    if draft["kind"] == "indicator":
        proposal = draft["proposal"]
        detail["measurement"] = {
            k: proposal.get(k)
            for k in (
                "category",
                "metric",
                "symbol",
                "period",
                "observed_on",
                "unit",
                "purpose",
                "scope",
            )
        }
        if show_value:
            detail["measurement"]["value"] = proposal.get("value")
    items = []
    for item in draft["references"]:
        key = item["lead"]
        reading = item.get("reading") or {}
        topics = reading.get("domains") or []
        source = dict(lead=key, topics=topics, host_in_topics=misplaced_host(topics))
        m = originals.get(key)
        if m and m["channel"] == WEB and m["at"] and instant(m["at"]) <= instant(at):
            current = latest[(m["channel"], m["source_url"])]
            source["superseded"] = current.get("edition", current["id"]) != m.get("edition", m["id"])
            if not source["superseded"]:
                source.update(received=m["at"], published=m.get("published_at"), edition=m["version_ref"])
        items.append(source)
    detail["support"] = items
    return detail


def queue(book, at, limit=100, *, lead_refs=()):
    states = {r["draft"]: r for _, r, _ in book.rows("research_status", at)}
    completed = {key: x for key, x, _ in book.rows("research_delivery", at)}
    rows = []
    linked = []
    focus = set(lead_refs)
    originals, latest = material_sources(book, at)
    pending = {
        k: s["state"].get("packet")
        for k, s in states.items()
        if s["state"]["status"] == "awaiting_review"
    }
    active = {}
    if pending:
        for _, packet, _ in book.rows("research_packet", at):
            key = packet["draft"]
            if key in pending and ref(packet) == pending[key]:
                active[key] = [m["id"] for m in packet["materials"]]
    revisions = {key: r for key, r, _ in book.rows("research_replacement", at)}
    counts = Counter()
    assigned = set()
    for key, draft, _ in book.rows("research_draft", at, descending=True):
        state = states.get(key, {"at": draft["at"], "state": dict(status="pending")})
        info = state["state"]
        if key in completed:
            info = {k: completed[key][k] for k in ("status", "packet", "subject")}
        if key in revisions:
            info = dict(status="superseded", replacement=revisions[key]["replacement"])
        refs = [x["lead"] for x in draft["references"]]
        if draft["kind"] == "paper":
            assigned.update(refs)
        if info["status"] == "awaiting_review":
            proofs = [originals.get(lead, {}) for lead in refs]
            if active.get(key) != [m.get("id") for m in proofs] or any(
                not m
                or latest[m["channel"], m["source_url"]].get(
                    "edition", latest[m["channel"], m["source_url"]]["id"]
                )
                != m.get("edition", m["id"])
                or (m.get("valid_until") and instant(m["valid_until"]) <= instant(at))
                for m in proofs
            ):
                info = dict(status="blocked", reason="DRAFT_SOURCE_CHANGED")
        counts[info["status"]] += 1
        # The page is bounded, but terminal decisions about visible articles
        # must remain in force after unrelated drafts push them off it.
        if len(rows) < limit or not focus.isdisjoint(refs):
            section = rows if len(rows) < limit else linked
            detail = (
                _pending_detail(
                    draft, latest, originals, at, show_value=info["status"] == "awaiting_review"
                )
                if section is rows
                and info.get("reason") != "DRAFT_SOURCE_CHANGED"
                and info["status"] in ("pending", "awaiting_review", "blocked", "awaiting_source")
                else {}
            )
            section.append(
                dict(
                    info,
                    **detail,
                    draft=key,
                    role=draft["role"],
                    kind=draft["kind"],
                    symbol=draft["symbol"],
                    lead_refs=refs,
                    created=draft["at"],
                    at=revisions.get(key, completed.get(key, state))["at"],
                )
            )
    from .result import paper_citations

    papers = pending_papers(book, at, originals, latest, assigned, limit)
    paper_citations(book, papers, at)
    return dict(counts=dict(counts), rows=rows, linked=linked, papers=papers)


def advance(book, at):
    check(book.mode in ("local", "fixture") and not book.job, "BRIEF_MODE")
    _renew(book, at)
    seen = {r["draft"]: r for _, r, _ in book.rows("research_status", at)}
    for key, draft, _ in list(book.rows("research_draft", at)):
        if book.read("research_delivery", key) or book.read("research_replacement", key):
            continue
        try:
            state = _step(book, draft, at)
        except (*ERRORS, OSError) as exc:
            reason = str(exc)
            code = reason if re.fullmatch("[A-Z0-9_]{1,80}", reason) else "RESEARCH_PACKET_INVALID"
            state = dict(
                status="awaiting_source" if code == "SOURCE_MATERIAL_REQUIRED" else "blocked", reason=code
            )
        _status(book, key, at, state, seen.get(key))
    return queue(book, at)


class Courier:
    """Observe only pending, named receipts. Never let review processing hold up an open session."""

    def __init__(self):
        self.previous = None
        self.next_check = 0

    @staticmethod
    def _changes(book, at):
        row = book.conn.execute(
            "SELECT coalesce(max(seq),0) FROM messages WHERE topic IN "
            "('research_draft','research_material','financial_review','research_delivery','research_notes','selection')"
        ).fetchone()[0]
        active = book.conn.execute(
            "SELECT 1 FROM messages d WHERE d.topic='research_draft' AND NOT EXISTS "
            "(SELECT 1 FROM messages m WHERE m.topic='research_delivery' AND m.id=d.id) LIMIT 1"
        ).fetchone()
        result = []
        if active:
            for name in ("research-reviews", "research-ballots"):
                folder = book.root.parent / name
                if not folder.is_dir() or folder.is_symlink():
                    continue
                try:
                    for path in folder.iterdir():
                        if re.fullmatch(r"[a-f0-9]{64}(?:-[123])?\.json", path.name):
                            meta = path.lstat()
                            result.append(
                                (
                                    path.name,
                                    meta.st_ino,
                                    meta.st_mtime_ns,
                                    meta.st_ctime_ns,
                                    meta.st_mtime <= instant(at).timestamp(),
                                )
                            )
                except OSError:
                    result.append((name, "unavailable"))
        return row, tuple(sorted(result)), tuple(Feed(book).marker(at))

    def tick(self, book, at, *, session_open=False):
        if session_open or book.mode != "local":
            return False
        now = instant(at).timestamp()
        if now < self.next_check:
            return False
        self.next_check = now + 5
        signature = self._changes(book, at)
        if signature == self.previous:
            return False

        def visible_state():
            revision = book.conn.execute(
                "SELECT coalesce(max(seq),0) FROM messages WHERE topic IN "
                "('research_delivery','research_replacement','financial_review','research_notes')"
            ).fetchone()[0]
            return revision, tuple(Feed(book).marker(at))

        before = visible_state()
        advance(book, at)
        after = visible_state()
        previous = getattr(self, "marker", before)
        self.previous = signature
        self.marker = after
        return previous != after
