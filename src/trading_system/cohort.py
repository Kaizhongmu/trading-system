"""Stage 1. Offline alignment of already authorized communicate snapshots.

Callers resolve source permissions, membership, primary share class, benchmark
mapping and immutable snapshot references independently of the input records.
No live data access, estimation policy, calibration or review signature here.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from math import fsum, isfinite, sqrt
import re

from .core import ET, canonical, check, digest, instant, validate
from .fiscal import check_batch, check_company
from .observations import checked_bar, log_bps, range_position
from .sessions import trading_days


def _ref(value):
    return isinstance(value, str) and value and value.strip() == value


def group_members(identities, *, category_id, representatives):
    """Resolve identity keys without counting repeated categories or share classes."""
    check(_ref(category_id), "CATEGORY")
    seen, primary, groups, excluded = {}, {}, defaultdict(list), []
    for company, instrument, role, category, status in identities:
        check(_ref(company) and _ref(category), "MEMBER_ID")
        check(role in ("regular", "start", "benchmark"), "ROLE")
        if role == "benchmark":
            check(instrument is None and status == "unlisted", "BENCHMARK")
            excluded.append((company, "BENCHMARK"))
            continue
        check(_ref(instrument) and status in ("active", "halted"), "LISTED_MEMBER")
        key = company, role, category, status
        if instrument in seen:
            check(seen[instrument] == key, "MEMBER_CONFLICT")
            continue
        seen[instrument] = key
        if role == "start":
            excluded.append((instrument, "START"))
            continue
        check(primary.setdefault(company, category) == category, "PRIMARY_CONFLICT")
        if category != category_id:
            excluded.append((instrument, "OTHER_PRIMARY"))
            continue
        groups[company].append(instrument)
    members = []
    for company, ids in groups.items():
        choice = representatives.get(company, ids[0] if len(ids) == 1 else None)
        check(choice in ids, "SHARE_CLASS_REQUIRED")
        members.append((choice, seen[choice][-1]))
        excluded.extend((i, "OTHER_SHARE_CLASS") for i in ids if i != choice)
    return tuple(sorted(members)), tuple(sorted(set(excluded)))


def _window(sessions, exchanges, as_of, window):
    check(type(window) is int and window > 0, "WINDOW")
    calendars = defaultdict(list)
    for s in sessions:
        calendars[s["exchange"]].append(s)
    check(exchanges and exchanges <= calendars.keys(), "MISSING_EXCHANGE")
    cutoff = instant(as_of)
    signature = None
    for exchange in sorted(exchanges):
        calendar = {s["session_date"]: s for s in calendars[exchange]}
        days = trading_days(calendars[exchange], as_of)
        closed = [d for d in days if instant(calendar[d]["close_at"]) <= cutoff]
        check(len(closed) >= window, "INSUFFICIENT_CALENDAR")
        end = closed[-1]
        following = calendar[end]["next_session"]
        check(following > cutoff.astimezone(ET).date().isoformat() or following in days,
              "STALE_CALENDAR")
        dates = tuple(closed[-window:])
        anchor = calendar[dates[0]]["previous_session"]
        span = ((anchor,) if anchor in calendar else ()) + dates
        times = tuple((d, instant(calendar[d]["open_at"]), instant(calendar[d]["close_at"]))
                      for d in span)
        check(signature is None or signature == (anchor, times), "CALENDAR_MISMATCH")
        signature = anchor, times
    return dates, {d: calendar[d] for d in span}


def _check_daily(bar, day, as_of, kind):
    if kind in ("equity", "etf"):
        checked_bar(bar, day, as_of, kind=kind)
        return
    check(bar["halt_status"] in ("trading", "not_applicable"), "INDEX_STATUS")
    check(instant(day["open_at"]) == instant(bar["bar_start"])
          and instant(day["close_at"]) == instant(bar["bar_end"])
          <= instant(bar["received_at"]) <= instant(bar["available_at"]) <= instant(as_of),
          "INDEX_CLOCK")
    check(not set(bar["missing_fields"]) & {"open", "high", "low", "close"}, "INDEX_GAP")
    for k in ("open", "close"):
        range_position(bar[k], bar["low"], bar["high"])


@dataclass(frozen=True)
class Observation:
    trading_date: str
    instrument_id: str
    prices: tuple  # equity adjusted OHLC
    volume: float
    overnight: tuple  # all return vectors are (equity, market, sector), in bps
    intraday: tuple
    full_day: tuple


@dataclass(frozen=True)
class Panel:
    category_id: str
    list_version: str
    as_of: str
    snapshot_ref: str
    dates: tuple
    members: tuple  # (instrument_id, status), including halted names
    exclusions: tuple
    gaps: tuple
    rows: tuple
    # (company, instrument or None, fiscal review digest), local to this panel.
    company_pins: tuple = field(default=(), repr=False)

    def __post_init__(self):
        # One review per issuer and share class. Keep excluded and unlisted
        # identities in the review even when no observation refers to them.
        check(type(self.company_pins) is tuple, "COMPANY_PINS")
        pins = {}
        for row in self.company_pins:
            check(type(row) is tuple and len(row) == 3, "COMPANY_PIN")
            company, instrument, pin = row
            check(_ref(company) and (instrument is None or _ref(instrument))
                  and type(pin) is str and re.fullmatch("[0-9a-f]{64}", pin), "COMPANY_PIN")
            check(pins.setdefault((company, instrument), pin) == pin, "COMPANY_PIN_CONFLICT")
        check(len(set(pins.values())) == len(pins), "COMPANY_PIN_REUSE")
        ordered = sorted(pins, key=lambda k: (k[0], k[1] or ""))
        object.__setattr__(self, "company_pins", tuple((*k, pins[k]) for k in ordered))


def clean_cohort(*, companies, category_id, list_version, as_of, snapshot_ref, sessions,
                 representatives, market, sector, bars, approved_sources, window=21,
                 company_reviews=None):
    """Q19 window plus one optional prior close. A missing day never shifts the window.

    market and sector are explicit (instrument_id, kind) from the approved mapping.
    Supply one point-in-time slice of bars per requested instrument. Indices use
    index points. An ETF is admissible only under an explicit ETF mapping.
    Independent local company proofs use (company_id, instrument_id) keys.
    """
    check(_ref(snapshot_ref) and _ref(list_version), "SNAPSHOT")
    cutoff = instant(as_of)
    check(company_reviews is None or type(company_reviews) is dict, "COMPANY_REVIEWS")
    reviews = {} if company_reviews is None else company_reviews.copy()
    identities, versions, listings, checked = [], {}, {}, []
    for c in companies:
        validate("news.company", c)
        check(c["list_version"] == list_version and c["primary_category_id"] in c["category_ids"],
              "LIST_VERSION_OR_PRIMARY")
        key = c["company_id"], c["instrument_id"]
        # The pin covers the full canonical snapshot as well as its fiscal
        # inputs. Verify even non-members before any share-class selection.
        verified = check_company(c, cutoff, proof=reviews.get(key))
        checked.append(verified)
        check(versions.setdefault(key, verified.pin) == verified.pin, "COMPANY_VERSION_CONFLICT")
        if c["instrument_type"] == "ADR" and c["trading_status"] == "active":
            check(_ref(c["adr_liquidity_ref"]), "ADR_EVIDENCE")
        listings[c["instrument_id"]] = c["exchange"].upper()
        identities.append(tuple(c[k] for k in ("company_id", "instrument_id", "membership",
                                               "primary_category_id", "trading_status")))
    check(reviews.keys() <= versions.keys(), "UNUSED_COMPANY_REVIEW")
    check_batch(checked)
    members, excluded = group_members(identities, category_id=category_id,
                                      representatives=representatives)
    check(members, "NO_REGULAR_MEMBERS")
    dates, calendar = _window(sessions, {listings[i] for i, _ in members}, as_of, window)
    kinds = {i: "equity" for i, _ in members}
    for mapping, expected in ((market, "market_index"), (sector, "sector_index")):
        check(isinstance(mapping, tuple) and len(mapping) == 2 and _ref(mapping[0])
              and mapping[0] not in kinds and mapping[1] in (expected, "etf"), "BENCHMARK_MAPPING")
        kinds[mapping[0]] = mapping[1]
    series, scope, seen, gaps = {}, {}, {}, []
    for bar in bars:
        validate("markets.bar", bar)
        symbol, day = bar["instrument_id"], bar["session_date"]
        key = symbol, day
        check(symbol in kinds and day in calendar, "BAR_OUTSIDE_SLICE")
        check(bar["kind"] == kinds[symbol] and bar["session"] == "regular", "BAR_SCOPE")
        check(_ref(bar["source_ref"]) and bar["source_ref"] in approved_sources, "BAR_SOURCE")
        check(instant(bar["bar_end"]) <= instant(bar["received_at"])
              <= instant(bar["available_at"]) <= cutoff, "FUTURE_BAR")
        check(bar["corporate_action_as_of"] is None or
              instant(bar["corporate_action_as_of"]) <= instant(bar["available_at"]),
              "FUTURE_ADJUSTMENT")
        sha = digest(canonical(bar))
        if key in seen:
            check(seen[key] == sha, "BAR_CONFLICT")
            continue
        seen[key] = sha
        if bar["halt_status"] in ("unknown", "halted", "resumed"):
            gaps.append((symbol, day, bar["halt_status"].upper()))
            continue
        _check_daily(bar, calendar[day], as_of, kinds[symbol])
        basis = tuple(bar[k] for k in ("price_basis", "adjustment_version", "currency", "venue_scope"))
        check(scope.setdefault(symbol, basis) == basis, "MIXED_BAR_BASIS")
        series[key] = bar
    check(len({s[2] for s in scope.values()}) <= 1, "MIXED_CURRENCY")
    rows = []
    for day in dates:
        previous = calendar[day]["previous_session"]
        for symbol, _ in members:
            ids = symbol, market[0], sector[0]
            missing = [(s, d) for s in ids for d in (previous, day) if (s, d) not in series]
            gaps.extend((s, d, "MISSING_BAR") for s, d in missing if (s, d) not in seen)
            if missing:
                continue
            current = [series[s, day] for s in ids]
            close = [series[s, previous]["close"] for s in ids]
            equity = current[0]
            rows.append(Observation(
                day, symbol, tuple(equity[k] for k in ("open", "high", "low", "close")),
                equity["volume"], tuple(log_bps(p, b["open"]) for p, b in zip(close, current)),
                tuple(log_bps(b["open"], b["close"]) for b in current),
                tuple(log_bps(p, b["close"]) for p, b in zip(close, current))))
    return Panel(category_id, list_version, as_of, snapshot_ref, dates, members, excluded,
                 tuple(sorted(set(gaps))), tuple(rows), tuple((*k, v) for k, v in versions.items()))


def _moments(vectors, variance_ddof):
    """Descriptive cross-products only. No denominator choice or fitted betas."""
    check(variance_ddof is None or type(variance_ddof) is int and variance_ddof >= 0,
          "VARIANCE_POLICY")
    n = len(vectors)
    if not n:
        return dict(mean_bps=None, centered_bps2=None, variance_bps2=None, volatility_bps=None)
    check(all(len(v) == 3 and all(type(x) in (float, int) and isfinite(x) for x in v)
              for v in vectors), "NONFINITE_VECTOR")
    means = tuple(fsum(col) / n for col in zip(*vectors))
    cross = tuple(tuple(fsum((v[i] - means[i]) * (v[j] - means[j]) for v in vectors)
                        for j in range(3)) for i in range(3))
    check(all(isfinite(x) for row in cross for x in row), "NONFINITE_MOMENT")
    variance = (cross[0][0] / (n - variance_ddof)
                if variance_ddof is not None and n > variance_ddof else None)
    return dict(mean_bps=means[0], centered_bps2=cross, variance_bps2=variance,
                volatility_bps=None if variance is None else sqrt(variance))


def _combine(dates, members, weights, vectors):
    """One vector per full trading day. Never reweight a partial cross-section."""
    check(members and set(members) == set(weights) and len(members) == len(weights),
          "MISSING_WEIGHT")
    check(all(type(w) in (int, float) and isfinite(w) and w > 0 for w in weights.values())
          and sum(Fraction(str(w)) for w in weights.values()) == 1, "WEIGHT_TOTAL")
    check(len(set(dates)) == len(dates), "SESSION_DUPLICATE")
    grouped = defaultdict(dict)
    for day, member, vector in vectors:
        check(day in dates and member in weights and member not in grouped[day],
              "ROW_OUTSIDE_PANEL")
        check(len(vector) == 3 and all(type(x) in (int, float) and isfinite(x) for x in vector),
              "RETURN_VECTOR")
        grouped[day][member] = vector
    complete, missing = {}, {}
    for day in dates:
        group = grouped[day]
        if len(group) != len(members):
            missing[day] = tuple(s for s in members if s not in group)
            continue
        market, sector = group[members[0]][1:]
        check(all((m, s) == (market, sector) for _, m, s in group.values()), "BENCHMARK_CONFLICT")
        complete[day] = fsum(weights[i] * group[i][0] for i in members), market, sector
    return complete, missing


def sufficient_statistics(panel: Panel, *, segment, weights, variance_ddof=None):
    """Return local moments for one explicitly selected segment, never a signed prior."""
    check(segment in ("overnight", "intraday", "full_day"), "SEGMENT")
    ids = tuple(i for i, _ in panel.members)
    complete, missing = _combine(panel.dates, ids, weights,
                                 ((r.trading_date, r.instrument_id, getattr(r, segment))
                                  for r in panel.rows))
    return dict(segment=segment, snapshot_ref=panel.snapshot_ref, observed_sessions=len(complete),
                included_dates=tuple(complete), incomplete_dates=missing, variance_ddof=variance_ddof,
                **_moments(tuple(complete.values()), variance_ddof))


def review_digest(payload, *, panel, weights, segment, variance_ddof):
    """Internal binding to be verified independently, not a communicate envelope hash."""
    return digest(canonical(dict(prior=payload, panel=asdict(panel), weights=weights,
                                 segment=segment, variance_ddof=variance_ddof)))


def _reviewed_members(panel):
    """Confirm the panel covers its members and every separately excluded input."""
    check(type(panel) is Panel and panel.company_pins, "PRIOR_COMPANY_PINS")
    listed, benchmarks = {}, set()
    for company, instrument, _ in panel.company_pins:
        if instrument is None:
            benchmarks.add(company)
        else:
            check(instrument not in listed, "PRIOR_COMPANY_CONFLICT")
            listed[instrument] = company
    members = {i for i, _ in panel.members}
    excluded = {i for i, reason in panel.exclusions if reason != "BENCHMARK"}
    check(members and members.isdisjoint(excluded) and listed.keys() == members | excluded
          and benchmarks == {c for c, reason in panel.exclusions if reason == "BENCHMARK"}
          and len({listed[i] for i in members}) == len(panel.members), "PRIOR_COMPANY_SCOPE")


def verify_prior(payload, *, panel, weights, segment, variance_ddof, verified_refs,
                 reviewed_digest):
    """Cross-check a separately reviewed snapshot. The caller verifies the fit and approvals."""
    validate("predictions.cohort", payload)
    _reviewed_members(panel)
    stats = sufficient_statistics(panel, segment=segment, weights=weights, variance_ddof=variance_ddof)
    check((payload["category_id"], payload["list_version"], payload["window_start"],
           payload["window_end"]) == (panel.category_id, panel.list_version,
                                      panel.dates[0], panel.dates[-1]), "PRIOR_SCOPE")
    check(set(payload["member_ids"]) == {i for i, _ in panel.members}, "PRIOR_MEMBERS")
    check(all(payload[k] == stats[k] for k in
              ("observed_sessions", "mean_bps", "variance_bps2", "volatility_bps")), "PRIOR_STATS")
    check(all(payload[k] in verified_refs for k in
              ("fit_report_ref", "uncertainty_ref", "exclusions_ref", "review_ref")), "PRIOR_REFS")
    check(reviewed_digest == review_digest(payload, panel=panel, weights=weights,
                                            segment=segment, variance_ddof=variance_ddof),
          "PRIOR_REVIEW_MISMATCH")
