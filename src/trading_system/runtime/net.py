"""Predeclared single-position cost audit for the isolated six-minute signal."""
from __future__ import annotations

from collections import Counter
from math import expm1, fsum

from ..core import instant
from ..fills import _first_pair
from ..slots import HORIZON
from .inputs import Feed
from .restrictions import trade_spans, crosses
from .review_io import executions
from .signal_checks import _execution, review_cutoff


class ExecutionAudit:
    """Block an aggregate if a required executable decision lacks evidence."""

    def __init__(self, book, sessions, at):
        self.at = instant(at)
        self.feed = Feed(book)
        self.sessions = sessions
        self.end = at
        self.fills = {}
        self.interruptions = {}
        self.counts = Counter()
        self.trades = []
        self.until = None
        self.gaps = Counter()

    def record(self, row):
        p = row["prediction"]
        if p.get("mean_bps") is None:
            return
        if p.get("model_used") == "WARMUP_DRIFT":
            self.counts["planned_warmup"] += 1
            return
        issued = instant(p["issued_at"])
        day, slot, symbol = row["day"], row["slot"], row["symbol"]
        session = self.sessions[day]
        close = instant(session["close_at"])
        if issued + HORIZON >= close:
            self.counts["no_time_to_exit"] += 1
            return
        if self.until and issued <= self.until:
            self.counts["overlap_skipped"] += 1
            return
        self.counts["decisions"] += 1
        cost = p.get("cost_bps")
        if cost is None:
            self.gaps["NO_COST"] += 1
            return
        if abs(p["mean_bps"]) <= cost and p["direction"] == "NONE":
            self.counts["below_cost"] += 1
            return
        sign = 1 if p["mean_bps"] > 0 else -1
        if (
            p["direction"] != ("UP" if sign > 0 else "DOWN")
            or abs(p["mean_bps"]) <= cost
            or cost != row["features"].get("cost_bps")
        ):
            self.gaps["COST_THRESHOLD"] += 1
            return
        if symbol not in self.fills:
            self.fills[symbol] = executions(self.feed, symbol, self.end)
        evidence = self.fills[symbol].get((day, slot))
        if not evidence:
            self.gaps["NO_EXECUTION"] += 1
            return
        item = dict(day=day, slot=slot, cost=cost, row=dict(execution=evidence, features=row["features"]))
        trade = _execution(item, issued, close, review_cutoff(day, self.at))
        if not trade:
            self.gaps["NO_EXECUTION"] += 1
            return
        times = [instant(x["at"]) for x in evidence["points"]]
        pair, _ = _first_pair(times, issued, close)
        if not pair or times[0] < instant(session["open_at"]):
            self.gaps["CLOCK"] += 1
            return
        i, j = pair
        if (symbol, day) not in self.interruptions:
            self.interruptions[symbol, day] = trade_spans(self.feed, symbol, day, self.end)
        if crosses(self.interruptions[symbol, day], issued, times[j]):
            self.gaps["TRADING_INTERRUPTION"] += 1
            return
        self.until = times[j]
        gross, stress = trade
        self.trades.append(
            dict(
                day=day,
                slot=slot,
                entered=times[i].isoformat(),
                exited=times[j].isoformat(),
                gross_bps=sign * gross,
                cost_bps=cost,
                stress_bps=stress,
                net_bps=sign * gross - cost,
                source=evidence["verified_ref"],
            )
        )

    def result(self):
        can_measure = self.trades and not self.gaps
        value = pressure = None
        if can_measure:
            value = expm1(fsum(x["net_bps"] for x in self.trades) / 10000)
            pressure = expm1(fsum(x["gross_bps"] - x["stress_bps"] for x in self.trades) / 10000)
        return dict(
            net_return=value,
            net_reason=None if value is not None else "NO_VERIFIED_EXECUTABLE_ROUND_TRIPS",
            execution=dict(
                policy="Q31_S36_SINGLE_POSITION_LOG_BPS_1",
                counts=dict(self.counts),
                gaps=dict(self.gaps),
                completed=len(self.trades),
                stress_return=pressure,
                simulated=True,
                orders=False,
            ),
        )
