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
from .brief_material import read_private, sources
from .brief_schema import STREAMS, method, misplaced_host, validate
from .inputs import Feed, utc
from .research_evidence import ERRORS, direction_start, ref, register, text


def clearance(book, settings, at):
    from .owner_flow import clearance as resolve

    return resolve(book, settings, at)


def selected_trends(state, symbol):
    """Intersect the handed-off direction versions with the verified census rows."""
    directions = state.get("direction_refs", {}).get(symbol, ())
    return [t for t in state.get("selected", ()) if t["ref"] in directions]


def binding(role, state, symbol):
    """Local-only version pins. Nothing here is interpolated into a provider prompt."""
    if role == "agent1":
        return dict(previous_proposal=state.get("proposal"), restart=state.get("restart"))
    if role == "agent2":
        trends = selected_trends(state, symbol)
        return dict(
            proposal=state["proposal"],
            choice=state["choice"],
            directions=[t["ref"] for t in trends],
            directories={t["ref"]: state["directory_refs"][t["ref"]] for t in trends
                         if t["ref"] in state.get("directory_refs", {})},
            category_refs=sorted({ref(t["category"]) for t in trends}),
            originals=sorted({k for t in trends for k in t["article_refs"]}),
        )
    if role == "agent3":
        return dict(roster=state["roster"], company=state.get("company_versions", {}).get(symbol))
    return {}


def research_context(book, role, settings, at, *, authorization=None):
    """An unversioned local submission can only support manual single-company research."""
    from .engine import Engine

    check(role in ("agent1", "agent2", "agent3"), "RESEARCH_ROLE")
    context = dict(cutoff=at, scope=Engine.research_scope(settings), weeks=settings["weeks"])
    if role == "agent1":
        context.update(
            scope=ref(["discovery", settings["weeks"]]),
            window_start=direction_start(at, settings["weeks"]).isoformat(),
        )
        return dict(context, **(authorization or {}))
    if authorization is None:
        return dict(context, manual=True)
    context.update(authorization)
    if role == "agent3" and context.get("company"):
        # Do not substitute the latest assessment for the owner's frozen company edition.
        _, _, _, jobs, _, _ = register(
            Feed(book).records("news", at), at=at, start=instant(at) - timedelta(weeks=52)
        )
        company = next((j for j in jobs["company"] if j["ref"] == context["company"]), None)
        if company:
            context["originals"] = company["article_refs"]
        else:
            context["gap"] = "NO_FROZEN_COMPANY_SOURCE"
    return context


def _in_scope(role, context, symbol, kind, proposal):
    if role not in ("agent2", "agent3") or kind == "article":
        return True
    if role == "agent2" and context.get("manual") is True:
        return proposal.get("symbol") == symbol or (
            proposal.get("symbol") is None and proposal.get("status") == "unlisted"
        )
    if proposal.get("related_to", proposal.get("symbol")) != symbol:
        return False
    return role != "agent2" or ref(proposal.get("category")) in context.get("category_refs", ())


def check_authority(book, draft, at):
    """Review cannot promote legacy or manual drafts into an owner's work order."""
    role, symbol = draft["role"], draft["symbol"]
    settings = book.latest("selection", at)
    if role == "agent1" or not settings and draft.get("context", {}).get("choice"):
        from .owner_flow import discovery_settings

        settings = settings or discovery_settings()
        if role == "agent1":
            return settings
    check(settings, "SELECTION_CHANGED")
    if role == "learning":
        check(settings["symbol"] == symbol, "SELECTION_CHANGED")
        return settings
    context = draft.get("context", {})
    if context.get("manual") is True:
        check(
            settings["symbol"] == context.get("desk_symbol", symbol)
            and symbol in {settings["symbol"], *settings["peers"]},
            "SELECTION_CHANGED",
        )
    else:
        state = clearance(book, settings, at)
        if role == "agent2":
            check(
                state.get("choice") and state.get("proposal") and selected_trends(state, symbol),
                "OWNER_DIRECTION_REQUIRED",
            )
        else:
            check(state.get("roster") and symbol in state["members"], "OWNER_ROSTER_REQUIRED")
        pins = binding(role, state, symbol)
        check(all(context.get(k) == value for k, value in pins.items()), "OWNER_VERSION_CHANGED")
        check(not context.get("gap"), "RESEARCH_CONTEXT_SUPERSEDED")
    check(
        _in_scope(role, context, symbol, draft["kind"], draft["proposal"]),
        "SUBJECT_OUTSIDE_WORK_ORDER",
    )
    # For a versioned local work order the subject can differ from the display ticker.
    return dict(settings, symbol=symbol)


