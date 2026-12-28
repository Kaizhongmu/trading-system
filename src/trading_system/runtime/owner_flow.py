"""Reviewed directions go to Agent 2. Only the owner can freeze a company roster.

Only Communicate writes these messages. The current proposal can expire or be
replaced without ever replacing the last explicitly chosen company roster.
"""
from __future__ import annotations

from contextlib import closing, nullcontext
from datetime import timedelta

from ..core import ET, check, instant
from .book import ticker
from .inputs import Feed
from .lifecycle import span
from .research_evidence import direction_start, packet_reference as _version, ref, register
from .research_market import indicators
from .research_policy import ResearchPolicy


def discovery_settings():
    """An empty desk can discover directions. This is never a stock selection."""
    from .book import WEIGHTS

    return dict(symbol=None, category="", peers=[], weeks=3, weights=WEIGHTS.copy())


def _send(book, topic, data):
    version = ref([topic, data])
    row = dict(data, version=version)
    if not book.read(topic, version):
        book.send(topic, version, row)
    return row


def _notice(book, at, status, version):
    if not book.read("desk_notice", version):
        book.send("desk_notice", version, dict(at=at, status=status, subject=version, channel="desk"))


def _due(at, weeks):
    return (instant(at).astimezone(ET) + timedelta(weeks=weeks)).isoformat()


def _pinned(book, topic, at):
    row = book.latest(topic, at) or {}
    version = row.get("version")
    if (version and version == ref([topic, {k: v for k, v in row.items() if k != "version"}])
            and row == book.read(topic, version)):
        return row
    return {}


def _context(book, settings, at):
    restart = (book.latest("direction_restart", at) or {}).get("version")
    proposal = _pinned(book, "direction_proposal", at)
    if proposal.get("restart") != restart or proposal.get("weeks") != settings["weeks"]:
        proposal = {}
    # Earlier signed subsets stay authoritative for their original edition.
    # The compatibility field 'choice' can also carry a system handoff pin.
    choice = {}
    if proposal:
        historic = _pinned(book, "direction_choice", at)
        handoff = _pinned(book, "direction_handoff", at)
        refs = sorted(t["ref"] for t in proposal["directions"])
        if (historic.get("proposal") == proposal["version"] and historic.get("directions")
                and set(historic["directions"]) <= set(refs)):
            choice = historic
        elif (handoff.get("proposal") == proposal["version"] and refs
              and handoff.get("actor") == "communicate" and handoff.get("directions") == refs
              and instant(proposal["at"]) <= instant(handoff["at"])
              and not _expired(proposal, handoff["at"])):
            choice = handoff
    census = _pinned(book, "company_census", at)
    if not choice or census.get("choice") != choice["version"]:
        census = {}
    roster = book.latest("company_roster", at) or {}
    return restart, proposal, choice, census, roster


def _known(book, at, settings, *, publish=False):
    from .research import _directions

    weeks = settings["weeks"]
    registered = register(
        Feed(book).records("news", at), at=at, start=direction_start(at, weeks)
    )
    news, evidence, timeline, jobs, _, errors = registered
    if publish:
        from .discovery_sources import coverage
        from .search_index import visible_news

        summary = coverage(book, at, weeks, registered=registered)
        # This is the discovery window, independent of Agent 3's overnight window.
        # Keep only the selected register projection, never the submitted raw material.
        items = list(visible_news(r for r in news if r["in_window"] and r["latest"]))
        fingerprint = ref([{k: v for k, v in summary.items() if k != "at"}, items])
        previous = book.latest("discovery_sources", at)
        if not previous or previous["fingerprint"] != fingerprint:
            _send(book, "discovery_sources", dict(
                at=at, fingerprint=fingerprint, weeks=weeks, coverage=summary, news=items,
            ))
    metrics = [
        row for row in indicators(jobs["indicator"], evidence, errors)
        if row.get("purpose", "measurement") == "measurement"
    ]
    # Broad approved coverage, never filtered by the single chart symbol or its peers.
    trends, _ = _directions(
        at, weeks, evidence, jobs["trend"], metrics, ResearchPolicy(**settings.get("research", {})),
        errors, {}, set()
    )
    return trends, evidence, timeline, jobs


