"""M3 transformations shared by offline replay and the slot reader.

The caller resolves the calendar, source permissions and immutable, as-of
versions via communicate. A tape belongs to one instrument and one session.
No network requests, prediction, label access or parameter selection here.
"""
from __future__ import annotations

from datetime import timedelta
from math import fsum, isfinite, sqrt

from .core import check, decode, digest, instant, validate
from .observations import log_bps, range_position, volume_ratio
from .sessions import trading_days, validate_session
from .slots import MINUTE as _MINUTE, latency_status, step

_KINDS = ("equity", "market_index", "sector_index")


def _finite(x):
    return type(x) in (int, float) and isfinite(x)


def _minute_clock(start, end, received, ready, *, cursor, close, frozen):
    check(start == cursor and end == cursor + _MINUTE <= close, "NONCONTIGUOUS_MINUTE")
    check(end <= received <= ready <= frozen, "UNAVAILABLE_MINUTE")


def _slot_position(opening, end, close, slot_minutes):
    width = step(slot_minutes)
    check(opening < end <= close and not (end - opening) % width,
          "SLOT_ALIGNMENT")
    # Position within the ET half-hour containing the *start* of this slot.
    index = (end - opening) // _MINUTE - slot_minutes
    return divmod(index, 30)


class MinuteTape:
    """Validate and pin each closed minute once. The same index can serve many stocks.

    Consumer handles faults at tape.scope. Frozen source bytes, including
    corrections, are never replaced in place. Rebuild a new tape for a replay.
    """

    def __init__(self, session, *, instrument_id, kind, approved_sources, as_of):
        validate_session(session, as_of)
        check(session["session_type"] != "closed" and kind in _KINDS, "TAPE_SCOPE")
        check(isinstance(approved_sources, (list, tuple, set, frozenset)), "TAPE_SOURCE")
        self.sources = frozenset(approved_sources)
        check(self.sources and all(type(s) is str and s.strip()
                                   for s in (instrument_id, *self.sources)), "TAPE_SOURCE")
        self.kind, self.instrument = kind, instrument_id
        self.scope = "INSTRUMENT" if kind == "equity" else "ALL"
        self.day, self.calendar = session["session_date"], session["calendar_version"]
        self.opening, self.close = instant(session["open_at"]), instant(session["close_at"])
        self.cursor, self.frozen = self.opening, instant(as_of)
        self._rows, self._refs = [], []
        self._basis, self._reset, self._max_delay = None, 0, timedelta()

    def append(self, raw, *, expected_hash, frozen_at):
        check(digest(raw) == expected_hash, "UNVERIFIED_MINUTE")
        bar = decode(raw)
        validate("markets.bar", bar)
        check((bar["instrument_id"], bar["kind"], bar["session_date"], bar["session"]) ==
              (self.instrument, self.kind, self.day, "regular")
              and bar["source_ref"] in self.sources, "MINUTE_SCOPE")
        end = instant(bar["bar_end"])
        ready, frozen = instant(bar["available_at"]), instant(frozen_at)
        _minute_clock(instant(bar["bar_start"]), end, instant(bar["received_at"]), ready,
                      cursor=self.cursor, close=self.close, frozen=frozen)
        check(self.frozen <= frozen, "FREEZE_ORDER")
        equity = self.kind == "equity"
        basis = (bar["venue_scope"], bar["currency"], bar["adjustment_version"])
        check(all(v.strip() for v in basis[:2]) and self._basis in (None, basis), "MIXED_BASIS")
        if equity:
            check(bar["price_basis"] == "adjusted" and bar["adjustment_version"].strip()
                  and instant(bar["corporate_action_as_of"]) <= ready, "ADJUSTMENT")
        status = bar["halt_status"]
        check(status in (("trading", "halted", "resumed") if equity
                         else ("trading", "not_applicable")), "TRADE_STATUS")
        if status in ("halted", "resumed"):
            self._reset = len(self._rows) + 1
        else:
            missing = set(bar["missing_fields"])
            check(not missing.intersection({"open", "high", "low", "close"})
                  and (not equity or "volume" not in missing), "MISSING_OHLCV")
            for field in ("open", "close"):
                range_position(bar[field], bar["low"], bar["high"])
            for field in ("volume", "vwap", "spread_bps"):
                check((bar[field] is None) == (field in missing), "MINUTE_MISSING_FIELDS")
            if bar["vwap"] is not None:
                range_position(bar["vwap"], bar["low"], bar["high"])
        self._rows.append(bar)
        self._refs.append((bar["source_ref"], expected_hash))
        self._basis = basis
        self._max_delay = max(self._max_delay, ready - end)
        self.cursor, self.frozen = end, frozen

    def halt_gap(self, *, raw, expected_hash, frozen_at):
        """Reserve whole minutes with an independently verified halt, without fake OHLC."""
        check(self.kind == "equity" and digest(raw) == expected_hash, "HALT_EVIDENCE")
        gap = decode(raw)
        end, ready = instant(gap["end"]), instant(gap["available_at"])
        frozen = instant(frozen_at)
        count, partial = divmod(end - self.cursor, _MINUTE)
        check(gap["instrument_id"] == self.instrument and gap["source_ref"] in self.sources
              and gap["status"] == "halted" and instant(gap["start"]) == self.cursor
              and count > 0 and not partial and end <= self.close and end <= ready <= frozen
              and self.frozen <= frozen, "HALT_SCOPE")
        self._rows.extend([None] * count)
        self._refs.append((gap["source_ref"], expected_hash))
        self._reset = len(self._rows)
        self.cursor, self.frozen = end, frozen

    def snapshot_health(self, slot_minutes):
        """Current observation only. Guard checks its end against the requested slot.

        A missing minute prevents all later appends from advancing the cursor.
        Never replace this end with the requested end, even on a recoverable gap.
        """
        width = step(slot_minutes)
        if not self._rows:
            status = "UNAVAILABLE"
        elif self._max_delay > width:
            status = "STALE"
        elif self._reset == len(self._rows):
            status = "HALTED"
        else:
            status = "READY"
        return dict(status=status, end=self.cursor.isoformat(), available_at=self.frozen.isoformat())

    def _require(self, kind, end, frozen, slot_minutes):
        check(self.kind == kind and self.cursor == end and self.frozen <= frozen,
              "INCOMPLETE_" + self.scope)
        check(self._max_delay <= step(slot_minutes), "STALE_" + self.scope)


