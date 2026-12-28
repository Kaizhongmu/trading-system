"""Opt-in, owner-only connection descriptions. No credentials or private HTTP calls."""
from __future__ import annotations

from datetime import timedelta
import os
from pathlib import Path
import re
import sqlite3
from time import sleep

from ..core import ET, canonical, check, decode, digest, instant
from ..news_routes import WEB
from . import research_sources as sources
from .workspace import REPO, configure_ca, stamp


def private_config(home, name):
    path = home / name
    check(path.is_file() and not path.is_symlink(), "CONFIG_MISSING")
    meta = path.stat()
    check(
        meta.st_uid == os.getuid()
        and not meta.st_mode & 0o077
        and meta.st_nlink == 1
        and 0 < meta.st_size <= 65536,
        "OWNER_ONLY_CONFIG",
    )
    config = decode(path.read_bytes())
    check(type(config) is dict, "CONFIG_FORMAT")
    return config


def _check_filings(config):
    check(set(config) - {"financials"} == {"ciks", "issuers", "agent"}, "SOURCE_CONFIG")
    ids, feeds, agent = (config[k] for k in ("ciks", "issuers", "agent"))
    check(
        type(agent) is str and agent.isascii() and agent.isprintable() and 1 <= len(agent.strip()) <= 180,
        "PUBLIC_AGENT",
    )
    check(type(ids) is list and type(feeds) is list and 0 < len(ids) + len(feeds) <= 12, "SOURCE_COUNT")
    check(
        all(type(i) is str and re.fullmatch("[0-9]{1,10}", i) and int(i) > 0 for i in ids)
        and len(set(map(int, ids))) == len(ids),
        "CIK",
    )
    if "financials" in config:
        from .book import ticker

        mapping = config["financials"]
        check(
            type(mapping) is dict
            and len(mapping) <= len(ids)
            and all(ticker(s) == s and type(v) is str and v in ids for s, v in mapping.items())
            and len(set(mapping.values())) == len(mapping),
            "FINANCIAL_CONFIG",
        )
        if mapping:
            check(re.search(r"[^\s@]+@[^\s@]+\.[a-zA-Z]{2,}", agent), "SEC_CONTACT_REQUIRED")
    urls = set()
    for item in feeds:
        check(type(item) is dict and set(item) == {"url", "approved_host", "publisher"}, "ISSUER_CONFIG")
        url, host, publisher = (item[k] for k in ("url", "approved_host", "publisher"))
        parsed = sources._https(url)
        check(
            parsed.hostname == host
            and re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", host)
            and not host.endswith((".local", ".internal", ".localhost", ".lan", ".home", ".arpa"))
            and not parsed.query
            and url not in urls
            and type(publisher) is str
            and 1 <= len(publisher.strip()) <= 128,
            "ISSUER_SCOPE",
        )
        urls.add(url)
    return ids, feeds, agent


def financial_scope(home, selection):
    """Scope a missed attempt without inferring yesterday's consent or fetching data."""
    if not selection:
        return []
    try:
        config = private_config(home, "sources.json")
        _check_filings(config)
    except (OSError, KeyError, ValueError, TypeError, OverflowError):
        return [dict(symbol=selection["symbol"], scope="selection_only")]
    return [
        dict(symbol=s, scope="selected_and_configured")
        for s in (selection["symbol"], *selection["peers"])
        if s in config.get("financials", {})
    ]


def _room_for_request(deadline):
    # Reserve the existing SEC transport timeout (18 s) plus the rate-limit
    # pause and receipt work. Do not launch a new request across preparation.
    return deadline is None or instant(stamp()) + timedelta(seconds=20) <= deadline


def public_filings(home, *, selected=(), snapshots=None, deadline=None):
    """Only dedicated public files specified by the operator. No redirects or paid feeds."""
    try:
        config = private_config(home, "sources.json")
        ids, feeds, agent = _check_filings(config)
        targets = {v: s for s, v in config.get("financials", {}).items() if s in selected}
        configure_ca()
    except (OSError, KeyError, ValueError, TypeError, OverflowError) as exc:
        reason = (
            str(exc)
            if str(exc) in ("SEC_CONTACT_REQUIRED", "FINANCIAL_CONFIG")
            else "SOURCE_CONFIG_INVALID"
        )
        return [sources.gap(WEB, "SEC / IR", reason)]

    def current():
        try:
            return config == private_config(home, "sources.json")
        except (OSError, ValueError, TypeError):
            return False

    rows = []
    for i, cik in enumerate(ids):
        if i:
            sleep(0.25)
        if not current():
            return rows + [sources.gap(WEB, "SEC / IR", "SOURCE_CONFIG_CHANGED")]
        if not _room_for_request(deadline):
            return rows + [sources.gap(WEB, "SEC / IR", "SOURCE_CLOCK_WINDOW")]
        if snapshots is not None and cik in targets:
            entry = dict(symbol=targets[cik], cik=cik)
            snapshots.append(entry)
            rows.extend(sources.sec_records(cik, agent=agent, snapshot=entry))
        else:
            rows.extend(sources.sec_records(cik, agent=agent))
    for item in feeds:
        if not current():
            return rows + [sources.gap(WEB, "SEC / IR", "SOURCE_CONFIG_CHANGED")]
        if not _room_for_request(deadline):
            return rows + [sources.gap(WEB, "SEC / IR", "SOURCE_CLOCK_WINDOW")]
        # Contact details supplied to SEC are never forwarded to issuers.
        rows.extend(sources.issuer_records(**item, agent="LocalResearch/1"))
    return rows