def _current(proposal, known):
    if not proposal or not proposal.get("directions"):
        return False
    # A reviewed source job alone may still fail cross-checking or be too old.
    # Recheck the substantive fields, ignoring only the current display rank/clock.
    def content(row):
        return {k: v for k, v in row.items() if k not in {"rank", "assessed_at"}}

    trends, evidence, _, _ = known
    assessed = {r["ref"]: content(r) for r in trends}
    return all(
        assessed.get(t["ref"]) == content(t) and set(t["article_refs"]) <= evidence.keys()
        for t in proposal["directions"]
    )


def _profiles(groups):
    for group in groups:
        yield from group["companies"]


def _selected(proposal, choice):
    ids = set(choice.get("directions", ()))
    return [t for t in proposal.get("directions", ()) if t["ref"] in ids]


def _after_restart(book, known, since, at):
    """An old assessment does not become a new one when its reviewer replies."""
    trends, evidence, timeline, jobs = known
    packets = {}
    inputs = [*jobs["trend"], *jobs["indicator"]]
    if any(row.get("packet_ref") for row in inputs):
        packets = {ref(p): p for _, p, _ in book.rows("research_packet", at)}

    def new(row):
        if not row.get("packet_ref"):
            return instant(row["available_at"]) > since
        packet = packets.get(row["packet_ref"])
        if (not isinstance(packet, dict) or packet.get("role") != "agent1"
                or not _version(packet.get("draft"))):
            return False
        draft = book.read("research_draft", packet["draft"])
        return bool(draft and ref(draft) == packet["draft"] and instant(draft["at"]) > since
                    and instant(draft.get("context", {}).get("cutoff", draft["at"])) > since)

    ready = {j["ref"] for j in jobs["trend"] if new(j)}
    # A computed trend can use the original history but needs a fresh measurement.
    observations = [j for j in jobs["indicator"] if new(j) and j.get("purpose", "measurement") == "measurement"]
    for trend in trends:
        if not trend.get("observations"):
            continue
        if any(j["category"] == trend["category"] and j["symbol"] == trend["scope"]
               and j["metric"] in trend["drivers"] and set(j["article_refs"]) <= set(trend["article_refs"])
               for j in observations):
            ready.add(trend["ref"])
    return [t for t in trends if t["ref"] in ready], evidence, timeline, jobs


def _census_inputs(book, at, proposal, choice, jobs):
    """Identical pins at census construction, request reservation, and review."""
    # Status receipts apply across research batches. Only scoring is scoped
    # to this choice. Keep the shared register intact for other consumers.
    requested = {j["packet_ref"] for j in jobs["company"] if _version(j.get("packet_ref"))}
    profile_packets = {}
    if requested:
        directories = {}
        for row in jobs["directory"]:
            if isinstance(row.get("trend_ref"), str):
                directories.setdefault(row["trend_ref"], []).append(row["ref"])
        for _, packet, _ in book.rows("research_packet", at):
            context = packet.get("context", {})
            if (not isinstance(context, dict) or context.get("manual") or context.get("choice") != choice["version"]
                    or context.get("proposal") != proposal["version"]):
                continue
            key = ref(packet)
            directions = context.get("directions")
            pinned = context.get("directories")
            if (key in requested and type(directions) is list and directions
                    and type(pinned) is dict
                    and all(isinstance(d, str) and d in choice["directions"]
                            and directories.get(d) == [pinned.get(d)] for d in directions)):
                profile_packets[key] = sorted(set(directions))
    pins = sorted(
        [k, r["ref"], r["reviewed_at"]] for k in ("directory", "listing", "company", "retired_stops")
        for r in jobs.get(k, ())
    )
    return ref([choice["version"], pins, profile_packets]), profile_packets


