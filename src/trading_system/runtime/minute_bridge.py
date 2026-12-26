"""Read one closed, guard-checked LIVE-01 minute into the local research journal."""
from __future__ import annotations

import os
from pathlib import Path
import re
import sqlite3

from .. import minute_intake as intake
from ..core import canonical, check, decode, digest, instant
from ..health import Guard
from ..intraday import MinuteTape
from ..market_feed import _directory, _read, _save
from ..shadow_exchange import private_dir
from ..slots import MINUTE, latency_status
from .book import ticker
from .inputs import utc


def _name(end):
    # Locale-independent UTC transport filenames. Called for every reopened packet.
    return f"{end.year:04d}{end.month:02d}{end.day:02d}T{end.hour:02d}{end.minute:02d}Z"


def _observed(at, fixture):
    return at if fixture else intake._now()


def _marker(name, raw):
    return name + "." + digest(raw) + ".ready"


def receive(receiver, *, end, verified_packets, fixture=False):
    """Use in the source owner's existing serial receive loop.

    The upstream receipt is written *before* the guard runs. Capture the actual
    post-guard outcome, including rejected minutes, and the caller's independent
    envelope pins. Never infer permission from a packet in the inbox.
    """
    check(type(receiver) is intake.MinuteReceiver and type(fixture) is bool, "RECEIVER")
    check(type(verified_packets) in (set, frozenset), "UNVERIFIED_PACKET")
    pins = frozenset(verified_packets)
    check(all(type(x) is str and re.fullmatch("[0-9a-f]{64}", x) for x in pins), "PACKET_PIN")
    result = receiver.receive(end=end, verified_packets=pins)
    if "receipt" not in result:
        return result
    try:
        root = private_dir(Path(receiver.root))
        with _directory(root) as fd:
            now = intake._now()
            intake._approved(fd, root, receiver.pin, now)
            check(instant(result["as_of"]) <= now, "DECISION_CLOCK")
            decision = dict(
                approval=receiver.pin,
                receipt=result["receipt"],
                end=result["end"],
                checked_at=result["as_of"],
                status=result["status"],
                reasons=result["reason_codes"],
                allowed={k: v["expected_hash"] for k, v in result.get("bars", {}).items()},
                guard=receiver.guard.snapshot(),
                verified=sorted(pins),
                fixture=fixture,
            )
            name = _name(instant(result["end"])) + ".decision"
            raw = canonical(decision)
            _save(fd, name, raw)
            os.fsync(fd)
            check(_read(fd, name) == raw, "STORAGE")
            # The durable decision must pass every write, sync and reread
            # before its digest can become visible. Creation is the last step.
            # A lost marker after a crash means no permission to import.
            token = os.open(
                _marker(name, raw), os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=fd
            )
            os.close(token)
    except intake._ERRORS:
        receiver.guard._trip(None, ("DECISION_STORAGE",))
        return intake._status(intake._now(), "BLOCKED", "DECISION_STORAGE")
    return result


def _selection(plan, settings):
    ids = tuple(ticker(settings[k]) for k in ("symbol", "market", "sector"))
    sources = plan["feeds"]
    check(
        all(k in sources for k in ids)
        and [sources[k]["kind"] for k in ids] == ["equity", "market_index", "sector_index"]
        and sources[ids[0]]["sector"] == ids[2],
        "MINUTE_SELECTION",
    )
    return ids


def _proof(fd, end, pin, fixture, at, *, reader=None):
    read = reader or _read
    name = _name(end)
    raw = read(fd, name + ".decision")
    check(read(fd, _marker(name + ".decision", raw)) == b"", "DECISION_CHANGED")
    stamp = decode(raw)
    check(
        stamp.keys()
        == {
            "approval",
            "receipt",
            "end",
            "checked_at",
            "status",
            "reasons",
            "allowed",
            "guard",
            "verified",
            "fixture",
        }
        and stamp["end"] == end.isoformat()
        and stamp["approval"] == pin,
        "DECISION_CHANGED",
    )
    check(stamp["fixture"] is fixture, "MIXED_DATA")
    checked = instant(stamp["checked_at"])
    check(end <= checked, "DECISION_CLOCK")
    check(latency_status(checked - end) == "READY", "LATE_MINUTE")
    if checked > at:
        # Publication can race the start of a poll. Never read the sealed
        # batch before the next poll's clock reaches the decision.
        raise FileNotFoundError
    raw = read(fd, name + ".receipt")
    receipt = decode(raw)
    check(
        digest(raw) == stamp["receipt"]
        and receipt.keys() == {"batch", "approval", "stored_at"}
        and receipt["approval"] == pin,
        "RECEIPT_CHANGED",
    )
    stored = instant(receipt["stored_at"])
    check(end <= stored <= checked, "STORAGE_CLOCK")
    raw = read(fd, name + ".batch")
    batch = decode(raw)
    check(
        digest(raw) == receipt["batch"]
        and batch.keys() == {"approval", "end", "packets"}
        and batch["approval"] == pin
        and batch["end"] == end.isoformat()
        and type(batch["packets"]) is dict,
        "BATCH_CHANGED",
    )
    return stamp, stored, batch["packets"]