def dispatch(book, role, at, research, lead_refs, items, *, origin, symbol, context=None):
    """Only the application assigns the author, route, operation and submission time."""
    check(book.mode in ("local", "fixture") and book.job and role in STREAMS, "DRAFT_MODE")
    check(len(lead_refs) == len(items), "BRIEF_LINKS")
    validate(role, research, len(items))
    if role != "learning" and context is None:
        settings = book.latest("selection", at)
        if role == "agent1" and not settings:
            from .owner_flow import discovery_settings

            settings = discovery_settings()
        check(settings and settings["symbol"] == symbol, "DRAFT_SCOPE")
        context = research_context(book, role, settings, at)
    if role == "agent2" and context.get("manual") is True:
        # Legacy packets carry the desk ticker at the top level and one explicitly
        # researched peer inside. This does not authorize a batch, census or roster.
        companies = research["company"]
        check(len(companies) <= 1, "MANUAL_SINGLE_COMPANY")
        if companies and companies[0]["symbol"] not in (None, symbol):
            check(companies[0]["symbol"] in book.latest("selection", at)["peers"], "MANUAL_SCOPE")
            context = dict(context, desk_symbol=symbol)
            symbol = companies[0]["symbol"]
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
            if not _in_scope(role, context, symbol, kind, proposal):
                output["gaps"].append("SUBJECT_OUTSIDE_WORK_ORDER")
                continue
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
            if context:
                draft.update(
                    method=method(role, route),
                    context=context,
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
    if not settings and (role == "agent1" or role == "agent2" and "authorization" in data):
        from .owner_flow import discovery_settings

        settings = discovery_settings()
    fields = {"mode", "symbol", "role", "lead_refs", "findings", "research"}
    check(
        settings
        and data.keys() in (fields, fields | {"authorization"})
        and data["mode"] == book.mode
        and data["role"] == role
        and ("authorization" in data or data["symbol"] == settings["symbol"]
             or role == "agent1" and data["symbol"] is None),
        "DRAFT_SCOPE",
    )
    symbol = data["symbol"]
    authorization = None
    if "authorization" in data:
        from .book import ticker
        from .subscription import allowed

        state = clearance(book, settings, at)
        check(role in ("agent2", "agent3") and allowed(role, state, ticker(symbol)), "OWNER_SCOPE")
        keys = ("proposal", "choice") if role == "agent2" else ("roster",)
        check(data["authorization"] == {k: state[k] for k in keys}, "OWNER_VERSION_CHANGED")
        authorization = binding(role, state, symbol)
    refs, findings = data["lead_refs"], data["findings"]
    check(
        type(refs) is type(findings) is list
        and len(refs) == len(findings) <= 32
        and all(text(x) for x in findings)
        and all(text(x) for x in refs)
        and len(set(refs)) == len(refs),
        "BRIEF_LINKS",
    )
    sources(book, refs, at)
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
            book,
            role,
            arrived,
            data["research"],
            refs,
            items,
            origin=ident,
            symbol=symbol,
            context=research_context(book, role, settings, at, authorization=authorization)
            if role != "learning"
            else None,
        )
        check(sent["drafts"] and not sent["gaps"], "INCOMPLETE_DRAFT")
        for key in sent["drafts"]:
            check_authority(book, book.read("research_draft", key), arrived)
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
    editions = {r.get("edition", r["id"]) for r in head.values()}
    packets = {ref(p): p for _, p, _ in book.rows("research_packet", at)}
    from .financials import changed

    sheets = {x["symbol"]: x for _, x, _ in book.rows("financial_review", at)}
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
        refreshed = changed(old, sheets) and book.read("research_delivery", key)["status"] == "delivered"
        if (
            consensus_current
            and all(
                dep["edition"] in editions for dep in old["job"].get("disclosure", {}).get("support", [])
            )
            and not refreshed
            and all(x.get("edition", x["id"]) == y.get("edition", y["id"]) for x, y in zip(used, newest))
        ):
            continue
        draft = book.read("research_draft", key)
        # Inherit only the proposal. Its earlier approvals and ballots are not reusable.
        refs = [dict(r, lead=m["lead"]) for r, m in zip(draft["references"], newest)]
        update = dict(draft, replaces=key, at=at, references=refs)
        if old["job"].get("disclosure"):
            # A corrected issuer page must not silently shed the filing requirement.
            update["proposal"] = dict(draft["proposal"], document_id=old["job"]["document_id"])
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
    def issue():
        from .lifecycle import span

        with span(book, "handoff", ["packet", key]) as sent:
            book.send("research_packet", key, packet)
            sent("waiting", "approval")

    book.once("research/issue/" + key, packet["at"], issue)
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