def _census(book, settings, at, proposal, choice, known, previous):
    from .company_census import build

    _, evidence, timeline, jobs = known
    selected = _selected(proposal, choice)
    stamp, profile_packets = _census_inputs(book, at, proposal, choice, jobs)
    if previous and previous["inputs"] == stamp and not _expired(previous, at):
        return previous
    # This is Agent 2's local directory and scoring work. A subscription request
    # has its own run and must independently pass the outbound permission checks.
    with span(book, "agent2", ["census", book.job]) as agent:
        with span(book, "census", book.job) as outcome:
            result = build(dict(settings, weights=choice["weights"]), selected, evidence, jobs, timeline, at,
                           mode=book.mode, profile_packets=profile_packets)
            census = _publish_census(book, at, choice, stamp, result)
            reason = {"awaiting-directory": "directory", "awaiting-profiles": "profiles",
                      "awaiting-company-selection": "owner"}[census["status"]]
            outcome("waiting", reason)
        if reason != "owner":
            agent("waiting", reason)
        elif census["needed"] or any(not r.get("score_version") for r in _profiles(census["groups"])):
            agent("waiting", "profiles")
        return census


def _publish_census(book, at, choice, stamp, result):
    groups = result["groups"]
    rows = list(_profiles(groups))
    # Check the actual profile and score outputs before offering choices.
    # An eligible source does not imply that every score is available.
    profiles = any(r.get("source_version") for r in rows)
    with span(book, "profiles", book.job) if profiles else nullcontext() as outcome:
        eligible = sorted({
            r["symbol"] for r in rows if r.get("source_version") and r.get("status") == "active"
            and not r.get("start")
        })
        needed = sorted({
            r["symbol"] for r in rows if not r.get("source_version") or r.get("missing_fields")
        } | (set(result["symbols"]) - set(eligible)))
        if outcome and (needed or any(not r.get("score_version") for r in rows)):
            outcome("waiting", "profiles")
    until = [
        r["valid_until"] for r in [*groups, *rows]
        if r.get("valid_until") and instant(r["valid_until"]) > instant(at)
    ]
    status = ("awaiting-directory" if not result["complete"] else
              "awaiting-profiles" if not eligible else "awaiting-company-selection")
    result.update(
        at=at, choice=choice["version"], inputs=stamp, status=status, needed=needed,
        eligible=eligible if result["complete"] else [],
        expires_at=min(until, key=instant) if until else None,
    )
    census = _send(book, "company_census", result)
    if census["status"] == "awaiting-company-selection":
        _notice(book, at, census["status"], census["version"])
    return census


def _expired(row, at):
    return bool(row.get("expires_at") and instant(at) >= instant(row["expires_at"]))


def _retired(book, proposal, at):
    withdrawn = book.latest("direction_withdrawal", at)
    return bool(withdrawn and proposal and withdrawn["proposal"] == proposal["version"])


def _later_decision(book, at):
    """Called under the same writer lock as a new decision, even after a clock reset."""
    return book.conn.execute(
        """SELECT 1 FROM messages WHERE at>? AND topic IN (
            'direction_restart','direction_proposal','direction_withdrawal',
            'direction_choice','direction_handoff','company_census','company_roster','owner_receipt'
        ) LIMIT 1""", (instant(at).isoformat(timespec="microseconds"),),
    ).fetchone() is not None


def _handoff(book, settings, at, proposal, known):
    """One atomic, system-authored handoff and first census per reviewed edition."""
    check(_current(proposal, known) and not _expired(proposal, at)
          and not _retired(book, proposal, at), "DIRECTION_CHANGED")
    with span(book, "directions", book.job) as outcome:
        row = _send(book, "direction_handoff", dict(
            at=at, actor="communicate", proposal=proposal["version"], weights=settings["weights"],
            directions=sorted(t["ref"] for t in proposal["directions"]),
        ))
        _notice(book, at, "handed-to-agent2", row["version"])
        outcome("completed", "sent")
    _census(book, settings, at, proposal, row, known, {})