def _guard_scope(plan, ids, snapshot):
    guard = Guard(snapshot).snapshot()
    check(
        not guard.get("global") and not intake._index_held(plan["feeds"], guard),
        "GLOBAL_GUARD",
    )
    check(ids[0] not in guard.get("instruments", {}), "EQUITY_GUARD")


def _bars(fd, end, pin, plan, sessions, ids, proof, at):
    stamp, stored, packets = proof
    _guard_scope(plan, ids, stamp["guard"])
    # During an exchange-confirmed halt the receiver deliberately withholds
    # the stock. Only the interruption marker can cross in its place.
    allowed = stamp["allowed"]
    interrupted = ids[0] not in allowed
    if interrupted:
        check(
            stamp["status"] in ("BLOCKED", "PARTIAL_MINUTE")
            and stamp["reasons"] in (["EQUITY_UNAVAILABLE"], ["EQUITY_UNAVAILABLE", "CIRCUIT_OPEN"]),
            "RECEIVER_BLOCKED",
        )
    else:
        check(
            stamp["status"] in ("MINUTE_ONLY", "PARTIAL_MINUTE") and set(ids) <= allowed.keys(),
            "RECEIVER_BLOCKED",
        )
    verified = frozenset(stamp["verified"])
    rows = []
    for key in ids:
        source = plan["feeds"][key]
        envelope, raw, env = intake._packet(fd, key, plan, pin, end, stored, verified)
        check(packets.get(key) == [envelope.decode(), raw.decode()], "PACKET_CHANGED")
        check(env["valid_until"] is None or at < instant(env["valid_until"]), "EXPIRED_MESSAGE")
        if not interrupted:
            check(allowed[key] == env["snapshot_hash"], "DECISION_BAR")
        tape = MinuteTape(
            sessions[key],
            instrument_id=key,
            kind=source["kind"],
            approved_sources=[source["source_ref"]],
            as_of=plan["approved_at"],
        )
        # The sealed journal proves the preceding prefix. Restore only the
        # expected cursor here, never a simulated price or a substitute bar.
        tape.cursor = end - MINUTE
        tape.append(raw, expected_hash=env["snapshot_hash"], frozen_at=stored.isoformat())
        halted = interrupted and key == ids[0]
        check(tape.snapshot_health(1)["status"] == ("HALTED" if halted else "READY"), "HALT_STATUS")
        bar = decode(raw)
        row = dict(
            kind="minute",
            symbol=key,
            day=bar["session_date"],
            instrument_id=key,
            instrument_kind=bar["kind"],
            start=bar["bar_start"],
            end=bar["bar_end"],
            source=bar["source_ref"],
            halt_status=bar["halt_status"],
            adjustment=bar["price_basis"],
            price_basis=bar["price_basis"],
            adjustment_version=bar["adjustment_version"],
            corporate_action_as_of=bar["corporate_action_as_of"],
            currency=bar["currency"],
            venue_scope=bar["venue_scope"],
            upstream_missing=bar["missing_fields"],
            upstream_at=bar["available_at"],
            received_at=bar["received_at"],
            effective_from=env["effective_from"],
            valid_until=env["valid_until"],
            stored_at=stored.isoformat(),
            checked_at=stamp["checked_at"],
            approval=pin,
            receipt=stamp["receipt"],
            decision=digest(canonical(stamp)),
            envelope=digest(envelope),
            bar_hash=env["snapshot_hash"],
            fixture=stamp["fixture"],
        )
        if not halted:
            row.update(
                {k: bar[k] for k in ("open", "high", "low", "close", "volume", "vwap", "spread_bps")}
            )
        rows.append(row)
    return rows, "HALTED" if interrupted else stamp["status"]


def _reference(ids, pin, end):
    return digest(canonical(["minute", ids, pin, end.isoformat()]))


def _existing(feed, ids, pin, day, end, *, as_of):
    """Only compare records that were visible to this read, including halt notices."""
    ref = _reference(ids, pin, end)
    seen = feed.db.execute("SELECT kind,count FROM imports WHERE ref=?", (ref,)).fetchone()
    old = {}
    for symbol, sha, raw in feed.db.execute(
        """SELECT symbol,sha,data FROM inputs WHERE kind='minute' AND day=? AND stop=?
           AND symbol IN (?,?,?) AND ready<=?""",
        (day, utc(end.isoformat()), *ids, utc(as_of)),
    ):
        check(symbol not in old and digest(raw) == sha, "MINUTE_CONFLICT")
        old[symbol] = decode(raw)
    check(
        (not old and seen is None)
        or (
            seen == ("minute", len(ids))
            and old.keys() == set(ids)
            and all(row.get("approval") == pin for row in old.values())
        ),
        "MINUTE_CONFLICT",
    )
    return old


