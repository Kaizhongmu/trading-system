"""Versioned local input adapters. Never infer availability from candle dates."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from datetime import date, timedelta
from functools import lru_cache
from math import isfinite
from pathlib import Path
import re

from .. import market_feed
from ..core import ET, canonical, check, decode, digest, instant
from ..trading_clock import calendar_rows
from .book import ticker
from .integrity import (
    adjustment_kind,
    missing_adjustment_version,
    price_scope,
    require_environment,
    scope_ok,
)


def utc(at):
    return instant(at).isoformat(timespec="microseconds")


def names(settings):
    return (settings["symbol"], settings["market"], settings["sector"], *settings["peers"])


def _positive(x):
    return type(x) in (int, float) and 0 < x <= 1.7976931348623157e308


def is_index_bar(row):
    return (
        row.get("instrument_kind") in ("market_index", "sector_index")
        and row.get("price_basis") == "index_points"
    )


def absent_index_volume(row):
    fields = row.get("upstream_missing")
    return (
        is_index_bar(row)
        and row.get("volume") is None
        and type(fields) in (list, tuple)
        and "volume" in fields
    )


BOOK_SUPPLEMENTS = ("flow_evidence", "cost_evidence", "proxy_flow_evidence")


def validate_supplement(kind, row, ready):
    """Attach an independently clocked tape or cost receipt to a closed minute."""
    record = row["record"]
    symbol = ticker(record["instrument_id"])
    end, known = instant(record["slot_end"]), instant(record["available_at"])
    check(
        end.second == end.microsecond == 0
        and end <= known <= instant(ready)
        and re.fullmatch("[0-9a-f]{64}", row["minute_ref"])
        and type(record.get("verified_ref")) is str
        and record["verified_ref"].strip(),
        "SUPPLEMENT",
    )
    if kind in ("flow_evidence", "proxy_flow_evidence"):
        if kind == "proxy_flow_evidence":
            check(
                record.get("trades")
                and "quotes" not in record
                and set(record.get("manifests", {})) == {"trade"},
                "R09_PROXY_INPUT",
            )
        check(
            type(record.get("manifests")) is dict
            and any(type(record.get(k)) is list and record[k] for k in ("quotes", "trades")),
            "MISSING_TAPE",
        )
    else:
        check(
            type(record.get("slot")) is int
            and record["slot"] >= 0
            and type(record.get("samples")) in (list, dict)
            and type(record.get("costs")) is list,
            "MISSING_COSTS",
        )
    return symbol, end.astimezone(ET).date().isoformat(), utc(record["slot_end"])


def validate_bar(row):
    check(not {"post_input", "post_gap"}.intersection(row), "POST_FIELDS")
    symbol, source = ticker(row["symbol"]), row["source"]
    check(type(source) is str and source.strip() and len(source) <= 256, "SOURCE")
    day = date.fromisoformat(row["day"])
    check(scope_ok(row, symbol, row["day"]), "PRICE_IDENTITY")
    ready = instant(row["available_at"])
    (s,) = calendar_rows(day, day, available_at=row["available_at"])
    check(row["day"] == s["session_date"] and s["open_at"], "NOT_SESSION")
    opening, closing = instant(s["open_at"]), instant(s["close_at"])
    check(
        not row.get("is_gap")
        and not row.get("missing_fields")
        and type(row.get("halted", False)) is bool,
        "UNTRADABLE",
    )
    status = "halted" if row.get("halted") else row.get("halt_status", "trading")
    check(
        status == "trading"
        or row["kind"] == "minute"
        and (status in ("halted", "resumed") or status == "not_applicable" and is_index_bar(row)),
        "UNTRADABLE",
    )
    if row["kind"] == "pre":
        qty = row.get("pre_volume")
        check(qty is None or (type(qty) in (int, float) and 0 <= qty <= 2**63 - 1), "PRE_VOLUME")
        check(
            opening - timedelta(hours=5, minutes=30) <= instant(row["observed_at"]) <= ready < opening
            and type(row["pre_bps"]) in (int, float)
            and isfinite(row["pre_bps"])
            and all(k not in row for k in ("open", "high", "low", "close", "volume")),
            "PRE_CLOCK",
        )
        return symbol, utc(row["observed_at"]) + "/" + digest(source.encode())
    if row["kind"] == "minute":
        begin, end = instant(row["start"]), instant(row["end"])
        check(
            begin.second == begin.microsecond == 0
            and opening <= begin < end <= closing
            and end - begin == timedelta(minutes=1)
            and end <= ready,
            "MINUTE_CLOCK",
        )
        key = utc(row["end"])
        if status in ("halted", "resumed"):
            # A confirmed interruption is a clocked observation, never a usable price.
            return symbol, key
    else:
        check(row["kind"] == "daily" and closing <= ready, "DAILY_CLOCK")
        key = ""
    check(
        all(_positive(row[k]) for k in ("open", "high", "low", "close"))
        and row["low"] <= min(row["open"], row["close"]) <= max(row["open"], row["close"]) <= row["high"]
        and (
            row["kind"] == "minute"
            and absent_index_volume(row)
            or (
                (
                    (_positive(row["volume"]) and row["volume"] <= 2**63 - 1)
                    or (
                        row["kind"] == "minute"
                        and type(row["volume"]) in (int, float)
                        and row["volume"] == 0
                    )
                )
                and float(row["volume"]).is_integer()
            )
        ),
        "OHLCV",
    )
    for k in ("vwap", "spread_bps", "slippage_bps", "rv_bps2", "iv_bps", "ofi", "post_bps"):
        if row.get(k) is not None:
            v = row[k]
            check(
                type(v) in (int, float)
                and abs(v) <= 1.7976931348623157e308
                and (k in ("ofi", "post_bps") or v >= 0),
                "BAR_FIELD",
            )
    return symbol, key


def _minute_series(by_stop):
    """Project a single trading series without splicing competing feeds or losing a halt."""
    from .restrictions import interrupted

    if all(len(records) == 1 for records in by_stop.values()):
        return [records[0] for records in by_stop.values()]
    common, conflicts, notices, choices = None, set(), {}, {}
    for stop, versions in by_stop.items():
        lanes, seen = {}, set()
        for item in versions:
            if interrupted(item):
                notices[stop] = item
                break
            # Only the identical upstream print, including its source timestamp,
            # can be retransmitted without resetting the clock of a real correction.
            if len(versions) > 1 and item.get("upstream_at"):
                original = canonical({k: v for k, v in item.items() if k != "available_at"})
                if original in seen:
                    continue
                seen.add(original)
            lanes[canonical(price_scope(item))] = item
        if stop not in notices:
            choices[stop] = lanes
            if len(lanes) > 1:
                conflicts.add(stop)
            common = set(lanes) if common is None else common.intersection(lanes)
    # One complete prefix is identifiable only across uninterrupted trading
    # minutes. A second full feed or ambiguous source across a reset must stop.
    series = next(iter(common)) if common and len(common) == 1 and not notices else None
    rows = []
    for stop in by_stop:
        if stop in notices:
            rows.append(notices[stop])
        elif series is not None:
            rows.append(choices[stop][series])
        elif stop in conflicts:
            rows.append(dict(by_stop[stop][-1], series_conflict=True))
        else:
            rows.append(next(iter(choices[stop].values())))
    return rows


def latest_pre(versions):
    """Return only a unique latest observation, independent of vendor hashes and row order."""
    best, selected = None, None
    for item in versions:
        rank = instant(item["pre_at"]), instant(item["pre_observed_at"])
        if best is None or rank > best:
            best, selected = rank, item
        elif rank == best and item != selected:
            selected = None
    return selected


def _pre_join(row, pre):
    """Keep other observation clocks for S12. A correction only supersedes its own series."""
    previous = row.get("pre_versions", [])
    if not previous and row.get("pre_at") and row.get("pre_observed_at"):
        previous = [
            dict(
                pre_at=row["pre_at"],
                pre_observed_at=row["pre_observed_at"],
                pre_source=row.get("pre_source", row["source"]),
                pre_volume=row.get("pre_volume"),
                pre_bps=row.get("pre_bps"),
            )
        ]
    version = dict(
        pre_bps=pre["pre_bps"],
        pre_volume=pre.get("pre_volume"),
        pre_at=pre["available_at"],
        pre_observed_at=pre["observed_at"],
        pre_source=pre["source"],
    )
    if not previous:
        row.update(version)
        return
    row["pre_versions"] = [*previous, version]


@contextmanager
def desk_reads(book):
    """Decode identical input bytes once for the current read-only desk snapshot."""
    check(
        book.conn.in_transaction
        and book.conn.execute("PRAGMA query_only").fetchone()[0]
        and not hasattr(book, "_desk_read"),
        "DESK_READ",
    )
    remaining = 4 * 1024 * 1024
    saved = {}

    def read(raw, *, record=False):
        nonlocal remaining
        key = raw, record
        if key not in saved:
            item = decode(raw)
            if record:
                item = item["record"]
            if len(saved) >= 8192 or len(raw) > remaining or type(item) is not dict:
                return item
            # News leads often carry short lists of domains and tickers. Keep
            # only scalar values or lists of scalars, copying each list on read.
            lists = []
            for name, v in item.items():
                if type(v) is dict:
                    return item
                if type(v) is list:
                    if any(type(x) in (dict, list) for x in v):
                        return item
                    lists.append(name)
            saved[key] = item, lists
            remaining -= len(raw)
        value, lists = saved[key]
        clone = value.copy()
        for name in lists:
            clone[name] = value[name].copy()
        return clone

    book._desk_read = read
    book._desk_intervals = {}
    try:
        yield
    finally:
        del book._desk_read, book._desk_intervals
        saved.clear()


def market_observation_ref(settings, row):
    """Scope an observed import to the original trio and the exact market print."""
    return digest(canonical(["observed-market/1", names(settings)[:3], row]))


class Feed:
    """Only this adapter can see the archive. Jobs query a time-bounded projection."""

    def __init__(self, book):
        self.book = book
        self.db = book.conn
        self.restrictions = {}
        self._slot_decoder = None

    def put(self, row, *, received=None):
        return self._store(row, received=received, bar_ref=None)

    def _store(self, row, *, received, bar_ref):
        if not self.db.in_transaction:
            with self.book.transaction():
                return self._store(row, received=received, bar_ref=bar_ref)
        require_environment(row, self.book.mode, bar_ref=bar_ref)
        ready = utc(row["available_at"])
        if received:
            check(ready <= utc(received), "FUTURE_INPUT")
        raw = canonical(row)
        sha = digest(raw)
        kind = row.get("kind")
        diagnostic = ("coefficient_prior", "diagnostic_review", "diagnostic_forecast")
        if kind == "post":
            from .after_hours import validate_post

            symbol, day, stop = validate_post(row)
        elif kind in BOOK_SUPPLEMENTS:
            symbol, day, stop = validate_supplement(kind, row, ready)
        elif kind == "interruption":
            check(
                self.book.mode == "replay"
                and set(row)
                == {
                    "kind",
                    "symbol",
                    "source",
                    "day",
                    "start",
                    "end",
                    "available_at",
                    "halt_status",
                    "original",
                }
                and row["halt_status"] in ("halted", "resumed")
                and re.fullmatch(r"[a-f0-9]{64}", row["original"]),
                "INTERRUPTION_ONLY",
            )
            symbol, stop = validate_bar(dict(row, kind="minute"))
            day = row["day"]
        elif kind in (
            "news",
            "learning",
            "source_gap",
            "execution",
            "review_receipt",
            "event_trade",
            "daily_cost",
            "daily_execution",
            "revenue_guidance",
            *diagnostic,
        ):
            record = row.get("record")
            check(type(record) is dict and bool(record), "MISSING_RECORD")
            if kind == "revenue_guidance":
                check(self.book.mode in ("fixture", "replay"), "ISOLATED_DAILY_ONLY")
            if kind in ("news", "source_gap", *diagnostic):
                check(instant(record.get("available_at")) <= instant(ready), "TRANSPORT_CLOCK")
                if kind == "source_gap":
                    check(record.get("kind") == "gap", "GAP_FORMAT")
            if kind == "learning":
                check(instant(record.get("verified_at")) <= instant(ready), "LEARNING_CLOCK")
            if kind == "event_trade":
                check(
                    instant(record.get("at")) <= instant(record.get("available_at")) <= instant(ready),
                    "EVENT_TRADE_CLOCK",
                )
                check(
                    type(record.get("event_id")) is str
                    and record["event_id"]
                    and type(record.get("verified_ref")) is str
                    and record["verified_ref"].strip()
                    and record.get("adjustment") == "adjusted"
                    and record.get("first_executable") is True
                    and record.get("interruptions") == []
                    and record.get("adjustment_version")
                    and len(record["symbols"]) == len(record["adjusted"]) == 3
                    and len({ticker(s) for s in record["symbols"]}) == 3
                    and all(_positive(p) for p in record["adjusted"]),
                    "EVENT_TRADE",
                )
            if kind in ("execution", "review_receipt", "daily_cost", "daily_execution"):
                check(instant(record.get("available_at")) <= instant(ready), "REVIEW_CLOCK")
                ticker(record.get("symbol"))
                date.fromisoformat(record["day"])
                ref = record.get("review_ref" if kind == "review_receipt" else "verified_ref")
                check(type(ref) is str and ref.strip(), "REVIEW_REF")
                if kind == "execution":
                    check(type(record.get("slot")) is int and record["slot"] >= 0, "EXECUTION_SLOT")
            symbol, stop = "", sha
            day = instant(ready).astimezone(ET).date().isoformat()
        else:
            symbol, stop = validate_bar(row)
            day = row["day"]
            if kind == "pre":
                # Older journals used an empty stop. Never admit a second
                # value for the same original clock by changing its key.
                old = self.db.execute(
                    "SELECT sha, data FROM inputs WHERE kind='pre' AND symbol=? AND day=? AND stop='' AND ready=?",
                    (symbol, day, ready),
                ).fetchone()
                if old is not None and old[0] != sha:
                    prior = decode(old[1])
                    check(
                        (prior["source"], utc(prior["observed_at"]))
                        != (row["source"], utc(row["observed_at"])),
                        "PRE_CONFLICT",
                    )
        # An identical retransmission is harmless. Conflicting simultaneous values are not.
        self.db.execute(
            """INSERT INTO inputs VALUES (?,?,?,?,?,?,?)
                           ON CONFLICT(sha) DO NOTHING""",
            (sha, kind, symbol, day, stop, ready, raw),
        )

    def load(self, path, *, received=None):
        path = Path(path)
        check(
            path.is_file() and not path.is_symlink() and path.stat().st_size <= 256 * 1024 * 1024,
            "INPUT_FILE",
        )
        raw = path.read_bytes()
        ref = digest(raw)
        with self.book.transaction():
            if self.db.execute("SELECT 1 FROM imports WHERE ref=?", (ref,)).fetchone():
                return 0
            n = 0
            for line in raw.splitlines():
                if not line.strip():
                    continue
                row = decode(line)
                if self.book.mode == "local":
                    check(received and instant(row["available_at"]) <= instant(received), "LOCAL_CLOCK")
                    row.update(upstream_at=row["available_at"], available_at=received)
                self.put(row, received=received)
                n += 1
            self.db.execute("INSERT INTO imports VALUES (?,?,?,?)", (ref, "jsonl", n, None))
        return n

    def archive(self, root, settings, *, as_of):
        """Re-open each verified 100-day receipt at its own timestamp, including revisions."""
        root = Path(root).resolve(strict=True)
        check(self.book.mode != "fixture", "FIXTURE_IMPORT")
        reports = []
        for symbol in names(settings):
            pattern = re.compile(re.escape(symbol) + r"-[0-9]+-([a-f0-9]{64})")
            for path in sorted(root.glob(symbol + "-*.json")):
                match = pattern.fullmatch(path.stem)
                if (
                    not match
                    or self.db.execute("SELECT 1 FROM imports WHERE ref=?", (path.stem,)).fetchone()
                ):
                    continue
                try:
                    check(not path.is_symlink() and path.stat().st_size < 8192, "RECEIPT")
                    meta = path.read_bytes()
                    check(digest(meta) == match[1], "RECEIPT_PIN")
                    ready = decode(meta)["available_at"]
                    if instant(ready) > instant(as_of):
                        continue
                    record = market_feed.load_latest(symbol, "1d", root, as_of=ready)
                    check(record.get("receipt_id") == path.stem, "ARCHIVE_CONFLICT")
                    with self.book.transaction():
                        for bar in record["bars"]:
                            self.put(
                                dict(
                                    bar,
                                    kind="daily",
                                    symbol=symbol,
                                    day=bar["date"],
                                    available_at=ready,
                                    source=record["source"],
                                    receipt=path.stem,
                                    adjustment="raw",
                                ),
                                received=as_of,
                            )
                        self.db.execute(
                            "INSERT INTO imports VALUES (?,?,?,?)",
                            (path.stem, "market_feed", len(record["bars"]), None),
                        )
                    reports.append(
                        dict(symbol=symbol, ready=ready, ref=path.stem, rows=len(record["bars"]))
                    )
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    reports.append(dict(symbol=symbol, ref=path.stem, error=type(exc).__name__, rows=0))
        return reports

    def news(self, records, *, ref, received):
        check(self.book.mode != "fixture", "FIXTURE_IMPORT")
        with self.book.transaction():
            if self.db.execute("SELECT 1 FROM imports WHERE ref=?", (ref,)).fetchone():
                return 0
            start = self.db.total_changes
            for rec in records:
                # The SEC adapter timestamps a response before the rest of the
                # public batch finishes. Its index is visible only on delivery.
                delivered = received if rec.get("method") == "sec_submissions" else rec["available_at"]
                self.put(dict(available_at=delivered, kind="news", record=rec), received=received)
            inserted = self.db.total_changes - start
            self.db.execute("INSERT INTO imports VALUES (?,?,?,?)", (ref, "research", inserted, None))
        return inserted

    def marker(self, at):
        return list(
            self.db.execute(
                "SELECT count(*),max(ready) FROM inputs WHERE kind IN "
                "('news','source_gap') AND ready<=?",
                (utc(at),),
            ).fetchone()
        )

    def _envelopes(self, kind, at):
        rows = self.db.execute(
            "SELECT ready,data FROM inputs WHERE kind IN (?,?) AND ready<=? ORDER BY ready,sha",
            (kind, "source_gap" if kind == "news" else kind, utc(at)),
        )
        read = getattr(self.book, "_desk_read", None)
        if read:
            return [(ready, read(data, record=True)) for ready, data in rows]
        return [(ready, decode(data)["record"]) for ready, data in rows]

    def envelopes(self, kind, at):
        rows = self._envelopes(kind, at)
        if kind == "news" and self.book.mode in ("local", "fixture"):
            from .briefs import legacy_statement_receipts

            clocks = legacy_statement_receipts(self.book, [r for _, r in rows], at)
            if clocks:
                return [(ready, clocks.get(digest(canonical(row)), row)) for ready, row in rows]
        return rows

    def records(self, kind, at):
        rows = []
        retired = set()
        if kind == "learning":
            for _, notice in self.envelopes("news", at):
                if notice.get("kind") == "edition_notice" and type(notice.get("retired_papers")) is list:
                    retired.update(k for k in notice["retired_papers"] if type(k) is str)
        for ready, record in self.envelopes(kind, at):
            if retired and digest(canonical(record)) in retired:
                continue
            if kind == "news" and instant(ready) > instant(record["available_at"]):
                # The envelope is a distinct clock. Never edit the reviewed inner object.
                record = dict(kind="news", record=record, available_at=ready)
            elif kind == "learning" and instant(ready) > instant(record["verified_at"]):
                record = dict(record, original_verified_at=record["verified_at"], verified_at=ready)
            rows.append(record)
        return rows

    def panel(self, settings, at, target, *, only=None, since=""):
        ids = names(settings) if only is None else frozenset(only)
        read = getattr(self.book, "_desk_read", decode)
        result = {}
        ambiguous = set()
        for day, symbol, data in self.db.execute(
            """
            SELECT day,symbol,data FROM inputs WHERE
            ((kind='daily' AND day<?) OR (kind='pre' AND day=?)) AND ready<=? AND day>=?
            ORDER BY day,symbol,ready""",
            (target, target, utc(at), since),
        ):
            if symbol in ids:
                # An automatic raw-price refresh is a separate diagnostic series.
                # It must not evict an already available adjusted research bar.
                group = result.setdefault(day, {})
                older = group.get(symbol, {})
                current = read(data)
                current.pop("pre_versions", None)
                if day == target and older:
                    a, b = (
                        tuple(instant(v[k]) for k in ("available_at", "observed_at"))
                        for v in (older, current)
                    )
                    if a == b:
                        ambiguous.add(symbol)
                        continue
                    if a > b:
                        continue
                    ambiguous.discard(symbol)
                if (
                    adjustment_kind(current) == "raw"
                    and adjustment_kind(older) == "adjusted"
                    and not missing_adjustment_version(older)
                ):
                    continue
                group[symbol] = current
        for name in ambiguous:
            result[target].pop(name, None)
        for day, symbol, data in self.db.execute(
            """
            SELECT day,symbol,data FROM inputs WHERE kind='pre' AND day<? AND ready<=? AND day>=?
            ORDER BY day,symbol,ready,stop""",
            (target, utc(at), since),
        ):
            if symbol in result.get(day, {}):
                _pre_join(result[day][symbol], decode(data))
        for group in result.values():
            for row in group.values():
                if "pre_versions" in row:
                    versions = row["pre_versions"]
                    for key in versions[0]:
                        row.pop(key, None)
                    row.update(
                        latest_pre(v for v in versions if instant(v["pre_at"]) <= instant(at)) or {}
                    )
        return result

    @contextmanager
    def slot_reads(self):
        """Only reuse decoding of identical raw rows inside one issue transaction."""
        check(self._slot_decoder is None, "SLOT_READ_NESTED")

        @lru_cache(maxsize=1200)
        def read(raw):
            data = decode(raw)
            nested = tuple(k for k, v in data.items() if isinstance(v, (list, dict)))
            return data, nested

        self._slot_decoder = read
        try:
            yield
        finally:
            self._slot_decoder = None
            read.cache_clear()

    def _minute(self, raw):
        if self._slot_decoder is None or not self.db.in_transaction or not self.book.job:
            return decode(raw)
        item, nested = self._slot_decoder(raw)
        # Supplements and interruptions mutate the projection. Never share
        # a caller's modified row, or reuse eligibility, price or review decisions.
        row = item.copy()
        for k in nested:
            row[k] = deepcopy(item[k]) if item[k] else item[k].copy()
        return row

    def minutes(self, settings, at, day, end, *, checked=False):
        from .restrictions import apply_to_minutes, interrupted

        check(instant(end) <= instant(at), "UNCLOSED")
        result = {k: {} for k in names(settings)[:3]}
        for symbol, stop, data, sha in self.db.execute(
            """
            SELECT symbol,stop,data,sha FROM inputs WHERE kind='minute' AND day=? AND ready<=?
            AND stop<=? ORDER BY stop,ready""",
            (day, utc(at), utc(end)),
        ):
            if symbol in result:
                if checked:
                    check(stop not in result[symbol] and digest(data) == sha, "SHADOW_MINUTE_CONFLICT")
                bar = self._minute(data)
                if checked:
                    check(
                        bar["symbol"] == symbol and bar["day"] == day and utc(bar["end"]) == stop,
                        "SHADOW_MINUTE_CONFLICT",
                    )
                result[symbol].setdefault(stop, []).append(bar)
        minutes = {k: _minute_series(v) for k, v in result.items()}
        apply_to_minutes(self, settings, at, minutes)
        # Only supplement the actual final minute used in this decision.
        # Never rewrite the base candle, even if a later receipt conflicts.
        stock = settings["symbol"]
        latest = minutes[stock][-1] if minutes[stock] else None
        if (
            latest is not None
            and instant(latest["end"]) == instant(end)
            and not interrupted(latest)
            and not latest.get("series_conflict")
        ):
            self._supplement(latest, at)
        return minutes

    def changed_supplement(self, kind, symbol, day, end, first_seen, at, *, minute=None):
        """Revisit later packets only, using the original matching-minute deduplication."""
        check(kind in BOOK_SUPPLEMENTS, "SUPPLEMENT")
        if not self.db.execute(
            "SELECT 1 FROM inputs WHERE kind=? AND day=? AND symbol=? AND stop=? "
            "AND ready>? AND ready<=? LIMIT 1",
            (kind, day, symbol, utc(end), utc(first_seen), utc(at)),
        ).fetchone():
            return False
        bar = self.price(
            symbol,
            day,
            at,
            end=end,
            match=(lambda b: b.get("bar_hash") == minute) if minute is not None else None,
        )
        if not bar:
            return True
        self._supplement(bar, at)
        return kind in bar.get("supplement_conflicts", ())

    def _supplement(self, bar, at):
        anchor = bar.get("bar_hash") or digest(canonical(bar))
        for kind in BOOK_SUPPLEMENTS:
            existing = bar.get(kind)
            found = {}
            if existing is not None:
                found[digest(canonical(existing))] = (existing, bar["available_at"])
            for ready, raw in self.db.execute(
                "SELECT ready,data FROM inputs WHERE kind=? AND symbol=? AND day=? "
                "AND stop=? AND ready<=? ORDER BY ready",
                (kind, bar["symbol"], bar["day"], utc(bar["end"]), utc(at)),
            ):
                extra = decode(raw)
                if extra["minute_ref"] != anchor:
                    continue
                rec = extra["record"]
                found.setdefault(digest(canonical(rec)), (rec, ready))
            if len(found) > 1:
                bar.pop(kind, None)
                bar.setdefault("supplement_conflicts", []).append(kind)
            elif found:
                item, seen = next(iter(found.values()))
                if type(item) is dict:
                    bar[kind] = dict(item, transport_at=seen, minute_ref=anchor)

    def _copy_market_receipt(self, origin, settings, bar):
        # A replay may mix copied observations and JSONL. Only the receiver's own
        # three-way import can identify a market print as observed. Copy no grant.
        from . import minute_bridge

        check(
            (origin.book.mode, self.book.mode) in (("local", "replay"), ("fixture", "fixture")),
            "IMPORT_MODE",
        )
        ids = names(settings)[:3]
        try:
            end = instant(bar["end"])
            when = date.fromisoformat(bar["day"])
            (session,) = calendar_rows(when, when, available_at=bar["available_at"])
            if (
                end > instant(session["open_at"]) + timedelta(minutes=30)
                and end != instant(session["close_at"])
            ):
                return
            rows = minute_bridge._existing(
                origin, ids, bar["approval"], bar["day"], end, as_of=bar["available_at"]
            )
            if rows.get(ids[1]) != bar or any(
                row[k] != bar[k]
                for row in rows.values()
                for k in ("receipt", "decision", "available_at", "fixture")
            ):
                return
        except (KeyError, ValueError, TypeError):
            # Missing or conflicting evidence affects only this optional research input.
            return
        self.db.execute(
            "INSERT INTO imports VALUES (?,?,?,?)",
            (market_observation_ref(settings, bar), "observed_market", 1, None),
        )

    def copy_observed(self, local, settings, at, *, daily_only=False):
        """Copy verified observations only. No model, permissions or picks."""
        check(self.book.mode == "replay" and local.mode == "local", "IMPORT_MODE")
        if not local.conn.in_transaction:
            local.conn.execute("BEGIN")
        local.verify()
        from .briefs import legacy_statement_receipts

        origin = Feed(local)
        old = origin._envelopes("news", at)
        clocks = legacy_statement_receipts(local, [r for _, r in old], at)
        count = {}
        with self.book.transaction():
            for kind, symbol, data in local.conn.execute(
                "SELECT kind,symbol,data FROM inputs WHERE ready<=? ORDER BY rowid", (utc(at),)
            ):
                # Keep the primary news records for halt / eligibility vetoes, even
                # when the research list grants only a price study.
                if daily_only and kind not in ("daily", "news", "source_gap", "minute"):
                    continue
                if symbol and symbol not in names(settings) or kind == "review_receipt":
                    continue
                item = decode(data)
                sha = digest(data)
                if kind == "news" and clocks:
                    recovered = clocks.get(digest(canonical(item["record"])))
                    if recovered:
                        item = dict(item, record=recovered)
                        sha = digest(canonical(item))
                if daily_only and kind == "minute":
                    from .restrictions import interrupted

                    if not interrupted(item):
                        continue
                    kind = "interruption"
                    item = dict(
                        {k: item[k] for k in ("symbol", "source", "day", "start", "end", "available_at")},
                        kind=kind,
                        original=sha,
                        halt_status="halted" if item.get("halted") else item["halt_status"],
                    )
                    sha = digest(canonical(item))
                if self.db.execute("SELECT 1 FROM inputs WHERE sha=?", (sha,)).fetchone():
                    continue
                self.put(item, received=at)
                if kind == "minute" and symbol == settings["market"] and is_index_bar(item):
                    self._copy_market_receipt(origin, settings, item)
                count[kind] = count.get(kind, 0) + 1
        return count

    def prices(self, symbol, day, at, *, end=None):
        """All series at this cutoff. Invalid identity or a halt vetoes the entire observation."""
        rows = self.db.execute(
            """
            SELECT data FROM inputs WHERE kind=? AND symbol=? AND day=? AND ready<=?
            AND stop=? ORDER BY ready""",
            ("minute" if end else "daily", symbol, day, utc(at), utc(end) if end else ""),
        )
        seen = []
        for (data,) in rows:
            row = decode(data)
            if (
                not scope_ok(row, symbol, day)
                or row.get("halted")
                or (
                    row.get("halt_status", "trading") != "trading"
                    and not (end and is_index_bar(row) and row.get("halt_status") == "not_applicable")
                )
            ):
                return []
            seen.append(row)
        return seen

    def price(self, symbol, day, at, *, end=None, scope=None, match=None):
        """First print in the requested series. Later revisions cannot replace a label."""
        for row in self.prices(symbol, day, at, end=end):
            if (scope is None or price_scope(row) == scope) and (match is None or match(row)):
                return row
        return None

    def daily_pair(self, row, previous_day, at, *, label=None):
        """Use the source and adjustment frozen at activation for both legs."""
        symbol = row["symbol"]
        scope = row.get("price_scope")
        price = self.price(symbol, row["day"], at, scope=scope)
        previous = self.price(symbol, previous_day, at, scope=scope)
        if (
            label
            and scope
            and price
            and label.get("on") is None
            and label.get("close") is None
            and digest(canonical([previous, price])) != label["source"]
        ):
            # Older intraday-only receipts included the mismatched previous print
            # in their digest. It cannot supply either overnight or close return.
            old = self.price(symbol, previous_day, at)
            if old and price_scope(old) != scope and digest(canonical([old, price])) == label["source"]:
                previous = old
        return previous, price

    def fingerprint(self):
        return digest(canonical([x[0] for x in self.db.execute("SELECT sha FROM inputs ORDER BY sha")]))