def declared_at(book, draft):
    """Rechecking a snapshot cannot create a new company or status declaration."""
    key = ref(draft)
    while draft.get("replaces"):
        old = draft["replaces"]
        parent = book.read("research_draft", old)
        edge = book.read("research_replacement", old)
        check(
            parent
            and ref(parent) == old
            and edge
            and edge["previous"] == old
            and edge["replacement"] == key
            and edge["at"] == draft["at"]
            and parent.get("method") == draft.get("method")
            and parent.get("context") == draft.get("context")
            and instant(parent["at"]) <= instant(draft["at"])
            and all(
                parent[field] == draft[field]
                for field in ("origin", "mode", "symbol", "proposal", "kind", "by", "role")
            ),
            "STATEMENT_CHAIN",
        )
        key, draft = old, parent
    return draft["at"]


def _statement_receipt(book, packet, approved, subject, at):
    """Bind the draft and issued packet clocks without changing the subject digest."""
    receipt = _receipt(subject, approved, at)
    if subject["kind"] in ("company", "listing", "upcoming"):
        draft = book.read("research_draft", packet["draft"])
        check(
            draft
            and ref(draft) == packet["draft"]
            and approved["packet"] == ref(packet)
            and instant(draft["at"])
            <= instant(packet["at"])
            <= instant(approved["reviewed_at"])
            <= instant(at),
            "STATEMENT_CLOCK",
        )
        receipt.update(statement_at=declared_at(book, draft), packet_at=packet["at"])
    return receipt


def legacy_statement_receipts(book, records, at):
    """Recover clocks only from an exact packet, decision and original delivery."""
    subjects = {
        ref(r): r
        for r in records
        if r.get("kind") in ("company", "listing", "upcoming") and r.get("packet_ref")
    }
    if not subjects:
        return {}
    candidates = {
        ref(r): r
        for r in records
        if r.get("kind") == "verification"
        and type(r.get("source_sha256")) is str
        and r["source_sha256"] in subjects
        and ("statement_at" not in r or subjects[r["source_sha256"]].get("financial_receipt"))
    }
    if not candidates:
        return {}
    packets = {
        ref(p): p
        for _, p, _ in book.rows("research_packet", at)
        if p["kind"] in ("company", "listing", "upcoming")
    }
    upgraded = {}
    for key, receipt in candidates.items():
        row = subjects[receipt["source_sha256"]]
        ident = row["packet_ref"]
        packet = packets.get(ident) if isinstance(ident, str) else None
        if not packet:
            continue
        delivered = book.read("research_delivery", packet["draft"])
        approved = book.read("research_decision", ident)
        if not (
            approved
            and delivered
            and approved["decision"] == "approved"
            and delivered["packet"] == ident
            and delivered["subject"] == ref(row)
            and instant(delivered["at"]) <= instant(at)
            and row
            == dict(packet["job"], by=packet["by"], available_at=delivered["at"], packet_ref=ident)
        ):
            continue
        expected = _receipt(row, approved, delivered["at"])
        if "statement_at" in receipt:
            draft = book.read("research_draft", packet["draft"])
            if not draft or not draft.get("replaces"):
                continue
            # The first financial refresh implementation used the reissue
            # clock. Correct only its exact receipt in this read projection.
            expected.update(statement_at=draft["at"], packet_at=packet["at"])
        if receipt == expected:
            updated = _statement_receipt(book, packet, approved, row, delivered["at"])
            if updated != receipt:
                upgraded[key] = updated
    return upgraded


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
        pending.extend((subject, _statement_receipt(book, packet, approved, subject, at)))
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
        from .lifecycle import span

        scope = ["decision", ref(packet)]
        with span(book, "check", scope) as checked:
            check(not book.read("research_delivery", key), "ALREADY_DELIVERED")
            book.send("research_decision", ref(packet), approved)
            if approved["decision"] == "approved":
                check_authority(book, book.read("research_draft", key), at)
            else:
                checked("paused", "held")
        with span(book, "handoff", scope) as delivery:
            subject = None
            if approved["decision"] == "approved":
                subject = _commit(book, packet, approved, at)
                if not subject:
                    delivery("waiting", "approval")
                    return
                delivery("completed", "sent")
            else:
                delivery("paused", "held")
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
                if m.get("updated_at"):
                    source["updated"] = m["updated_at"]
        items.append(source)
    detail["support"] = items
    return detail