def pull(feed, root=None, *, at, settings, approval_pin=None, confirm=None):
    """Poll only the latest closed minute. Copy sealed local inputs for replays."""
    now = instant(at)
    end = None
    fixture = feed.book.mode == "fixture"

    def report(status, *reasons, rows=0, duplicate=False):
        result = intake._status(now, status, *reasons)
        return dict(result, rows=rows, end=end.isoformat() if end else None, duplicate=duplicate)

    if root is None or not approval_pin:
        return report(intake._EMPTY, intake._EMPTY)
    if feed.book.mode == "replay":
        return report("BLOCKED", "COPY_SEALED_OBSERVATIONS")
    try:
        first_read = _observed(now, fixture)
        check(first_read >= now, "CLOCK_REVERSED")
        root = private_dir(Path(root))
        with _directory(root) as fd:
            try:
                plan, sessions = intake._approved(fd, root, approval_pin, now)
                if not fixture:
                    intake._approved(fd, root, approval_pin, first_read)
            except intake._ERRORS:
                return report(intake._EMPTY, intake._EMPTY, "INVALID_APPROVAL")
            ids = _selection(plan, settings)
            session = sessions[ids[0]]
            opening, close = instant(session["open_at"]), instant(session["close_at"])
            if now < opening + MINUTE or now >= close + MINUTE:
                return report("APPROVED_SOURCE_ONLY")
            end = now.replace(second=0, microsecond=0)
            day = plan["session_date"]

            def snapshot(when):
                stamp = when.isoformat()
                current = _existing(feed, ids, approval_pin, day, end, as_of=stamp)
                previous = None
                if end > opening + MINUTE:
                    previous = _existing(feed, ids, approval_pin, day, end - MINUTE, as_of=stamp)
                    check(previous, "MINUTE_GAP")
                return current, previous

            old, previous = snapshot(now)
            if not old and latency_status(now - end) != "READY":
                return report("BLOCKED", "LATE_MINUTE")
            try:
                proof = _proof(fd, end, approval_pin, fixture, now)
            except FileNotFoundError:
                if old:
                    return report("BLOCKED", "MINUTE_EVIDENCE_LOST")
                return report("WAITING", "MINUTE_EVIDENCE_PENDING")
            original_at = instant(old[ids[0]]["available_at"]) if old else now
            rows, status = _bars(fd, end, approval_pin, plan, sessions, ids, proof, original_at)
            with feed.book.transaction():
                now = _observed(now, fixture)
                check(now >= first_read, "CLOCK_REVERSED")
                check(intake._approved(fd, root, approval_pin, now)[0] == plan, "RECHECK")
                check(snapshot(now) == (old, previous), "MINUTE_CONFLICT")
                if old:
                    check(
                        original_at <= now
                        and all(
                            old[row["symbol"]] == dict(row, available_at=original_at.isoformat())
                            for row in rows
                        ),
                        "MINUTE_CHANGED",
                    )

                before, now = now, _observed(now, fixture)
                check(before <= now < instant(plan["valid_until"]), "RECHECK_CLOCK")
                check(snapshot(now) == (old, previous), "MINUTE_CONFLICT")
                stored = old
                if not old:
                    check(latency_status(now - end) == "READY", "LATE_MINUTE")
                    stored = {}
                    for row in rows:
                        check(
                            row["valid_until"] is None or now < instant(row["valid_until"]),
                            "EXPIRED_MESSAGE",
                        )
                        stored[row["symbol"]] = dict(row, available_at=now.isoformat())
                        feed.put(stored[row["symbol"]], received=now.isoformat())
                    feed.db.execute(
                        "INSERT INTO imports VALUES (?,?,?,?)",
                        (_reference(ids, approval_pin, end), "minute", len(rows), None),
                    )

                if confirm is not None:
                    confirm()
                before, now = now, _observed(now, fixture)
                check(before <= now < instant(plan["valid_until"]), "COMPLETE_CLOCK")
                if not old:
                    check(latency_status(now - end) == "READY", "LATE_MINUTE")
                    check(
                        all(r["valid_until"] is None or now < instant(r["valid_until"]) for r in rows),
                        "EXPIRED_MESSAGE",
                    )
                # A status receipt can become visible while the files or the
                # write are checked. This last veto is inside the transaction.
                check(snapshot(now) == (stored, previous), "MINUTE_CONFLICT")
            return report(status, rows=0 if old else len(rows), duplicate=bool(old))
    except intake._ERRORS + (sqlite3.IntegrityError,) as exc:
        code = str(exc) if type(exc) is ValueError else ""
        return report("BLOCKED", code if re.fullmatch("[A-Z][A-Z0-9_]*", code) else "INVALID_MINUTE")
