"""A process-local scheduler. No login item, system task or broker connection."""
from __future__ import annotations

from datetime import date, timedelta
from http.client import HTTPConnection, HTTPException
import re
import signal
import threading

from ..core import check, decode, digest, instant
from .book import Book
from .clock import DAY, date_at, et
from .desk import server
from .engine import Engine
from .workspace import inbox, intake, lock, now, private, snapshot, stamp


def contact(port, stop=False, *, workspace=None, ready=False):
    """Only a refused connection means stopped. Verify the workspace again before POST."""
    conn = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("GET", "/api/status")
        resp = conn.getresponse()
        check(resp.status == 200, "PORT_OCCUPIED")
        try:
            data = decode(resp.read(16384))
        except ValueError as exc:
            raise ValueError("PORT_OCCUPIED") from exc
        token = data.pop("token", None)
        check(
            data.get("service") == "trading-research"
            and isinstance(data.get("workspace"), str)
            and isinstance(token, str)
            and re.fullmatch("[0-9a-f]{64}", token),
            "PORT_OCCUPIED",
        )
        check(workspace is None or data["workspace"] == workspace, "DIFFERENT_WORKSPACE")
        if ready and not stop:
            # This is the same read the landing page performs. A healthy
            # control port alone cannot detect a broken result reader.
            conn.close()
            conn = HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                check("current_view" not in data or data["current_view"] is True, "DESK_UNAVAILABLE")
                current = data.get("current_view") is True
                conn.request("GET", "/api/desk?view=current" if current else "/api/desk?")
                desk = conn.getresponse()
                check(desk.status == 200, "DESK_UNAVAILABLE")
                page = decode(desk.read(32 * 1024 * 1024))
                check(
                    type(page) is dict
                    and page.get("token") == token
                    and isinstance(page.get("service"), dict)
                    and "run" not in page
                    and page.get("mode") in ("local", "fixture")
                    and page["service"].get("current_view") is data.get("current_view")
                    and (
                        not current
                        or (page.get("view") == "current" and "report" in page and page["report"] is None)
                    )
                    and page.get("mode") == data["mode"]
                    and page["service"]["workspace"] == data["workspace"]
                    and isinstance(page["research"], dict)
                    and instant(page["as_of"]),
                    "DESK_UNAVAILABLE",
                )
                # The worker may have finished starting during this read.
                for key in ("status", "refreshed_at", "next", "job", "refreshing_daily", "error"):
                    if key in page["service"]:
                        data[key] = page["service"][key]
                data["desk_read_at"] = page["as_of"]
            except (OSError, HTTPException, TypeError, KeyError, ValueError) as exc:
                raise ValueError("DESK_UNAVAILABLE") from exc
        if stop:
            conn.close()
            conn.request(
                "POST", "/api/stop", b"{}", {"Content-Type": "application/json", "X-Desk-Token": token}
            )
            reply = conn.getresponse()
            check(reply.status == 200 and decode(reply.read(2048)).get("stopping"), "STOP_FAILED")
        return data
    except ConnectionRefusedError:
        return None
    except PermissionError as exc:
        raise ValueError("LOCAL_SERVICE_ACCESS_DENIED") from exc
    except TimeoutError as exc:
        raise ValueError("LOCAL_SERVICE_TIMEOUT") from exc
    except (ConnectionError, HTTPException) as exc:
        raise ValueError("LOCAL_SERVICE_INTERRUPTED") from exc
    finally:
        conn.close()