def _edition(material):
    return material["channel"], material["source_url"], material.get("edition", material["id"])


def _blocked_editions(book, at, rows, current):
    """Bind each citation by message order. A first rejection may precede another source."""
    targets = {
        row["draft"]
        for row in rows
        if row.get("reason") == "SUBJECT_MISMATCH"
        and any(src["host_in_topics"] for src in row.get("support", []))
    }
    if not targets:
        return set()
    histories, stops = {}, {}
    for seq, topic, data in book.conn.execute(
        "SELECT seq,topic,body FROM messages WHERE topic IN ('research_status','research_material') "
        "AND at<=? ORDER BY seq",
        (instant(at).isoformat(timespec="microseconds"),),
    ):
        msg = decode(data)
        if topic == "research_material" and msg["mode"] == book.mode:
            histories.setdefault(msg["lead"], []).append((seq, _edition(msg)))
        elif msg.get("draft") in targets and msg["state"].get("reason") == "SUBJECT_MISMATCH":
            stops.setdefault(msg["draft"], seq)

    def matches(lead, stop):
        entries = histories.get(lead)
        if not entries or lead not in current:
            return False
        anchor = next((edition for seq, edition in reversed(entries) if seq < stop), entries[0][1])
        return _edition(current[lead]) == anchor

    return {
        row["draft"]
        for row in rows
        if row["draft"] in stops and all(matches(lead, stops[row["draft"]]) for lead in row["lead_refs"])
    }


def _topic_family(draft, row):
    """Same proposal, citations, findings and claims. Only domain labels may differ."""
    from .brief_material import published_time

    refs = []
    for item, src in zip(draft["references"], row["support"]):
        try:
            pub = instant(src["published"])
            if item.get("reported_date") and instant(published_time(item["reported_date"])) != pub:
                return None
        except ERRORS:
            return None
        reading = item.get("reading") or {}
        fields = {k: v for k, v in reading.items() if k != "domains"}
        refs.append(dict(item, reading=fields, reported_date=pub.isoformat(), edition=src["edition"]))
    return ref(
        [
            draft["mode"],
            draft["role"],
            draft["by"],
            draft["symbol"],
            draft["kind"],
            draft["proposal"],
            refs,
        ]
    )