def advance(book, settings, at):
    """Run at intake/preview, inside its transaction. Never dispatch a model here."""
    if book.mode not in ("local", "fixture"):
        return
    check(book.job, "OWNER_TRANSACTION")
    if _later_decision(book, at):
        return
    restart, proposal, choice, census, roster = _context(book, settings, at)
    closed = census and roster.get("census") == census["version"]
    known = _known(book, at, settings, publish=True)
    if closed and not _expired(proposal, at):
        return
    if proposal and not _expired(proposal, at) and not _retired(book, proposal, at):
        if _current(proposal, known):
            if choice:
                _census(book, settings, at, proposal, choice, known, census)
            elif proposal["status"] == "awaiting-owner-selection":
                # An old, still open proposal needs a fresh check on a writer run.
                # Reading the page or an old choice receipt never initiates work.
                _handoff(book, settings, at, proposal, known)
            return
        _send(book, "direction_withdrawal", dict(at=at, proposal=proposal["version"]))
    cutoffs = [instant(book.read("direction_restart", restart)["at"])] if restart else []
    if _expired(proposal, at):
        cutoffs.append(instant(proposal["expires_at"]))
    if cutoffs:
        known = _after_restart(book, known, max(cutoffs), at)
    if not known[0]:
        return
    with span(book, "agent1", ["assessment", book.job]), span(book, "discovery", book.job):
        row = _send(book, "direction_proposal", dict(
            at=at, restart=restart, weeks=settings["weeks"], expires_at=_due(at, settings["weeks"]),
            directions=known[0], status="reviewed",
        ))
        _notice(book, at, row["status"], row["version"])
    _handoff(book, settings, at, row, known)


def _search_due(book, at, weeks, restart, proposal):
    # A failed search and a reservation alone never advance the three-week clock.
    threshold = (book.latest("direction_restart", at) or {}).get("at") if restart else None
    if proposal and not _expired(proposal, at) and not _retired(book, proposal, at):
        return False, proposal["expires_at"]
    for _, row, _ in book.rows("research_notes", at, descending=True):
        if threshold and instant(row["at"]) <= instant(threshold):
            break
        if threshold and row.get("context", {}).get("cutoff") and instant(row["context"]["cutoff"]) <= instant(threshold):
            continue
        if row.get("role") == "agent1" and row.get("items"):
            next_at = _due(row["at"], weeks)
            if instant(next_at) > instant(at):
                return False, next_at
            break
    return True, None


def _view(book, settings, at):
    restart, proposal, choice, census, roster = _context(book, settings, at)
    due, next_at = _search_due(book, at, settings["weeks"], restart, proposal)
    closed = bool(census and roster.get("census") == census["version"])
    if _retired(book, proposal, at):
        status = "withdrawn"
    elif _expired(proposal, at):
        status = "expired"
    elif closed:
        status = "tracking"
    elif _expired(census, at):
        status = "awaiting-directory"
    elif census:
        status = census["status"]
    else:
        status = "awaiting-evidence"
    automatic = choice.get("actor") == "communicate"
    revision = ref([restart, *(x.get("version") for x in (proposal, choice, census, roster)),
                    settings["weeks"], status])
    return dict(
        revision=revision, restart=restart, status=status, weeks=settings["weeks"], due=due, next_at=next_at,
        proposal=proposal.get("version"), proposed_at=proposal.get("at"),
        expires_at=proposal.get("expires_at"), directions=proposal.get("directions", []),
        choice=choice.get("version"), selected=choice.get("directions", []),
        automatic=automatic, handoff=choice.get("version") if automatic else None,
        census=census.get("version"), groups=census.get("groups", []),
        eligible=census.get("eligible", []) if status == "awaiting-company-selection" else [],
        needed=census.get("needed", []) if not closed else [],
        census_expires_at=census.get("expires_at"), roster=roster.get("version"),
        members=roster.get("members", []), gaps=census.get("gaps", []),
        company_versions=roster.get("company_versions", {}),
    )