def _blocks(count, reset, width):
    """Indices of whole periods, anchored to the exchange open, after any halt."""
    first = ((reset + width - 1) // width) * width
    return range(first, count - width + 1, width)


def _candles(rows, reset, width):
    for start in _blocks(len(rows), reset, width):
        bars = rows[start:start + width]
        first, last = bars[0], bars[-1]
        yield dict(instrument_id=first["instrument_id"], session_date=first["session_date"],
                   adjustment_version=first["adjustment_version"], halt_status="trading",
                   bar_start=first["bar_start"], bar_end=last["bar_end"],
                   available_at=max((b["available_at"] for b in bars), key=instant),
                   open=first["open"], close=last["close"],
                   high=max(b["high"] for b in bars), low=min(b["low"] for b in bars))


def _deviation(price, level, sigma_day_bps):
    check(_finite(price) and price > 0 and _finite(sigma_day_bps)
          and sigma_day_bps > 0, "PRICE_SCALE")
    if level is None:
        return None
    check(_finite(level) and level > 0, "LEVEL")
    return (price - level) / price * 10000 / sigma_day_bps


def _vwap(pairs):
    used = [(v, price) for v, price in pairs if v > 0]
    if not used or any(price is None for _, price in used):
        return None
    return fsum(v * price for v, price in used) / fsum(v for v, _ in used)


def _momentum(rows, width, *, from_open=False):
    if len(rows) < width:
        return None
    start = (rows[-width]["open"] if from_open or len(rows) == width
             else rows[-width - 1]["close"])
    return log_bps(start, rows[-1]["close"])


def _scaled_momentum(raw, scales, *, instrument, slot_end, frozen):
    """D292. Per-horizon sigmas in bps come from an independently audited mapping."""
    result, refs = {}, {}
    for n in (5, 15, 30):
        key = f"momentum_{n}m"
        value = raw[key + "_bps"]
        result[key] = None
        if value is None or scales is None or n not in scales:
            continue
        row = scales[n]
        check(row["instrument_id"] == instrument and row["minutes"] == n
              and instant(row["slot_end"]) == slot_end
              and instant(row["available_at"]) <= frozen and row["reference_ref"].strip(),
              "MOMENTUM_SCOPE")
        sigma = row["sigma_bps"]
        if sigma is not None:
            check(_finite(sigma) and sigma >= 0, "MOMENTUM_SCALE")
            if sigma > 0:
                result[key] = value / sigma
                refs[key] = row["reference_ref"]
    return result, refs


def raw_factors(equity, market, sector, *, slot_end, available_at, slot_minutes,
                previous_close, sigma_day_bps, evening_ratio=None, volume_history=(),
                benchmark_betas=None, position_basis=None, momentum_scales=None):
    """Use audited prior-card inputs and optional same-slot volume history only.

    Returns raw diagnostics. Availability of a raw field never confers model
    eligibility. Callers require all selected factors to be warm and verified.
    """
    from .candles import candle_features, interactions

    end, frozen = instant(slot_end), instant(available_at)
    position = _slot_position(equity.opening, end, equity.close, slot_minutes)
    check(latency_status(frozen - end) == "READY", "SLOT_DEADLINE")
    tapes = (equity, market, sector)
    check(len({t.instrument for t in tapes}) == 3 and
          len({(t.day, t.opening, t.close, t.calendar) for t in tapes}) == 1, "TAPE_ALIGNMENT")
    # Inspect both index clocks first. Their failure must not be masked by a
    # simultaneous local fault. Callers also pass all three snapshots to Guard.
    for tape, kind in ((market, "market_index"), (sector, "sector_index"), (equity, "equity")):
        tape._require(kind, end, frozen, slot_minutes)
    all_rows = equity._rows
    reset = equity._reset
    rows = all_rows[reset:]
    check(len(rows) >= slot_minutes, "HALTED_OR_WARMUP")
    check(all_rows[0] and all_rows[0]["halt_status"] == "trading", "OPEN_UNAVAILABLE")
    opened, last = all_rows[0]["open"], rows[-1]["close"]
    slots = _blocks(len(all_rows), reset, slot_minutes)
    average = (fsum(all_rows[i + slot_minutes - 1]["close"] for i in slots[-10:]) / 10
               if len(slots) >= 10 else None)
    # A halt boundary may omit executions. Never estimate a whole-day VWAP
    # from the post-resumption tail, nor silently discard missing minutes.
    vwap = None if reset else _vwap((r["volume"], r["vwap"]) for r in rows)
    volume = fsum(r["volume"] for r in rows[-slot_minutes:])
    first_slot = len(rows) == slot_minutes
    raw = {f"momentum_{n}m_bps": _momentum(rows, n) for n in (5, 15, 30)}
    scaled, scale_refs = _scaled_momentum(raw, momentum_scales, instrument=equity.instrument,
                                          slot_end=end, frozen=frozen)
    raw.update(scaled)
    raw.update(ma10_distance=_deviation(last, average, sigma_day_bps),
               vwap_distance=_deviation(last, vwap, sigma_day_bps),
               volume_ratio=volume_ratio(volume, tuple(volume_history)),
               spread_bps=rows[-1]["spread_bps"],
               slot_bps=_momentum(rows, slot_minutes),
               market_bps=_momentum(market._rows, slot_minutes, from_open=first_slot),
               sector_bps=_momentum(sector._rows, slot_minutes, from_open=first_slot))
    check(position_basis in (None, "signed_price_sigma"), "POSITION_BASIS")
    for side, bound in (("high", max), ("low", min)):
        level = bound(r[side] for r in rows) if position_basis and not reset else None
        raw[side + "_distance"] = _deviation(last, level, sigma_day_bps)
    raw["residual_bps"] = None
    if benchmark_betas is not None:
        market_beta, sector_beta = benchmark_betas
        check(_finite(market_beta) and _finite(sector_beta), "BENCHMARK_BETAS")
        raw["residual_bps"] = (raw["slot_bps"] - market_beta * raw["market_bps"]
                               - sector_beta * raw["sector_bps"])
    check(all(v is None or _finite(v) for v in raw.values()), "FACTOR_OVERFLOW")
    patterns = {}
    for width in (2, 6, 12):
        patterns[width] = candle_features(
            list(_candles(all_rows, reset, width)), slot_end=slot_end, available_at=available_at,
            slot_minutes=slot_minutes, period_minutes=width, evening_ratio=evening_ratio,
            previous_close=None if reset else previous_close)
        patterns[width]["interactions"] = interactions(
            patterns[width]["flags"], high_distance=raw["high_distance"],
            low_distance=raw["low_distance"], vwap_distance=raw["vwap_distance"])
    return dict(instrument_id=equity.instrument, target_session=equity.day,
                slot_minutes=slot_minutes, slot_end=slot_end, available_at=available_at,
                position=position, realized_overnight_bps=log_bps(previous_close, opened),
                r_sofar_bps=log_bps(opened, last), post_reset_minutes=len(rows),
                raw=raw, missing=tuple(k for k, v in raw.items() if v is None),
                momentum_scale_refs=scale_refs,
                candles=patterns, inputs=tuple(tuple(t._refs) for t in tapes),
                blockers=("R02_UNRESOLVED",))


def same_slot_history(points, *, sessions, slot_end, slot_minutes, fit_at, series_ref, size):
    """Select an audited single-series history. Preserve gaps at calendar positions.

    series_ref binds instrument, feature, transform version and basis externally.
    The supplied exchange calendar must include the target day and all history.
    """
    check(size in (20, 40, 252) and type(size) is int and series_ref.strip(), "REFERENCE")
    sessions = tuple(sessions)
    dates = trading_days(sessions, fit_at)
    calendar = {s["session_date"]: s for s in sessions}
    end, frozen = instant(slot_end), instant(fit_at)
    target = calendar[dates[-1]]
    check(frozen <= instant(target["open_at"]), "FUTURE_FIT")
    position = _slot_position(instant(target["open_at"]), end,
                              instant(target["close_at"]), slot_minutes)
    days = dates[-size - 1:-1]
    values = {}
    for point in points:
        day = point["session_date"]
        check(day in days and day not in values and point["series_ref"] == series_ref
              and type(point["slot_minutes"]) is int and point["slot_minutes"] == slot_minutes,
              "HISTORY_SCOPE")
        session = calendar[day]
        at = instant(point["slot_end"])
        check(_slot_position(instant(session["open_at"]), at,
                             instant(session["close_at"]), slot_minutes) == position,
              "WRONG_POSITION")
        ready = instant(point["available_at"])
        check(at <= ready <= frozen and latency_status(ready - at) == "READY", "LATE_REFERENCE")
        values[day] = point["value"]
    return tuple(values.get(d) for d in days)


def _quantile(sorted_values, percent, method):
    n = len(sorted_values)
    if method == "nearest_rank":
        return sorted_values[(n * percent + 99) // 100 - 1]
    check(method == "linear", "QUANTILE_METHOD")
    left, fraction = divmod((n - 1) * percent, 100)
    return sorted_values[left] + (sorted_values[left + 1] - sorted_values[left]) * fraction / 100


def normalize_diagnostic(value, history, *, window, binary, variance_ddof, quantile_method):
    """Arithmetic on same_slot_history output. R02 is unresolved in both scenarios."""
    check(type(window) is int and window in (20, 40) and type(binary) is bool, "R02_SCENARIO")
    result = dict(window=window, diagnostic=None, blockers=("R02_UNRESOLVED",))
    required = window if binary else 252
    check(len(history) <= required, "EXTRA_HISTORY")
    if value is None or len(history) < required or None in history:
        return dict(result, reason="MISSING_OR_WARMUP")
    if binary:
        check(variance_ddof is None and quantile_method is None
              and all(type(v) is bool for v in (*history, value)), "BINARY_HISTORY")
        return dict(result, diagnostic=int(value) - sum(history) / window, reason=None)
    check(type(variance_ddof) is int and variance_ddof in (0, 1)
          and all(_finite(v) for v in (*history, value)), "CONTINUOUS_HISTORY")
    ordered = sorted(history)
    lo, hi = (_quantile(ordered, percent, quantile_method) for percent in (1, 99))
    sample = [min(hi, max(lo, x)) for x in history[-window:]]
    mean = fsum(sample) / window
    deviation = sqrt(fsum((x - mean) ** 2 for x in sample) / (window - variance_ddof))
    if not deviation or min(sample) == max(sample):
        return dict(result, reason="ZERO_SCALE")
    z = (min(hi, max(lo, value)) - mean) / deviation
    check(_finite(z), "INVALID_DIAGNOSTIC")
    return dict(result, diagnostic=z, reason=None, bounds=(lo, hi))