def preview(engine, settings, at):
    from .research import analyze

    day = date_at(at)
    session = engine.dates[day]
    target = (
        day
        if session["open_at"] and instant(at) < instant(session["open_at"])
        else session["next_session"]
    )
    panel = engine.feed.panel(settings, at, target)
    previous = engine.previous_research(settings, at, preview=True)
    common = dict(settings=settings, target=target, at=at, calendar=engine.calendar, panel=panel)
    from .after_hours import for_research

    result = analyze(
        **dict(common, panel=for_research(engine.feed, panel, at)),
        records=engine.feed.records("news", at),
        previous=previous,
        monitor=lambda symbols: for_research(
            engine.feed, engine.feed.panel(settings, at, target, only=symbols), at
        ),
    )
    book = engine.b
    preview_card = baseline = None
    # An unscheduled preview never updates a fitted state, comparison or issue.
    if (
        not session["open_at"]
        or instant(at) < instant(session["open_at"])
        or instant(at) >= instant(session["close_at"])
    ) and result["review"]["allow_prior"]:
        from . import daily

        baseline = daily.fit(**common, research=result, labels=[], previous=None)
        preview_card = daily.prior(
            **common, research=result, baseline=baseline, errors=engine._errors(settings, at)
        )

    def publish_preview():
        from .owner_flow import advance

        advance(book, settings, at)
        book.send("preview", at, result)
        book.send(
            "tentative/" + engine.research_scope(settings),
            at,
            dict(
                at=at,
                selection=result["selection_ref"],
                card=preview_card,
                target=target,
                # This baseline belongs to the unscheduled trial only.
                trial_baseline=baseline if preview_card and preview_card.get("sigma_day") else None,
            ),
        )

    return book.once("preview/" + at, at, publish_preview)


def _wait_for_job(queue, current, shadow=None):
    if queue and queue[0].name == "slot":
        task = queue[0]
        remaining = (task.when - current).total_seconds()
        loaded = shadow and shadow.loaded
        if loaded and loaded[0] == task.target and loaded[1].pair and int(task.part) > 0:
            # The worker signs at t+8. Do not sleep through a separate
            # verification deadline at t+7 or a file arriving just before it.
            if 1 < remaining <= 8:
                return min(0.08, (task.when - timedelta(seconds=1) - current).total_seconds())
        return max(0.0, min(0.45, remaining))
    return 0.45


def _backup(book, home, day):
    directory = private(home / "backups")
    if not (directory / day).exists():
        snapshot(book, directory / day)
    # Never erase historical or unverified copies. Age is a review flag, not consent.
    expired = []
    for entry in directory.iterdir():
        if not entry.is_dir() or entry.is_symlink():
            continue
        try:
            age = (date.fromisoformat(day) - date.fromisoformat(entry.name)).days
        except ValueError:
            continue
        if age >= 30:
            expired.append(entry.name)
    from .media import replicate

    paired = replicate(home, day)
    at = stamp()
    book.once(
        "retention/" + day,
        at,
        lambda: book.send(
            "retention", day, dict(limit_days=30, review_required=sorted(expired), **paired)
        ),
    )


def _startup_intake(engine, settings, current):
    """Leave the real intake, pre-open and session clock ahead of optional index I/O."""
    day = current.date().isoformat()
    # Leave one intake window for the scheduled work. Use the actual calendar
    # for the first pre-open cutoff and for the review after an early close.
    reserve = timedelta(minutes=9)
    tasks = engine.tasks(day, settings)
    opening = next((t.when for t in tasks if t.name in ("prepare", "activate")
                    and t.target == day), None)
    review = next((t.when for t in tasks if t.name == "review"), None)
    index_ok = not (opening and review and opening - reserve <= current <= review)
    for item in tasks:
        if item.name == "intake":
            if (item.when <= current < item.when + reserve and not engine.b.has(item.key)
                    and engine.b.latest("selection", item.when.isoformat())):
                # The scheduled receipt owns the timestamp and its provenance.
                return False, False
            if (item.when - reserve <= current < item.when + reserve
                    or (item.when.hour == 23 and current >= item.when)):
                index_ok = False
    return True, index_ok


