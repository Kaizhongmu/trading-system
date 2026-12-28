"""Daily 23:59 ET report on the owner's frozen companies; no role or broker calls."""
from __future__ import annotations

from ..core import check, instant
from .after_hours import for_research
from .research_evidence import packet_reference, ref


def _review(row, roster, cutoff):
    frozen = roster["profiles"]
    live = {c["symbol"]: c for c in row["companies"]}
    held = []
    if (
        row["roster"] != roster["version"]
        or set(frozen) != set(live)
        or len(live) != len(row["companies"])
        or {r["symbol"] for r in row["observations"]} != set(frozen)
        or any(set(r["symbols"]) - frozen.keys() for r in row["events"])
        or any(
            any(c.get(k) != frozen[name].get(k) for k in
                ("scores", "source_version", "score_version", "rank", "total", "weights"))
            for name, c in live.items()
        )
    ):
        held.append("FROZEN_RANK_CHANGED")
    review = row["review"]
    if not review["allow_prior"] or review["status"] not in ("ready", "degraded"):
        held.append("AGENT3_BLOCKED")
    if (row["at"] != cutoff or review["reviewed_at"] != cutoff
            or review["release_ref"] != ref([row[k] for k in
                                            ("events", "observations", "companies", "quality")])):
        held.append("AGENT3_RELEASE")
    return held


def run(engine, task, at):
    book, cutoff = engine.b, task.when.isoformat()
    roster = book.latest("company_roster", cutoff)
    if not roster:
        return dict(status="WAITING_OWNER", gaps=["NO_FROZEN_ROSTER"])
    settings = book.latest("selection", cutoff)
    key = roster["version"]
    check(key == ref(["company_roster", {k: v for k, v in roster.items() if k != "version"}]),
          "ROSTER_CHANGED")
    if not settings:
        # Do not select the first company, invent benchmark IDs or issue a handoff.
        result = dict(
            at=at, cutoff=cutoff, target=task.target, roster=key, symbols=roster["members"],
            delivered=False, events=None, status="ROSTER_SETTINGS_REQUIRED",
            gaps=["ROSTER_SETTINGS_REQUIRED"],
        )
        book.send("roster_night", cutoff, result)
        return result
    prior = book.latest("roster_report/" + key, cutoff)
    previous = book.read("research", prior["research"]) if prior else None
    from .lifecycle import activity

    with activity("agent3") as result:
        row = _analyze(engine, task, settings, roster, previous)
        report = engine._remember("research", row)
        subject = dict(roster=key, cutoff=cutoff, target=task.target, at=at, research=report)
        book.send("roster_report/" + key, cutoff, subject)
        if row["review"]["status"] == "blocked":
            result("paused", "held")
        elif not row["event_delta"]:
            result("completed", "no_update")
    with activity("check") as checked:
        held = _review(row, roster, cutoff)
        review = dict(subject, release=row["review"]["release_ref"], holds=held,
                      decision="return" if held else "research_only")
        book.send("roster_review", cutoff, review)
        if held:
            checked("paused", "held")
    with activity("handoff") as handoff:
        if not held:
            message = dict(subject, review=ref(review), release=review["release"])
            book.send("roster_handoff", cutoff, message)
            book.send("roster_gate", cutoff, dict(subject, handoff=ref(message)))
        else:
            book.send("roster_rework", cutoff, dict(subject, holds=held, tasks=row["tasks"]))
        handoff("paused", "held") if held else handoff("completed", "sent")
    result = dict(
        subject, delivered=not held, status="AGENT3_BLOCKED" if held else "AGENT3_REVIEWED",
        gaps=sorted(set(held + row["gaps"])), symbols=roster["members"],
        events=len(row["event_delta"]), usable=len(row["events"]),
        observations=len(row["observations"]), coverage=row["quality"]["coverage"],
    )
    book.send("roster_night", cutoff, result)
    return result


def received(book, task, settings, base):
    """A v2 can only inherit the precise v1 mandate, never a new morning choice."""
    cutoff = task.when.isoformat()
    if base is not None:
        cutoff = base.get("roster_cutoff")
        if not cutoff:
            return None, None
    roster = book.latest("company_roster", cutoff)
    if not roster:
        return None, None
    key = roster["version"]
    if settings["symbol"] not in roster["members"]:
        return None, "OUTSIDE_FROZEN_ROSTER"
    gate = book.read("roster_gate", cutoff)
    receipt = book.read("roster_handoff", cutoff)
    review = book.read("roster_review", cutoff)
    if not (gate and receipt and review):
        return None, "AGENT3_BLOCKED" if review else "NO_AGENT3_HANDOFF"
    if (
        receipt["review"] != ref(review) or gate["handoff"] != ref(receipt)
        or review["decision"] != "research_only" or review["holds"]
        or (base and base["roster"] != key)
        or any(
            x["target"] != task.target or x["cutoff"] != cutoff or x["roster"] != key
            or x["research"] != gate["research"] or instant(x["at"]) > instant(book.at)
            for x in (gate, receipt, review)
        )
    ):
        return None, "AGENT3_RELEASE"
    report = book.read("research", gate["research"])
    if (
        not report or ref(report) != gate["research"] or report["selection_ref"] != ref(settings)
        or review["release"] != report["review"]["release_ref"]
        or _review(report, roster, cutoff)
    ):
        return None, "AGENT3_RELEASE"
    return report, None


def _analyze(engine, task, settings, roster, previous):
    """Night and pre-open share the same roster and packet admission rules."""
    from .research import analyze

    book, cutoff, key = engine.b, task.when.isoformat(), roster["version"]
    records = engine.feed.records("news", cutoff)
    # Do not reuse a packet from a one-off manual lookup or a previous mandate.
    packets = None

    def relevant(envelope):
        nonlocal packets
        row = envelope.get("record", envelope) if envelope.get("kind") in ("news", "source_gap") else envelope
        if not isinstance(row, dict) or row.get("kind") not in (
            "event", "structure", "upcoming", "weak", "indicator"
        ):
            return True
        packet = row.get("packet_ref")
        if not packet_reference(packet):
            # The shared register will count and reject every malformed ref.
            # Do not look it up here, or drop valid older rows with no such key.
            return True
        if packets is None:
            packets = {ref(p): p for _, p, _ in book.rows("research_packet", cutoff)}
        source = packets.get(packet)
        if not isinstance(source, dict):
            return False
        if row["kind"] == "indicator" and source.get("role") == "agent1":
            return True
        context = source.get("context")
        return (source.get("role") == "agent3" and isinstance(context, dict)
                and not context.get("manual") and context.get("roster") == key)

    records = [r for r in records if relevant(r)]
    panel = engine.feed.panel(settings, cutoff, task.target, only=[
        *roster["members"], settings["market"], settings["sector"]
    ])
    return analyze(
        settings=settings, at=cutoff, target=task.target, calendar=engine.calendar,
        panel=for_research(engine.feed, panel, cutoff), records=records,
        previous=previous, frozen=roster,
    )


def recheck(engine, task, settings, handed):
    """Only the mandate is inherited. Re-register evidence at the scheduled cutoff."""
    roster = engine.b.read("company_roster", handed["roster"])
    from .lifecycle import activity

    with activity("agent3") as result:
        row = _analyze(engine, task, settings, roster, handed)
        if row["review"]["status"] == "blocked":
            result("paused", "held")
    with activity("check") as checked:
        held = _review(row, roster, task.when.isoformat())
        if held:
            checked("paused", "held")
    return row, held
