"""Owner-only LIVE-01 minute inbox. No fetch, timer, publication or approval authority."""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path

from .core import ET, canonical, check, decode, digest, instant, validate
from .health import Guard, Signal
from .intraday import MinuteTape
from .market_feed import _directory, _read, _save
from .shadow_exchange import private_dir
from .slots import MINUTE, latency_status
from .trading_clock import calendar_rows

_EMPTY = "NO_APPROVED_MINUTE_SOURCE"
_ERRORS = (ValueError, OSError, KeyError, TypeError, AttributeError, OverflowError, RecursionError)
_KINDS = {"market_index", "sector_index", "equity"}


def _now():
    return datetime.now(timezone.utc)


def _status(at, status, *reasons):
    return dict(as_of=at.isoformat(), status=status, reason_codes=list(reasons),
                ofi_mode="MISSING", released=False)


def _location(fd, root):
    info = os.fstat(fd)
    local = Path("/private/tmp") if Path("/private/tmp").exists() else Path("/tmp")
    check(info.st_dev == local.stat().st_dev and os.path.samestat(info, root.lstat()),
          "LOCAL_STORAGE")
    return digest(canonical([str(root), info.st_dev, info.st_ino]))


def _id(value):
    return type(value) is str and value and value == value.strip()


def _approved(fd, root, pin, now):
    raw = _read(fd, "approval.json")
    check(type(pin) is str and digest(raw) == pin, "APPROVAL_PIN")
    plan = decode(raw)
    check(set(plan) == {"location", "run_id", "reviewer", "approved_at", "valid_until",
                       "calendar_available_at", "calendar_version", "session_date", "feeds",
                       "code_version", "data_version", "purpose"}
          and plan["purpose"] == "LIVE-01/minute-shadow" and plan["location"] == _location(fd, root)
          and all(_id(plan[k]) for k in ("reviewer", "run_id", "code_version", "data_version"))
          and plan["reviewer"].casefold() not in ("data", "part2"), "APPROVAL_SCOPE")
    day = now.astimezone(ET).date()
    check(plan["session_date"] == day.isoformat() and instant(plan["calendar_available_at"])
          <= instant(plan["approved_at"]) <= now < instant(plan["valid_until"]), "APPROVAL_TIME")
    feeds = plan["feeds"]
    check(type(feeds) is dict and {_f["kind"] for _f in feeds.values()} == _KINDS
          and sum(f["kind"] == "market_index" for f in feeds.values()) == 1, "COVERAGE")
    sessions = {}
    for key, feed in feeds.items():
        equity = feed["kind"] == "equity"
        check(_id(key) and set(feed) == {"kind", "exchange", "venue_scope", "source_ref",
                                         "sector", "adjustment_version"}
              and _id(feed["source_ref"]) and _id(feed["venue_scope"]), "FEED")
        if equity:
            check(_id(feed["adjustment_version"]) and feeds[feed["sector"]]["kind"] == "sector_index",
                  "SECTOR")
        else:
            check(feed["adjustment_version"] is None and feed["sector"] is None, "INDEX")
        row, = calendar_rows(day, day, available_at=plan["calendar_available_at"],
                             exchange=feed["exchange"])
        check(row["open_at"] and row["calendar_version"] == plan["calendar_version"]
              and instant(plan["approved_at"]) < instant(row["open_at"]), "SESSION")
        sessions[key] = row
    check({f["sector"] for f in feeds.values() if f["kind"] == "equity"} ==
          {k for k, f in feeds.items() if f["kind"] == "sector_index"}, "SECTOR_MAP")
    return plan, sessions


def _index_held(feeds, state):
    """Every approved index is shared, even if restored under its own name."""
    return any(key in feeds and feeds[key]["kind"] != "equity"
               for key in state.get("instruments", {}))


def minute_status(root=None, *, approval_pin=None):
    """Read only the current authorization, never infer coverage from a file's presence."""
    now = _now()
    if root is None or not approval_pin:
        return _status(now, _EMPTY, _EMPTY)
    try:
        root = private_dir(Path(root))
        with _directory(root) as fd:
            _approved(fd, root, approval_pin, now)
        return _status(now, "APPROVED_SOURCE_ONLY")
    except _ERRORS:
        return _status(now, _EMPTY, _EMPTY, "INVALID_APPROVAL")