def clearance(book, settings, at):
    row = _view(book, settings, at)
    # A historical display is fine, an outbound request on an older mandate is not.
    if _later_decision(book, at):
        return dict(
            due=False, restart=None, proposal=None, choice=None, selected=[], roster=None,
            members=[], needed=[], company_versions={}, direction_refs={}, directory_refs={},
            gaps=["OWNER_CLOCK_ROLLBACK"],
        )
    enabled = row["status"] in ("awaiting-profiles", "awaiting-company-selection")
    groups = row["groups"] if enabled else []
    selected = [t for t in row["directions"] if enabled and t["ref"] in row["selected"]]
    if selected:
        known = _known(book, at, settings)
        _, proposal, choice, census, _ = _context(book, settings, at)
        if (not _current(dict(directions=selected), known)
                or census.get("version") != row["census"] or not choice
                or _expired(census, at)
                or _census_inputs(book, at, proposal, choice, known[3])[0] != census["inputs"]):
            selected, groups = [], []
            row["gaps"] = [*row["gaps"], "CENSUS_RECHECK_REQUIRED"]
    scope = {}
    for group in groups:
        for symbol in group["included"]:
            scope.setdefault(symbol, set()).add(group["trend_ref"])
    return dict(
        due=row["due"], restart=row["restart"], proposal=row["proposal"], choice=row["choice"] if selected else None,
        selected=selected, roster=row["roster"], members=row["members"],
        needed=row["needed"] if selected else [], company_versions=row["company_versions"],
        direction_refs={s: sorted(refs) for s, refs in scope.items()},
        directory_refs={g["trend_ref"]: g["directory_ref"] for g in groups},
        gaps=row["gaps"],
    )


def refresh(book, at):
    """Advance public research without ever manufacturing a stock or a price plan."""
    if book.mode not in ("fixture", "local"):
        return
    settings = book.latest("selection", at) or discovery_settings()
    book.once("discovery/" + at, at, lambda: advance(book, settings, at))


def _pending(book, at, weeks, handoff):
    """Preview only. Original versions must still match the desk's review queue."""
    from .search_index import visible_notes

    start = direction_start(at, weeks)
    restart = book.latest("direction_restart", at)
    since = instant(restart["at"]) if restart else None
    rows = handoff.get("rows", [])
    stale = {r["draft"] for r in rows if r["status"] not in ("awaiting_source", "pending", "awaiting_review")}
    for r in rows:
        if (r["role"] != "agent1" or r["kind"] != "trend" or r["status"] != "awaiting_review"
                or instant(r["created"]) < start or not r.get("support")
                or not all(s.get("reading") and s.get("published")
                           and instant(s["published"]) >= start for s in r["support"])):
            continue
        draft = book.read("research_draft", r["draft"])
        if not draft or ref(draft) != r["draft"]:
            continue
        if since and instant(draft.get("context", {}).get("cutoff", draft["at"])) <= since:
            continue
        matches = [s["reading"] for s in r["support"]]
        if len(matches) != len(draft["proposal"]["sources"]):
            continue
        yield dict(
            at=r["at"], status="unreviewed", packet=r["packet"], role="agent1",
            overview="已核对原件版本，等待独立复核。", gaps=[], origin_count=r.get("origin_count"),
            trends=[dict(draft["proposal"], sources=list(range(len(matches))))],
            items=[dict(
                title=m["title"], publisher=m["publisher"], url=m["reference"]["url"],
                date=s["published"], finding=" ".join(m["facts"]), limitation="尚未获准交接给公司研究",
                opinions=m["opinions"], first_seen=m["first_seen"], body_seen=m["body_seen"],
                original_publisher=m.get("original_publisher"), source_event=m.get("source_event"),
                edition=s["edition"],
            ) for s, m in zip(r["support"], matches)],
        )
        stale.add(r["draft"])
    for _, note, _ in book.rows("research_notes", at, descending=True, after=start.isoformat()):
        if note.get("role") != "agent1":
            continue
        if since and instant(note.get("context", {}).get("cutoff", note["at"])) <= since:
            break
        # A note is never a receipt, or a second independent confirmation of its own draft.
        pending = {r["draft"] for r in rows if r["kind"] == "trend" and r["draft"] not in stale}
        if not pending.intersection(note.get("drafts", ())):
            break
        proposals = [book.read("research_draft", key)["proposal"]
                     for key in note["drafts"] if key in pending]
        yield from visible_notes([dict(
            at=note["at"], role="agent1", status="unreviewed", items=note["items"],
            overview="仅有检索线索，原件尚未齐全。", gaps=note.get("gaps", []), trends=proposals,
        )])
        break


