"""Part 2 fail-closed slot decisions for the local replay process."""
from __future__ import annotations

from dataclasses import dataclass

from .core import check, instant, validate
from .slots import latency_status, step


@dataclass(frozen=True)
class Signal:
    instrument_id: str
    target_session: str
    slot_minutes: int
    slot_end: str
    quality_ref: str


def stopped(signal, at, *reasons, scope="INSTRUMENT"):
    """Construct the stop variant from scratch. Never copy an old prediction."""
    check(instant(at) >= instant(signal.slot_end), "STOP_TIME")
    payload = dict(vars(signal), kind="NO_PREDICTION", observed_at=at,
                   affected_scope=scope, reason_codes=list(dict.fromkeys(reasons)))
    validate("predictions.forecast", payload)
    return payload


def source_faults(health, end, received_by, minutes):
    """Inputs describe *current* required snapshots, not the latest cached success."""
    faults = []
    for name in ("market", "sector", "equity"):
        row = health.get(name) if isinstance(health, dict) else None
        if row is not None and not isinstance(row, dict):
            faults.append(name + "_INVALID")
            continue
        if not row or row.get("status") != "READY":
            faults.append(name + "_UNAVAILABLE")
            continue
        try:
            closed, ready = instant(row["end"]), instant(row["available_at"])
            if not (closed == end <= ready <= received_by and ready - closed <= step(minutes)
                    and latency_status(ready - end) == "READY"):
                faults.append(name + "_STALE")
        except (ValueError, KeyError, TypeError, AttributeError):
            faults.append(name + "_INVALID")
    return tuple(faults)


class Guard:
    """One shared guard for a replay. No reset on the next slot or new session.

    The persistent fault ledger, independent approval and completeness of
    restored faults are caller obligations. This is not a production daemon.
    """
    def __init__(self, restored):
        self._open = {}
        check(type(restored) is dict, "RESTORE")
        if not restored:
            return
        check(set(restored) == {"global", "instruments"} and
              type(restored["instruments"]) is dict, "RESTORE")
        for key, reasons in restored["instruments"].items():
            check(isinstance(key, str) and key.strip(), "SCOPE")
            self._open[key] = self._reasons(reasons)
        if restored["global"] is not None:
            self._open[None] = self._reasons(restored["global"])

    @staticmethod
    def _reasons(reasons):
        check(type(reasons) in (tuple, list) and reasons and
              all(type(r) is str and r.strip() for r in reasons), "RESTORE")
        return tuple(reasons)

    def snapshot(self):
        if not self._open:
            return {}
        return {"global": self._open.get(None),
                "instruments": {k: v for k, v in self._open.items() if k is not None}}

    def _trip(self, key, reasons):
        self._open[key] = tuple(dict.fromkeys((*self._open.get(key, ()), *reasons)))

    def inspect(self, signal, *, at, health, halted, warm, within_window):
        end, now = instant(signal.slot_end), instant(at)
        state = latency_status(now - end)
        key = signal.instrument_id
        check(all(type(v) is bool for v in (halted, warm, within_window)), "SLOT_STATE")
        step(signal.slot_minutes)
        # A tail slot is not expected to have a scheduled input or issue time.
        if not within_window:
            return stopped(signal, at, "INCOMPLETE_HORIZON")
        faults = source_faults(health, end, now, signal.slot_minutes)
        global_faults = [f for f in faults if not f.startswith("equity_")]
        local_faults = [f for f in faults if f.startswith("equity_")]
        if global_faults:
            self._trip(None, global_faults)
        if local_faults and not halted:
            self._trip(key, local_faults)
        if state != "READY" and warm and not halted:
            self._trip(None if global_faults else key, ("LATENCY", state))
        for scope in (None, key):
            if scope in self._open:
                return stopped(signal, at, "CIRCUIT_OPEN", *self._open[scope],
                               scope="ALL" if scope is None else "INSTRUMENT")
        if halted or not warm:
            return stopped(signal, at, "HALTED" if halted else "WARMING")
        return None