def _review_display(rows, drafts, active, closed, at, originals_matched):
    """Read submitted summaries from the exact open Web packet, never from the raw body."""
    from ..news_routes import WEB
    from .research_evidence import _claims
    from .research_sources import reference
    from .source_rules import count_origins

    older = {}
    for row in rows:
        if row["draft"] in originals_matched:
            identity = _topic_family(drafts[row["draft"]], row)
            if identity:
                older.setdefault(identity, []).append(row)
    for row in rows:
        if row["status"] != "awaiting_review" or row.get("stage") != "editorial":
            continue
        key = row["draft"]
        draft = drafts[key]
        packet = active[key]
        if packet["role"] != "agent1" or packet["kind"] not in ("article", "indicator", "trend"):
            continue
        if not (
            ref(draft) == key
            and packet["draft"] == key
            and packet["stage"] == "editorial"
            and packet["mode"] == draft["mode"]
            and packet["production"] is False
            and packet["orders"] is False
            and instant(draft["at"]) <= instant(packet["at"]) <= instant(row["at"]) <= instant(at)
            and len(packet["articles"]) == len(row["support"]) == len(packet["materials"])
        ):
            continue
        for item, article, original in zip(row["support"], packet["articles"], packet["materials"]):
            if (
                _edition(original) in closed
                or original["channel"] != WEB
                or article["channel"] != WEB
                or not item.get("edition")
                or article.get("lead_ref") != item["lead"]
                or article.get("material_ref") != original["id"]
                or article.get("source_version") != item["edition"]
                or article.get("body_sha256") != original["body_sha256"]
                or article.get("source_url") != original["source_url"]
                or article.get("published_at") != item["published"]
                or article.get("updated_at") != item.get("updated")
                or article.get("updated_at") != original.get("updated_at")
                or article.get("body_seen_at") != original["body_seen_at"]
                or not instant(article["first_seen_at"]) <= instant(article["body_seen_at"])
                or not instant(article["available_at"]) <= instant(packet["at"])
            ):
                continue
            try:
                _claims(article)
            except ERRORS:
                continue
            link = reference(article["source_url"])
            if link:
                item["reading"] = dict(
                    reference=link,
                    publisher=article["publisher"],
                    original_publisher=article.get("original_publisher"),
                    source_event=article.get("source_event"),
                    title=article["title"],
                    first_seen=article["first_seen_at"],
                    body_seen=article["body_seen_at"],
                    first_knowable=article["first_knowable_at"],
                    submitted=packet["at"],
                    inherited=bool(
                        draft.get("replaces")
                        or (original.get("prior") and instant(draft["at"]) < instant(original["at"]))
                    ),
                    facts=article["facts"],
                    opinions=article["attributed_opinions"],
                    usable=False,
                )
        if packet["kind"] == "trend" and row["support"] and all(s.get("reading") for s in row["support"]):
            row["origin_count"] = count_origins(packet["articles"])
        if older and all(s.get("reading") for s in row["support"]):
            matches = [
                prev["draft"]
                for prev in older.get(_topic_family(draft, row), [])
                if instant(prev["created"]) < instant(row["created"])
            ]
            if matches:
                row["earlier_topics"] = matches