def project(book, settings, at, *, handoff=None):
    row = _view(book, settings, at)
    row.pop("company_versions")
    row["last_night"] = book.latest("roster_night", at)
    row["last_use"] = book.latest("roster_consumed", at)
    source = book.latest("discovery_sources", at)
    if source and source["weeks"] == row["weeks"]:
        row.update(coverage=source["coverage"], news=source["news"])
    row["pending"] = list(_pending(book, at, row["weeks"], handoff or {}))
    for group in row["groups"]:
        # Include the reasons behind actual candidates, not a second full directory.
        source = group.pop("classification", {})
        group["classification"] = {
            name: {k: source[name][k] for k in ("reason", "source_ref")}
            for name in group["included"] if name in source
        }
    return row


PREVIEW_INDEX = "方向研究预览.json"


def saved_drafts(archive, at):
    """Read only explicitly pinned public Web drafts from a separate, stockless study."""
    from ..core import decode
    from ..shadow_exchange import private_dir, private_read
    from .book import Book
    from .briefs import queue

    index = private_dir(archive) / PREVIEW_INDEX
    check(index.lstat().st_size <= 4096, "PREVIEW_SIZE")
    pin = decode(private_read(index))
    check(type(pin) is dict and pin.keys() == {"as_of", "packets"}
          and type(pin["packets"]) is list and 0 < len(pin["packets"]) <= 20
          and all(_version(k) for k in pin["packets"]), "PREVIEW_INDEX")
    cutoff = pin["as_of"]
    check(type(cutoff) is str and instant(cutoff) <= instant(at), "FUTURE_PREVIEW")
    # No path, company, ticker, study selection or query comes from the browser.
    day = instant(cutoff).astimezone(ET).strftime("%Y%m%d")
    store = private_dir(archive / ("自主发现-" + day))
    with closing(Book(private_dir(store / "local"), "local", readonly=True)) as book:
        book.conn.execute("BEGIN")
        book.verify()
        check(book.selection_revision() == "empty"
              and not book.latest("company_roster", at), "PREVIEW_SCOPE")
        settings = discovery_settings()
        # A subsequent withdrawal, revision or review closes the pinned draft.
        active = queue(book, at, show_readings=True)
        rows = {r["packet"]: r for r in _pending(book, at, settings["weeks"], active)
                if r.get("packet") and instant(r["at"]) <= instant(cutoff)}
        check(set(pin["packets"]) <= rows.keys() and len(set(pin["packets"])) == len(pin["packets"]),
              "PREVIEW_CHANGED")
        return dict(as_of=cutoff, pending=[rows[k] for k in pin["packets"]], read_only=True)