def _packet(fd, key, plan, pin, end, now, verified):
    feed = plan["feeds"][key]
    name = digest(canonical([pin, key, end.isoformat()]))
    envelope = _read(fd, name + ".envelope")
    check(type(verified) in (set, frozenset) and digest(envelope) in verified, "UNVERIFIED_PACKET")
    env = decode(envelope)
    validate("communicate.envelope", env)
    versions = dict(data=plan["data_version"], code=plan["code_version"], model=None, prompt=None,
                    factor=None, rules="LIVE-01", parameter="LIVE-01")
    check(env["message_type"] == "markets.bar" and env["producer"] == "data"
          and env["consumer"] == "part2" and env["run_id"] == plan["run_id"]
          and env["message_id"] == name and env["parent_run_id"] is None
          and env["versions"] == versions and env["calendar_version"] == plan["calendar_version"]
          and env["is_shadow"] and not env["is_backfill"] and env["status"] == "READY"
          and not env["depends_on"] and not env["reason_codes"] and not env["missing_fields"]
          and env["input_snapshot_refs"] == [feed["source_ref"]]
          and env["approval_ref"] == pin and env["quality_ref"] is env["review_ref"] is None
          and env["payload_ref"] == "local:" + env["snapshot_hash"], "PACKET")
    raw = _read(fd, name + ".bar")
    check(digest(raw) == env["snapshot_hash"], "BAR_HASH")
    bar = decode(raw)
    validate("markets.bar", bar)
    check(instant(bar["bar_end"]) == end == instant(env["as_of"])
          and end <= instant(bar["received_at"]) <= instant(bar["available_at"])
          <= instant(env["generated_at"]) <= instant(env["ingested_at"])
          <= instant(env["available_at"]) <= instant(env["effective_from"]) <= now, "CLOCK")
    check(bar["currency"] == "USD" and bar["venue_scope"] == feed["venue_scope"]
          and bar["adjustment_version"] == feed["adjustment_version"]
          and (feed["kind"] == "equity" or bar["corporate_action_as_of"] is None)
          and set(bar["missing_fields"]) <= {"volume", "vwap", "spread_bps"}, "BASIS")
    if env["valid_until"] is not None:
        check(instant(env["valid_until"]) > now, "EXPIRED_MESSAGE")
    return envelope, raw, env


def _store(fd, end, pin, packets):
    raw = canonical(dict(approval=pin, end=end.isoformat(),
                         packets={k: [env.decode(), bar.decode()] for k, (env, bar, _) in packets.items()}))
    name = end.strftime("%Y%m%dT%H%MZ")
    _save(fd, name + ".batch", raw)
    os.fsync(fd)
    stored = _now()
    receipt = canonical(dict(batch=digest(raw), stored_at=stored.isoformat(), approval=pin))
    _save(fd, name + ".receipt", receipt)
    os.fsync(fd)
    return stored, digest(receipt)