def _dispatch(book, settings, revision, current, runtime, stop):
    """Share the same role reservations whether or not a stock has been selected."""
    dispatch_at = now() if runtime["subscription"] else current
    if (
        runtime["subscription"]
        and dispatch_at.date() == current.date()
        and 20 <= dispatch_at.hour < 23
        and not stop.is_set()
    ):
        from .briefs import clearance
        from .subscription import ROLES, allowed, run

        permissions = None
        for role in (ROLES if settings.get("symbol") else ("agent1",)):
            if role not in runtime.get("search_roles", ROLES):
                continue
            key = current.date().isoformat() + "/" + role
            if book.has("request/" + key) or book.has("provider_block/" + key):
                continue
            if permissions is None:
                permissions = clearance(book, settings, dispatch_at.isoformat())
            if not allowed(role, permissions, settings["symbol"]):
                continue
            runtime.update(status="working", job=role)
            try:
                run(
                    book,
                    settings,
                    role,
                    stop=stop.is_set,
                    runtime=runtime,
                    selection_revision=revision,
                )
            except (ValueError, OSError, TimeoutError) as exc:
                gap = dict(
                    at=stamp(),
                    role=role,
                    reason=str(exc)[:60]
                    if type(exc) is ValueError
                    else type(exc).__name__,
                    tokens=None,
                )
                book.once(
                    "provider_block/" + key,
                    gap["at"],
                    lambda: book.send("provider_block", key, gap),
                )
                # Do not expose exceptions or account information in the HTTP snapshot.
                code = gap["reason"]
                runtime.update(subscription=False, subscription_error=(
                    code if re.fullmatch("[A-Z_]{1,60}", code) else "PROVIDER_UNAVAILABLE"
                ))
                if "network" in runtime:
                    from .network import status, source_gap

                    runtime["network"] = status(runtime, bool(settings.get("symbol")),
                                                source_gap(book.root.parent))
            break