def _confirm(book, settings, body, at):
    view = _view(book, settings, at)
    _, proposal, choice, census, _ = _context(book, settings, at)
    if "restart" in body:
        check(body["restart"] == view["revision"], "CHOICE_CHANGED")
        return _send(book, "direction_restart", dict(at=at, previous=view["revision"]))
    check(view["status"] == "awaiting-company-selection", "CHOICE_CHANGED")
    known = _known(book, at, settings)
    check(_current(proposal, known), "CHOICE_CHANGED")
    check(body["census"] == census["version"], "CHOICE_CHANGED")
    current = _census(book, settings, at, proposal, choice, known, census)
    check(current == census, "CHOICE_CHANGED")
    members = body["symbols"]
    check(set(members) <= set(census["eligible"]), "INELIGIBLE_COMPANY")
    # A source can be scored against different peers. Bind the score when
    # available, otherwise the reviewed (as yet unscored) profile itself.
    options = {s: {} for s in members}
    for row in _profiles(census["groups"]):
        symbol = row["symbol"]
        if (symbol not in options or row.get("status") != "active" or row.get("start") is not False
                or not _version(row.get("source_version"))):
            continue
        token = row.get("score_version")
        if token is None:
            token = row["source_version"]
        if _version(token):
            options[symbol].setdefault(token, []).append(row)
    profiles = {}
    for symbol, matches in options.items():
        check(matches, "INELIGIBLE_COMPANY")
        token = body.get("profiles", {}).get(symbol)
        if token is None:
            check(len(matches) == 1, "COMPANY_CATEGORY_REQUIRED")
            token = next(iter(matches))
        check(token in matches, "COMPANY_PROFILE")
        row, *duplicates = matches[token]
        check(all(other == row for other in duplicates), "COMPANY_PROFILE_CONFLICT")
        profiles[symbol] = row
    with span(book, "roster", book.job):
        return _send(book, "company_roster", dict(
            at=at, census=census["version"], choice=choice["version"], proposal=proposal["version"],
            members=members, company_versions={s: r["source_version"] for s, r in profiles.items()},
            profiles=profiles, effective="next_night", production=False,
        ))


def decide(book, body, clock, expected):
    """Same-origin desk only. Check the exact batch under the journal's writer lock."""
    check(book.mode in ("local", "fixture") and type(body) is dict, "OWNER_MODE")
    if set(body) == {"restart"}:
        key, items = "restart", None
    elif set(body) == {"proposal", "directions"}:
        key, items = "proposal", "directions"
    else:
        check(set(body) in ({"census", "symbols"}, {"census", "symbols", "profiles"}), "OWNER_REQUEST")
        key, items = "census", "symbols"
    check(_version(body[key]), "OWNER_VERSION")
    if items:
        values = body[items]
        check(type(values) is list and values and all(type(v) is str for v in values)
              and len(set(values)) == len(values), "OWNER_VALUES")
        if items == "symbols":
            for value in values:
                ticker(value)
            profiles = body.get("profiles", {})
            check(type(profiles) is dict and profiles.keys() <= set(values)
                  and all(_version(v) for v in profiles.values()), "OWNER_PROFILES")
            if not profiles:
                body = dict(census=body["census"], symbols=values)
        body = dict(body, **{items: sorted(values)})
    request = ref(body)
    job = "owner/" + request
    if items == "directions":
        # Old retries may retrieve their own receipt. Never manufacture a new one.
        receipt = book.read("owner_receipt", request)
        check(book.has(job) and receipt and receipt.get("action") == "proposal", "OWNER_REQUEST")
        return receipt

    def save():
        at = clock().astimezone(ET).isoformat()
        check(not _later_decision(book, at), "CHOICE_CHANGED")
        book.advance(at)
        check(expected == book.selection_revision() == book.selection_revision(at), "CHOICE_CHANGED")
        receipt = _confirm(book, book.latest("selection", at) or discovery_settings(), body, at)
        book.send("owner_receipt", request, dict(
            at=at, request=request, version=receipt["version"], action=key,
            effective=receipt.get("effective", "research"),
        ))

    if not book.has(job):
        try:
            book.once(job, clock().astimezone(ET).isoformat(), save)
        except ValueError as exc:
            if str(exc) != "JOB_CLOCK_CONFLICT" or not book.has(job):
                raise
    return book.read("owner_receipt", request)