def _financial_snapshots(book, snapshots, rejected, *, deadline=None):
    """Observe both clocks. Failed pairs leave public headlines and previous approvals intact."""
    from .financials import receive

    results = []
    for row in snapshots:
        start = stamp()
        if not _room_for_request(deadline):
            rejected.append("SOURCE_CLOCK_WINDOW")
            results.append(dict(symbol=row["symbol"], status="unavailable",
                                started=start, finished=stamp(), reason="SOURCE_CLOCK_WINDOW"))
            continue
        try:
            check(row.get("submissions"), "SEC_SUBMISSIONS_MISSING")
            packet = receive(
                book,
                symbol=row["symbol"],
                cik=row["cik"],
                clock=stamp,
                download=True,
                submissions=row["submissions"],
            )
            data = dict(
                version=packet["version"],
                quarters=len(packet["quarters"]),
                received_at=packet["received_at"],
                status=packet["status"],
                fresh=instant(start) <= instant(packet["received_at"]),
                **{k: packet[k] for k in ("first_received_at", "replaced_version") if k in packet},
            )
            if not packet["quarters"]:
                rejected.append("NO_VERIFIED_QUARTERS")
        except (OSError, ValueError, TypeError, KeyError, IndexError, ArithmeticError) as exc:
            code = str(exc)
            if not re.fullmatch(r"(?:SEC_|FINANCIAL_|CIK_|CONFIG_|OWNER_ONLY_)[A-Z0-9_]{1,60}", code):
                code = "SEC_SNAPSHOT_UNAVAILABLE"
            data = dict(status="unavailable", reason=code)
            rejected.append(code)
        results.append(dict(data, symbol=row["symbol"], started=start, finished=stamp()))
    return results


def receive_public(feed, home, at, *, scheduled=False):
    """Preserve the first observation of each lead. Store repeated failures separately."""
    selection = feed.book.latest("selection", at) if scheduled and feed.book.mode == "local" else None
    selected = {selection["symbol"], *selection["peers"]} if selection else set()
    snapshots = []
    observed = instant(at).astimezone(ET)
    deadline = (observed.replace(hour=23, minute=59, second=0, microsecond=0)
                if selection and observed.hour == 23 else None)
    rows = public_filings(home, selected=selected, snapshots=snapshots, deadline=deadline)
    finished = stamp()

    def identity(row):
        if (
            row.get("method") in ("sec_submissions", "sec_companyfacts")
            and row.get("accession")
            and row.get("source_url")
            and row.get("publisher") == "SEC"
        ):
            # The issuer name in the title may change. A different document
            # or amendment retains its own URL or accession.
            return "SEC", row["accession"], row["source_url"]
        return row.get("channel"), row["article_id"], row["revision"]

    from .sec_disclosures import indexed

    seen = {
        identity(r): r
        for _, r in feed.envelopes("news", finished)
        if r.get("method") in ("issuer_feed", "sec_submissions", "sec_companyfacts")
        and r.get("article_id")
        and not r.get("is_backfill")
        and not r.get("archive_only")
    }
    fresh, rejected = [], []
    for r in rows:
        if r.get("kind") == "gap":
            rejected.append(r["reason"])
        else:
            key = identity(r)
            if key in seen:
                previous = seen[key]
                # Upgrade a pre-Item-2.02 lead exactly once, never at its old
                # intake time. Retain the original article id and revision chain.
                if not (
                    previous.get("method") == "sec_submissions"
                    and not indexed(previous)
                    and indexed(r)
                    and instant(previous["available_at"]) < instant(r["available_at"])
                ):
                    continue
                r = dict(r, article_id=previous["article_id"], revision=previous["revision"] + 1)
            seen[key] = r
        fresh.append(r)
    ref = digest(canonical(rows))
    n = feed.news(fresh, ref=ref, received=finished) if fresh else 0
    index_hits = sum(r.get("kind") != "gap" for r in rows)
    paired = _financial_snapshots(feed.book, snapshots, rejected, deadline=deadline) if snapshots else []
    if paired:
        finished = stamp()
    elif selection and (
        failure := next(
            (
                code
                for code in rejected
                if code
                in (
                    "SOURCE_CONFIG_INVALID",
                    "SOURCE_CONFIG_CHANGED",
                    "FINANCIAL_CONFIG",
                    "SEC_CONTACT_REQUIRED",
                    "SOURCE_CLOCK_WINDOW",
                )
            ),
            None,
        )
    ):
        # A skipped or invalid request cannot prove the remote mapping. Identify
        # the affected selection from the journal, never from rejected input.
        affected = {
            x["symbol"] for _, x, _ in feed.book.rows("financial_review", at) if x["symbol"] in selected
        }
        paired = [
            dict(symbol=s, started=at, finished=finished, status="unavailable", reason=failure)
            for s in sorted(affected | {selection["symbol"]})
        ]
    result = dict(
        **(dict(financials=paired) if paired else {}),
        route="public_filings",
        ref=ref,
        started=at,
        finished=finished,
        rows=n,
        hits=index_hits,
        scheduled=bool(selection),
        gaps=sorted(set(rejected)),
    )
    feed.book.once("filings/" + at, finished, lambda: feed.book.send("filings", at, result))
    return result