def serve(
    home,
    port,
    archive,
    *,
    fetch,
    reader,
    subscription=False,
    search_roles=None,
    filings=False,
    minutes=False,
    producer=False,
    stream=False,
    drafts=False,
    approved_shadow=False,
    features=False,
    originals=False,
    notice_sender=None,
    project_bridge=None,
):
    from .connections import MinutePoll
    from . import network

    search_roles = network.enabled_roles(subscription, search_roles)
    producer = producer or stream
    approved_shadow = approved_shadow or features
    minutes = minutes or producer or approved_shadow
    shadow = None
    if approved_shadow:
        from .approved_shadow import Session

        shadow = Session(home, produce=features)
    bridge = (
        MinutePoll(home, stream=True)
        if stream
        else MinutePoll(home, producer=True)
        if producer
        else MinutePoll(home)
        if minutes
        else None
    )
    prior_poll = None
    if drafts:
        from .prior_poll import PriorPoll

        prior_poll = PriorPoll(home)
    stop, notify = threading.Event(), threading.Event()
    runtime = dict(
        status="starting",
        current_view=True,
        started=stamp(),
        next=None,
        error=None,
        automatic_daily=fetch,
        refreshing_daily=False,
        refreshed_at=None,
        reader=reader,
        subscription=bool(search_roles),
        search_roles=list(search_roles),
        public_filings=filings,
        collect_originals=originals,
        minute_bridge=minutes,
        minute_producer=producer,
        minute_stream=stream,
        prior_producer=drafts,
        approved_shadow=approved_shadow,
        feature_producer=features,
        orders=False,
        production=False,
        workspace=digest(str(home.resolve()).encode()),
    )
    with lock(home, "application"):
        book = Book(private(home / "local"), "local")
        # Switches request only existing, read-only paths. Missing source approval
        # must neither burn a one-shot original attempt nor block unrelated work.
        source_error = network.source_gap(home) if filings or originals else None
        source_check = None
        runtime["network"] = network.status(runtime, False, source_error)

        # Inbox receipts and scheduled imports may arrive during a live slot.
        # Keep the refresh owed until a successful preview, even on a mid-session start.
        preview_pending = False

        def load(feed, settings, at):
            nonlocal preview_pending
            if not settings:
                from .owner_flow import discovery_settings

                return intake(feed, discovery_settings(), at, home=home, archive=archive,
                              reader=reader, scheduled=True)
            # Scheduled and requested prices share the same worker, validation,
            # journal entry, settlement and post-receipt preview. Never wait
            # for a quote request on the scheduler thread.
            if prices and settings:
                prices.scheduled(book, settings, at, executing.when)
                runtime.update(refreshing_daily=prices.active is not None)
            delivery = intake(
                feed,
                settings,
                at,
                home=home,
                archive=archive,
                reader=reader,
                # receive_public checks the private allowlist before any network
                # call and records a rejected configuration on this exact receipt.
                filings=filings,
                scheduled=True,
                local_daily=fetch,
            )
            if delivery:
                preview_pending = preview_pending or any(
                    row.get("rows", 0) or any(x.get("fresh") for x in row.get("financials", []))
                    for lane in ("daily", "inbox", "news")
                    for row in delivery.get(lane, [])
                )
            return delivery

        day = now().date()
        engine = Engine(
            book, day.isoformat(), (day + 7 * DAY).isoformat(), clock=now, intake=load, shadow=shadow
        )
        book.verify()
        from .lifecycle import Session as NoticeSession
        from .replay_request import ReplayRequest

        studies = ReplayRequest(home, archive, reader, now, stop)
        http = server(
            home,
            port,
            mode="local",
            clock=now,
            archive=archive,
            stopped=stop,
            notify=notify,
            runtime=runtime,
            studies=studies,
        )
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
        from .brief_material import NightIntake

        collector = NightIntake() if originals else None
        from .briefs import Courier

        courier = Courier()
        previewed = None

        def preview_key(cutoff, receipt):
            local_day = date_at(cutoff)
            session = engine.dates[local_day]
            moment = instant(cutoff)
            opened = bool(session["open_at"] and moment >= instant(session["open_at"]))
            closed = bool(session["close_at"] and moment >= instant(session["close_at"]))
            return revision, local_day, opened, closed, receipt

        def refresh_preview():
            nonlocal preview_pending, previewed
            cutoff = stamp()
            # A review or correction arriving during calculation still needs a turn.
            receipt = courier.visible_state(book, cutoff)
            key = preview_key(cutoff, receipt)
            if preview(engine, settings, cutoff):
                # On startup the first poll may already see a newer receipt.
                if courier.marker is None:
                    courier.marker = receipt
                previewed = key
                preview_pending = False
            else:
                # A different update won the same timestamp. Retry on a fresh clock.
                preview_pending = True

        from .daily_refresh import DailyRefresh, complete_refresh, request_close

        prices = DailyRefresh(home, clock=stamp, stop=stop) if fetch else None
        startup, queue, rebuild = True, [], True
        last_selection = close_check = discovery_day = None
        notices = None
        if book.mode == "local":
            notices = NoticeSession(book, clock=stamp, sender=notice_sender, project_bridge=project_bridge)
            runtime["_notices"] = notices
        try:
            while not stop.is_set():
                executing = None
                try:
                    # Consume requests before sampling time and settings. A request
                    # arriving later stays set for the next iteration.
                    requested = notify.is_set()
                    if requested:
                        notify.clear()
                    current = now()
                    at = current.isoformat()
                    revision = book.selection_revision(at)
                    settings = book.read("selection", revision)
                    check_key = (revision, at[:16])
                    if check_key != source_check:
                        source_error = network.source_gap(home) if filings or originals else None
                        runtime["network"] = network.status(runtime, bool(settings), source_error)
                        source_check = check_key
                    if day != current.date():
                        day = current.date()
                        engine = Engine(
                            book,
                            day.isoformat(),
                            (day + 7 * DAY).isoformat(),
                            clock=now,
                            intake=load,
                            shadow=shadow,
                        )
                        rebuild = True
                    if not settings:
                        # An empty watchlist must not stop broad news discovery. Do
                        # not create a synthetic ticker, a price job or a shadow cycle.
                        from .owner_flow import discovery_settings, refresh

                        public = discovery_settings()
                        dates = engine.dates[day.isoformat()]
                        opened = bool(dates["open_at"] and instant(dates["open_at"]) <= current
                                      < instant(dates["close_at"]))
                        if discovery_day != day or rebuild:
                            queue = [task for task in engine.tasks(day.isoformat(), None)
                                     if not book.has(task.key)]
                            rebuild = False
                        scheduled_intake = False
                        while queue and queue[0].when <= now() and not stop.is_set():
                            executing = queue[0]
                            scope = {}
                            runtime.update(status="working", next=executing.when.isoformat(), job=executing.name)
                            if engine.execute(executing) and executing.name == "intake":
                                scheduled_intake |= book.read("task", executing.key)["status"] == "DISCOVERY_INTAKE"
                            queue.pop(0)
                            executing = None
                        changed = (requested or discovery_day != day) and not scheduled_intake
                        discovery_day = day
                        if changed:
                            intake(engine.feed, public, at, home=home, archive=archive, reader=reader)
                        else:
                            changed = bool(inbox(engine.feed, home))
                        if collector and not source_error and not opened and 20 <= current.hour < 23:
                            changed |= bool(collector.tick(book, public, clock=stamp))
                        changed |= courier.tick(book, stamp(), session_open=opened)
                        if changed:
                            refresh(book, stamp())
                        _dispatch(book, public, revision, current, runtime, stop)
                        runtime.update(status="select", job=queue[0].name if queue else None,
                                       next=queue[0].when.isoformat() if queue else None,
                                       error=None, refreshed_at=at)
                        if notices and not stop.is_set() and thread.is_alive():
                            notices.on_ready(book)
                        notify.wait(1)
                        continue
                    if prior_poll:
                        prior_poll.tick(engine, current, settings)
                    if bridge:
                        bridge.tick(engine, current, settings)
                        runtime["minute_notice"] = bridge.notice
                    added = inbox(engine.feed, home) if shadow else None
                    if added:
                        preview_pending = True
                    if shadow:
                        from .approved_execution import poll

                        observed = now()
                        shadow.prime(engine, observed)
                        poll(engine, observed, bool(added))
                    refreshing = startup or requested or last_selection != settings
                    if refreshing:
                        runtime.update(status="refresh", error=None)
                        if prices and (requested or not complete_refresh(book, settings, at)):
                            prices.request(settings, at)
                            runtime.update(refreshing_daily=True)
                        # Browser changes can request new symbols. Fetch prices off
                        # the clock thread and reuse private receipts immediately.
                        collect, index_ok = (
                            _startup_intake(engine, settings, current) if filings and startup
                            else (True, False)
                        )
                        if collect:
                            intake(
                                engine.feed,
                                settings,
                                at,
                                home=home,
                                archive=archive,
                                reader=reader,
                                filings=filings and not source_error and startup and index_ok,
                                local_daily=fetch,
                            )
                        engine.settle_received(stamp())
                        refresh_preview()
                        runtime.update(refreshed_at=at)
                        startup, rebuild = False, True
                        last_selection = settings
                    if prices:
                        fresh = prices.drain(engine.feed)
                        if fresh:
                            engine.settle_received(stamp())
                            if not fresh["interrupted"]:
                                refresh_preview()
                        close_check = request_close(
                            prices, book, settings, engine.dates[day.isoformat()], stamp(), close_check
                        )
                        runtime.update(refreshing_daily=prices.active is not None)
                    if added is None:
                        added = inbox(engine.feed, home)
                        if added:
                            preview_pending = True
                    # Independent review and Mu confirmation live outside inbox.
                    engine.receive_clearances(stamp(), settings)
                    if added:
                        engine.settle_received(stamp())
                    session_open = bool(
                        engine.dates[day.isoformat()]["open_at"]
                        and instant(engine.dates[day.isoformat()]["open_at"])
                        <= current
                        < instant(engine.dates[day.isoformat()]["close_at"])
                    )
                    if (collector and not source_error and not session_open
                            and 20 <= current.hour < 23 and not stop.is_set()):
                        collector.tick(book, settings, clock=stamp)
                    checked = stamp()
                    published = courier.tick(book, checked, session_open=session_open)
                    # Only coalesce the Courier wake-up. Prices, inbox changes,
                    # explicit refreshes and work owed from a live session stay independent.
                    if published and preview_key(checked, courier.marker) != previewed:
                        preview_pending = True
                    if preview_pending and not session_open:
                        refresh_preview()
                    if rebuild:
                        selected = book.conn.execute(
                            "SELECT min(at) FROM messages WHERE topic='selection'"
                        ).fetchone()[0]
                        first = max(
                            date.fromisoformat(date_at(selected)),
                            date.fromisoformat(engine.calendar[0]["session_date"]),
                        )
                        queue = []
                        for n in range((day - first).days + 1):
                            key = (first + n * DAY).isoformat()
                            cfg = book.latest("selection", et(key, "09:00").isoformat()) or settings
                            for task in engine.tasks(key, cfg):
                                if task.when >= instant(selected) and not book.has(task.key):
                                    queue.append(task)
                        rebuild = False
                    _dispatch(book, settings, revision, current, runtime, stop)
                    while queue and queue[0].when <= now() and not stop.is_set():
                        job = queue[0]
                        # Intake and other tasks can cross the dispatch instant. Give
                        # that minute one final poll using the actual clock, without
                        # reopening a completed or expired slot.
                        if bridge and job.name in ("slot", "settle") and current < job.when:
                            observed = now()
                            if job.when <= observed <= job.when + timedelta(seconds=2):
                                bridge.tick(engine, observed, settings)
                                runtime["minute_notice"] = bridge.notice
                        runtime.update(status="working", next=job.when.isoformat(), job=job.name)
                        executing = job
                        scope = {}
                        if job.name == "intake":
                            from .connections import financial_scope

                            planned = book.latest("selection", job.when.isoformat())
                            scope = dict(
                                financial_scope=financial_scope(home, planned) if filings else []
                            )
                        engine.execute(job, **scope)
                        if job.name == "end":
                            from .lifecycle import span

                            with span(book, "backup", job.key) as result:
                                _backup(book, home, job.target)
                                if not (book.read("retention", job.target) or {}).get("independent_media_verified"):
                                    result("waiting", "copies")
                        queue.pop(0)
                        executing = None
                        if job.name == "activate":
                            rebuild = True
                            break
                    runtime.update(
                        status="ready",
                        next=queue[0].when.isoformat() if queue else None,
                        job=queue[0].name if queue else None,
                        error=None,
                    )
                    if notices and not stop.is_set() and thread.is_alive():
                        notices.on_ready(book)
                    if bridge and queue and queue[0].name == "slot" and not stop.is_set():
                        idle = now()
                        if engine.restored_minutes.prepare_recovery(queue[0], idle) and shadow:
                            shadow.prepare_recovery(engine, queue[0], now())
                        if shadow and shadow.produce:
                            shadow.prepare_history(engine, queue[0], now())
                    # Wake at the scheduled instant if a normal poll would sleep
                    # through it. The engine still uses its actual arrival clock.
                    notify.wait(_wait_for_job(queue, now(), shadow))
                except Exception as exc:
                    code = type(exc).__name__
                    fault = dict(at=stamp(), error=code, task=executing.name if executing else "refresh")
                    runtime.update(status="fault", error=code)
                    if not book.has("fault/" + at):
                        book.once("fault/" + at, stamp(), lambda: book.send("fault", at, fault))
                    if executing is not None and queue and queue[0] is executing:
                        bad = queue.pop(0)
                        # Ancillary backups can fail after the scheduler task committed.
                        # Never replace a success with a second, differently timed job.
                        if not book.has(bad.key):
                            book.once(
                                bad.key,
                                stamp(),
                                lambda: book.send(
                                    "task",
                                    bad.key,
                                    dict(
                                        fault, status="FAULT", target=bad.target, part=bad.part, **scope
                                    ),
                                ),
                            )
                    else:
                        startup = False
                    notify.wait(2)
        finally:
            import sys

            requested_stop = stop.is_set() and sys.exc_info()[0] is None
            stop.set()
            orderly = False
            try:
                studies.close()
                http.shutdown()
                http.server_close()
                orderly = requested_stop
            finally:
                if notices:
                    notices.close(book, orderly=orderly)
                runtime.pop("_notices", None)
                book.close()
