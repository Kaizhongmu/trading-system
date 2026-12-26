"""Validate the M3 prefix already in the journal before this process took over."""
from __future__ import annotations

import sqlite3

from .. import minute_intake as intake
from ..core import canonical, check, decode, digest, instant
from ..market_feed import _directory
from ..shadow_exchange import private_dir
from . import minute_bridge as bridge
from .connections import minute_source
from .inputs import names, utc


class RestoredMinutes:
    """A new receiver checks new imports. Only earlier committed inputs need recovery."""

    def __init__(self, feed):
        self.feed = feed
        self.bound = 0
        if feed.book.mode in ("fixture", "local"):
            self.bound = feed.db.execute("SELECT coalesce(max(rowid),0) FROM inputs").fetchone()[0]
        self.checked = set()

    def gap(self, settings, at, day, end, *, preview=False):
        if not self.bound:
            return None
        ids = names(settings)[:3]
        try:
            # A future minute can be physically present in a fixture. A restored
            # price does not become readable until both of its clocks have passed.
            todo = set()
            for seq, raw in self.feed.db.execute(
                """SELECT rowid,data FROM inputs WHERE kind='minute' AND day=? AND ready<=?
                   AND stop<=? AND rowid<=? AND symbol IN (?,?,?)""",
                (day, utc(at), utc(end.isoformat()), self.bound, *ids),
            ):
                if (ids, seq) in self.checked:
                    continue
                item = decode(raw)
                if "decision" in item or "approval" in item:
                    todo.add((seq, instant(item["end"])))
                else:
                    self.checked.add((ids, seq))
            if not todo:
                return None
            root, pin = minute_source(self.feed.book.root.parent, day)
            root = private_dir(root)
            with _directory(root) as fd:
                plan, sessions = intake._approved(fd, root, pin, instant(at))
                check(bridge._selection(plan, settings) == ids, "MINUTE_SELECTION")
                for t in sorted({t for _, t in todo}):
                    self._restore(fd, t, pin, plan, sessions, ids, at, day)
            # Remember only complete successes, scoped to this engine and exact
            # immutable input row. A restart must re-open the original documents.
            if not preview:
                self.checked.update((ids, seq) for seq, _ in todo)
        except intake._ERRORS + (sqlite3.Error,) as exc:
            if str(exc) == "GLOBAL_GUARD":
                return "MARKET_MINUTE_GUARD"
            if str(exc) == "EQUITY_GUARD":
                return "SYMBOL_MINUTE_GUARD"
            return "MARKET_MINUTE_EVIDENCE"
        return None

    def _restore(self, fd, end, pin, plan, sessions, ids, at, day):
        old = bridge._existing(self.feed, ids, pin, day, end)
        first = instant(old[ids[0]]["available_at"])
        check(first <= instant(at), "MINUTE_CLOCK")
        proof = bridge._proof(fd, end, pin, self.feed.book.mode == "fixture", first)
        stamp, _, packets = proof
        decision = digest(canonical(stamp))
        for symbol in ids:
            item = old[symbol]
            envelope, bar = packets[symbol]
            check(
                instant(item["available_at"]) == first
                and item["decision"] == decision
                and item["receipt"] == stamp["receipt"]
                and item["bar_hash"] == digest(bar.encode())
                and item["envelope"] == digest(envelope.encode()),
                "MINUTE_CHANGED",
            )
        bridge._guard_scope(plan, ids, stamp["guard"])
        if stamp["status"] == "MINUTE_ONLY":
            check(all(stamp["allowed"].get(k) == old[k]["bar_hash"] for k in ids), "DECISION_BAR")
        else:
            # The earlier receiver could also store an interruption without an
            # equity price. Keep the original M3 decision and halt handling.
            rows, _ = bridge._bars(fd, end, pin, plan, sessions, ids, proof, first)
            check(
                all(old[r["symbol"]] == dict(r, available_at=first.isoformat()) for r in rows),
                "MINUTE_CHANGED",
            )