def queue(book, at, limit=100, *, lead_refs=(), show_readings=False, event_scope=None):
    # Aggregate while visiting all drafts, before the general queue's display limit.
    unfinished = {}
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
    active, closed = {}, set()
    revisions = {key: r for key, r, _ in book.rows("research_replacement", at)}
    if pending:
        from .financials import changed

        sheets = {x["symbol"]: x for _, x, _ in book.rows("financial_review", at)}
        # A final review closes the edition it actually saw. A new edition at the
        # same URL remains independently reviewable, even if the lead is reused.
        decided = {key: record["packet"] for key, record in completed.items()}
        if show_readings and revisions:
            for _, poll, _ in book.rows("research_poll", at):
                if poll["draft"] in revisions:
                    decided.setdefault(poll["draft"], poll["packet"])
        for _, packet, _ in book.rows("research_packet", at):
            key = packet["draft"]
            if key in pending and ref(packet) == pending[key]:
                active[key] = packet
            if show_readings and key in decided and ref(packet) == decided[key]:
                closed.update(_edition(item) for item in packet["materials"])
    counts = Counter()
    assigned = set()
    view_drafts = {}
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
            if (
                active.get(key, {}).get("materials") != proofs
                or changed(active[key], sheets)
                or any(
                    not m
                    or latest[m["channel"], m["source_url"]].get(
                        "edition", latest[m["channel"], m["source_url"]]["id"]
                    )
                    != m.get("edition", m["id"])
                    or (m.get("valid_until") and instant(m["valid_until"]) <= instant(at))
                    for m in proofs
                )
            ):
                info = dict(status="blocked", reason="DRAFT_SOURCE_CHANGED")
        counts[info["status"]] += 1
        if event_scope and draft["kind"] == "event" and draft["role"] == "agent3":
            symbol, start, cutoff = event_scope
            changed_at = revisions.get(key, completed.get(key, state))["at"]
            if (
                draft["symbol"] == symbol
                and draft["proposal"].get("symbol") == symbol
                and instant(changed_at) >= start
                and info["status"] != "superseded"
            ):
                stage = info["status"]
                if stage == "awaiting_review" and info.get("stage") == "poll":
                    stage = "final_review"
                if stage != "delivered" or instant(changed_at) > cutoff:
                    code = info.get("reason")
                    disclosure = draft["proposal"].get("document_id", "").startswith("sec-2.02:")
                    pair = ("refresh" if stage == "delivered" else stage, code, disclosure)
                    progress = unfinished.setdefault(pair, dict(count=0, at=changed_at))
                    progress["count"] += 1
                    if instant(changed_at) > instant(progress["at"]):
                        progress["at"] = changed_at
        if show_readings and len(rows) < limit:
            view_drafts[key] = draft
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
                    **(
                        {"method": draft["method"], "context": draft["context"]}
                        if "method" in draft
                        else {}
                    ),
                    kind=draft["kind"],
                    symbol=draft["symbol"],
                    lead_refs=refs,
                    created=draft["at"],
                    at=revisions.get(key, completed.get(key, state))["at"],
                )
            )
    from .result import paper_citations

    if show_readings and book.mode in ("local", "fixture"):
        _review_display(
            rows, view_drafts, active, closed, at, _blocked_editions(book, at, rows, originals)
        )
    papers = pending_papers(book, at, originals, latest, assigned, limit)
    paper_citations(book, papers, at)
    result = dict(counts=dict(counts), rows=rows, linked=linked, papers=papers)
    if event_scope:
        result["event_work"] = [
            dict(stage=stage, reason=code, disclosure=sec, **item)
            for (stage, code, sec), item in unfinished.items()
        ]
    return result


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
                status="awaiting_source"
                if code
                in {
                    "SOURCE_MATERIAL_REQUIRED",
                    "SEC_MATERIAL_REQUIRED",
                    "SEC_FILING_REQUIRED",
                    "SEC_ISSUER_UNLINKED",
                    "SEC_RELEASE_REQUIRED",
                }
                else "blocked",
                reason=code,
            )
        _status(book, key, at, state, seen.get(key))
    return queue(book, at)


class Courier:
    """Observe only pending, named receipts. Never let review processing hold up an open session."""

    def __init__(self):
        self.previous = None
        self.marker = None
        self.next_check = 0

    @staticmethod
    def _changes(book, at):
        # A receipt can become visible after a later sequence was already seen.
        row = book.conn.execute(
            "SELECT count(*),coalesce(max(seq),0) FROM messages WHERE topic IN "
            "('research_draft','research_material','financial_review','research_delivery','research_notes','selection',"
            "'direction_proposal','direction_choice','direction_handoff','company_census','company_roster',"
            "'direction_restart','direction_withdrawal','research_replacement') AND at<=?",
            (utc(at),),
        ).fetchone()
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

    @staticmethod
    def visible_state(book, at):
        """The review and news versions visible at this preview's input cutoff."""
        revision = book.conn.execute(
            "SELECT count(*),coalesce(max(seq),0) FROM messages WHERE topic IN "
            "('research_delivery','research_replacement','financial_review','research_notes') AND at<=?",
            (utc(at),),
        ).fetchone()
        return revision, tuple(Feed(book).marker(at))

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

        before = self.visible_state(book, at)
        advance(book, at)
        after = self.visible_state(book, at)
        previous = before if self.marker is None else self.marker
        self.previous = signature
        self.marker = after
        return previous != after