class MinuteReceiver:
    """Single caller per day, starting at the open. Reuse the restored Guard across sessions."""

    def __init__(self, root, *, approval_pin, guard):
        check(isinstance(guard, Guard), "GUARD")
        self.root, self.pin, self.guard = root, approval_pin, guard
        self._identity = (root, approval_pin, guard)
        self._tapes = {}
        self._previous = None

    def receive(self, *, end, verified_packets):
        now = _now()
        try:
            check(self._identity == (self.root, self.pin, self.guard), "RECEIVER_CHANGED")
            root = private_dir(Path(self.root))
            with _directory(root) as fd:
                plan, sessions = _approved(fd, root, self.pin, now)
                return self._receive(fd, root, plan, sessions, instant(end), now, verified_packets)
        except _ERRORS:
            code = _EMPTY if minute_status(self.root, approval_pin=self.pin)["status"] == _EMPTY else "INVALID_INTAKE"
            self.guard._trip(None, (code,))
            return _status(_now(), "BLOCKED" if code != _EMPTY else code, code)

    def _receive(self, fd, root, plan, sessions, end, now, verified):
        sample = next(iter(sessions.values()))
        opening = instant(sample["open_at"])
        if not (opening < end <= instant(sample["close_at"]) and end <= now
                and not (end - opening) % MINUTE):
            return _status(now, "BLOCKED", "MINUTE_GRID")
        if self._previous is not None and end <= self._previous:
            return _status(now, "BLOCKED", "REPLAY")
        if end != (self._previous or opening) + MINUTE:
            self.guard._trip(None, ("MINUTE_GAP",))
            return _status(now, "BLOCKED", "MINUTE_GAP")
        feeds = plan["feeds"]
        if _index_held(feeds, self.guard.snapshot()):
            self.guard._trip(None, ("INDEX_GUARD",))
        packets = {}
        for key, feed in feeds.items():
            if key not in self._tapes:
                self._tapes[key] = MinuteTape(sessions[key], instrument_id=key, kind=feed["kind"],
                                               approved_sources=[feed["source_ref"]], as_of=plan["approved_at"])
            try:
                packets[key] = _packet(fd, key, plan, self.pin, end, now, verified)
            except _ERRORS:
                continue
        stored, receipt = _store(fd, end, self.pin, packets)
        check(now <= stored, "STORAGE_CLOCK")
        valid = {}
        for key, (_, raw, env) in packets.items():
            try:
                self._tapes[key].append(raw, expected_hash=env["snapshot_hash"],
                                        frozen_at=stored.isoformat())
                valid[key] = self._tapes[key].snapshot_health(1)
            except _ERRORS:
                continue
        check(_approved(fd, root, self.pin, stored)[0] == plan, "RECHECK")
        final = _now()
        check(stored <= final < instant(plan["valid_until"]), "RECHECK_CLOCK")
        self._previous = end
        for key, row in list(valid.items()):
            until = packets[key][2]["valid_until"]
            if until is not None and instant(until) <= final:
                del valid[key]
            else:
                row["available_at"] = final.isoformat()
        market = next(k for k, f in feeds.items() if f["kind"] == "market_index")
        for key, feed in feeds.items():
            if feed["kind"] != "equity":
                continue
            signal = Signal(key, plan["session_date"], 1, end.isoformat(), receipt)
            health = dict(equity=valid.get(key), market=valid.get(market), sector=valid.get(feed["sector"]))
            halted = valid.get(key, {}).get("status") == "HALTED"
            self.guard.inspect(signal, at=final.isoformat(), health=health,
                               halted=halted, warm=not halted, within_window=True)
        # Schema checks and guard work also consume part of the ten-second budget.
        completed = _now()
        check(final <= completed < instant(plan["valid_until"]), "COMPLETE_CLOCK")
        reasons = []
        if latency_status(completed - end) != "READY":
            self.guard._trip(None, ("LATENCY", latency_status(completed - end)))
            reasons.append("LATE_MINUTE")
        for key, feed in feeds.items():
            if key in valid:
                until = packets[key][2]["valid_until"]
                if until is not None and instant(until) <= completed:
                    self.guard._trip(key if feed["kind"] == "equity" else None, ("EXPIRED_MINUTE",))
                    del valid[key]
            if valid.get(key, {}).get("status") != "READY":
                reasons.append(feed["kind"].upper() + "_UNAVAILABLE")
        state = self.guard.snapshot()
        if state:
            reasons.append("CIRCUIT_OPEN")
        result = _status(completed, "BLOCKED" if reasons else "MINUTE_ONLY", *dict.fromkeys(reasons))
        result.update(receipt=receipt, stored_at=stored.isoformat(), end=end.isoformat(),
                      expected=len(feeds), ready=sum(r["status"] == "READY" for r in valid.values()))
        # An unavailable name cannot suppress an independently healthy name.
        # Keep a global index outage (or missed deadline) closed for everyone.
        good = {k for k, f in feeds.items() if f["kind"] == "equity"
                and valid.get(k, {}).get("status") == "READY"
                and k not in state.get("instruments", {})}
        indices = {k for k, f in feeds.items() if f["kind"] != "equity"}
        if good and not state.get("global") and all(
                valid.get(k, {}).get("status") == "READY" for k in indices):
            permitted = good | {feeds[k]["sector"] for k in good} | {market}
            result["status"] = "PARTIAL_MINUTE" if reasons else "MINUTE_ONLY"
            result["bars"] = {k: dict(raw=raw, expected_hash=env["snapshot_hash"],
                                      frozen_at=completed.isoformat())
                              for k, (_, raw, env) in packets.items() if k in permitted}
        return result