def minute_source(home, day):
    """One independently reviewed key per Eastern trading date."""
    profile = private_config(home, "minutes.json")
    check(day in profile, "MINUTE_DATE_MISSING")
    record = profile[day]
    check(
        type(record) is dict
        and set(record) == {"root", "approval_pin"}
        and type(record["approval_pin"]) is str
        and re.fullmatch("[0-9a-f]{64}", record["approval_pin"]),
        "MINUTE_CONFIG",
    )
    root = Path(record["root"])
    check(
        root.is_absolute()
        and not root.is_symlink()
        and root.is_dir()
        and REPO not in (root.resolve(), *root.resolve().parents),
        "MINUTE_LOCATION",
    )
    return root, record["approval_pin"]


class MinutePoll:
    """Poll only the latest closed minute. A late or missing decision never fills an old slot."""

    def __init__(self, home, *, producer=False, stream=False):
        self.home = home
        self.producer = None
        self.stream = stream
        if stream:
            from .minute_stream import Stream

            self.producer = Stream(home)
        elif producer:
            from .minute_producer import Producer

            self.producer = Producer(home)
        self.completed = None
        self.last = None
        self.notice = None
        self.prechecked = None

    def _before_first_close(self, engine, current, requested):
        """Use the actual intake gates without touching any bars or making a receipt."""
        from contextlib import ExitStack
        from .. import minute_intake as intake
        from ..health import Guard
        from ..market_feed import _directory
        from ..shadow_exchange import private_dir
        from .minute_bridge import _selection
        from .minute_producer import _code
        from .minute_producer_source import channels

        day = current.date().isoformat()
        locked = engine.b.read("daily", day)
        settings = locked["settings"] if locked else requested
        selection = tuple(settings.get(k) for k in ("symbol", "market", "sector"))
        if self.prechecked:
            last, scope = self.prechecked
            if scope == selection and timedelta(0) <= current - last < timedelta(seconds=5):
                return
        self.prechecked = (current, selection)
        notice = self.notice = dict(
            status="PREOPEN",
            day=day,
            missing=[],
            as_of=current.isoformat(),
            stage="approval",
            reason_codes=[],
        )
        try:
            root, pin = minute_source(self.home, day)
        except intake._ERRORS:
            notice["missing"].append("minutes.json")
        if self.producer is not None:
            try:
                check(day in private_config(self.home, "minute-producer.json"), "MINUTE_DATE_MISSING")
            except intake._ERRORS:
                notice["missing"].append("minute-producer.json")
        if notice["missing"]:
            return
        try:
            check(engine.b.mode in ("local", "fixture"), "COPY_SEALED_OBSERVATIONS")
            now = instant(current.isoformat())
            with ExitStack() as context:
                root = private_dir(root)
                fd = context.enter_context(_directory(root))
                plan, sessions = intake._approved(fd, root, pin, now)
                ids = _selection(plan, settings)
                opening = instant(sessions[ids[0]]["open_at"])
                check(instant(plan["valid_until"]) > opening + timedelta(minutes=1), "MINUTE_EXPIRY")
                if self.producer is not None:
                    notice.update(stage="opening")
                    _, _, _, start, layout = channels(
                        self.home, day, pin, engine.b.mode == "fixture", opening, context, root
                    )
                    check(self.stream or layout == "combined", "STREAM_REQUIRED")
                    if self.stream:
                        notice.update(layout=layout)
                    check(
                        instant(plan["approved_at"]) <= instant(start["verified_at"]) <= now,
                        "PRODUCER_OPENING",
                    )
                    held = Guard(start["guard"]).snapshot()
                    check(
                        not held.get("global")
                        and not intake._index_held(plan["feeds"], held)
                        and ids[0] not in held.get("instruments", {}),
                        "OPENING_HOLD",
                    )
                notice.update(stage="waiting_bars", until=plan["valid_until"])
        except intake._ERRORS as exc:
            notice["reason_codes"] = [_code(exc, "OPENING_UNAVAILABLE")]

    def tick(self, engine, current, requested):
        from .minute_bridge import pull

        current = current.astimezone(ET)
        day = current.date().isoformat()
        session = engine.dates[day]
        if not session["open_at"]:
            self.notice = self.prechecked = None
            return
        opening = instant(session["open_at"])
        end = current.replace(second=0, microsecond=0)
        if end <= opening:
            self._before_first_close(engine, current, requested)
            return
        self.prechecked = None
        if end > instant(session["close_at"]) or end == self.completed:
            self.notice = None
            return
        # A check just before the decision may still be waiting for the
        # independent receipt. Sample once across +8 s before the slot runs.
        if (
            self.last
            and current - self.last < timedelta(seconds=0.35)
            and not self.last < end + timedelta(seconds=8) <= current
        ):
            return
        key = end.isoformat()
        if engine.b.has("minute_pull/" + key):
            self.notice = None
            self.completed = end
            return
        self.last = current
        daily = engine.b.read("daily", day)
        settings = daily["settings"] if daily else requested
        at = current.isoformat()
        try:
            root, pin = minute_source(self.home, day)
            if self.producer is not None:
                result = self.producer.tick(engine, current, settings, root=root, approval_pin=pin)
            else:
                result = pull(engine.feed, root, at=at, settings=settings, approval_pin=pin)
        except (ValueError, KeyError, OSError, TypeError, OverflowError, sqlite3.Error) as exc:
            result = dict(
                status="NO_APPROVED_MINUTE_SOURCE",
                rows=0,
                reason_codes=["MINUTE_PROFILE_OR_INPUT_" + type(exc).__name__],
                as_of=at,
                end=end.isoformat(),
                released=False,
                ofi_mode="MISSING",
            )
        if result["status"] == "WAITING" and current - end < timedelta(seconds=10):
            self.notice = dict(
                status="WAITING",
                day=day,
                as_of=result["as_of"],
                end=key,
                reason_codes=result["reason_codes"],
                **{k: result[k] for k in ("waiting_roles", "layout") if k in result},
            )
            return
        last_wait, self.notice = self.notice, None
        self.completed = end
        if result["status"] == "WAITING":
            result = dict(
                result,
                status="BLOCKED",
                waiting_for=result["reason_codes"],
                reason_codes=["MINUTE_DEADLINE"],
            )
        if (
            {"LATE_MINUTE", "MINUTE_DEADLINE"}.intersection(result["reason_codes"])
            and last_wait
            and last_wait.get("end") == key
            and last_wait["day"] == day
            and end <= instant(last_wait["as_of"]) < end + timedelta(seconds=10)
            and instant(last_wait["as_of"]) <= instant(result["as_of"])
        ):
            # Evidence of the last observed wait, not a claim about later arrivals.
            result = dict(result, last_wait=last_wait)
        if not engine.b.has("minute_pull/" + key):

            def store():
                engine.b.send("minute_pull", key, result)
                if self.stream and "conflicting_end" in result:
                    from .minute_resume import record_veto

                    # Persist the previous close's veto with the failed poll.
                    # No subsequent restart can see one without the other.
                    affected = instant(result["conflicting_end"])
                    check(
                        result["status"] == "BLOCKED"
                        and result["reason_codes"]
                        in (["STREAM_CONFLICT"], ["STREAM_PREFIX_CHANGED"], ["STREAM_TAIL_CHANGED"])
                        and opening < affected == end - timedelta(minutes=1),
                        "STREAM_INTERVAL",
                    )
                    record_veto(engine.b, affected, result["as_of"], "MARKET_MINUTE_CONFLICT")

            engine.b.once("minute_pull/" + key, stamp(), store)
        return result
