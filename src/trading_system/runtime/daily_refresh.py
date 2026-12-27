"""Background public daily requests. The service thread alone writes its journal."""
from __future__ import annotations

from datetime import timedelta
from queue import Empty, SimpleQueue
import re
from threading import Event, Thread

from .. import market_feed
from ..core import decode, digest, canonical, instant
from .clock import et
from .inputs import names, utc
from .workspace import configure_ca, private


def _receipt(feed, where, symbol, ref, acquired, requested, finished):
    """Prove one observation from this batch, even if intake won the import race."""
    if not isinstance(ref, str) or not re.fullmatch(re.escape(symbol) + r"-[0-9]+-[a-f0-9]{64}", ref):
        return None
    try:
        begin, end = instant(requested), instant(finished)
        if not begin <= instant(acquired) <= end:
            return None
        record = market_feed.load_latest(symbol, "1d", where, as_of=acquired)
        if not (
            record["status"] == "ok"
            and record["receipt_id"] == ref
            and record["symbol"] == symbol
            and record["interval"] == "1d"
            and record["source"] == market_feed.HOST
            and begin
            <= instant(record["observed_at"])
            <= instant(record["stored_at"])
            <= instant(record["available_at"])
            == instant(acquired)
        ):
            return None
        size = len(record["bars"])
        entry = feed.db.execute("SELECT kind,count,errors FROM imports WHERE ref=?", (ref,)).fetchone()
        if size < 1 or not entry or tuple(entry) != ("market_feed", size, None):
            return None
        rows = {
            day: sha
            for day, sha in feed.db.execute(
                "SELECT day,sha FROM inputs WHERE kind='daily' AND symbol=? AND ready=?",
                (symbol, utc(acquired)),
            )
        }
        for bar in record["bars"]:
            expected = dict(
                bar,
                kind="daily",
                symbol=symbol,
                day=bar["date"],
                available_at=record["available_at"],
                source=record["source"],
                receipt=ref,
                adjustment="raw",
            )
            if rows.get(bar["date"]) != digest(canonical(expected)):
                return None
        return dict(
            symbol=symbol,
            ref=ref,
            rows=size,
            through=record["bars"][-1]["date"],
            available_at=record["available_at"],
        )
    except (ValueError, OSError, TypeError, KeyError, OverflowError, IndexError):
        return None


def complete_refresh(book, settings, at):
    """A restart may reuse only a successful batch covering the last closed session."""
    from .market_view import snapshot

    last = book.latest("daily_refresh", at)
    symbols = list(names(settings))
    if (
        not last
        or last.get("interrupted") is not False
        or last.get("symbols") != symbols
        or last.get("received") != len(symbols)
        or last.get("gaps")
    ):
        return False
    market = snapshot(book, settings, at)
    if not market or market["complete"] != len(symbols):
        return False
    received = {a["symbol"]: a for a in last.get("receipts", [])}
    return all(
        s in received
        and received[s].get("through") == market["last_close"]
        and _receipt_in_book(book, s, market["last_close"], received[s])
        for s in symbols
    )


def _receipt_in_book(book, symbol, day, receipt):
    raw = book.conn.execute(
        "SELECT data FROM inputs WHERE kind='daily' AND day=? AND symbol=? AND ready=?",
        (day, symbol, utc(receipt["available_at"])),
    ).fetchone()
    return bool(raw and decode(raw[0]).get("receipt") == receipt["ref"])


def close_checks(session):
    """Exchange close and the raw feed's valid-from time are separate boundaries."""
    if not session["close_at"]:
        return ()
    day = session["session_date"]
    gate = max(instant(session["close_at"]), market_feed.daily_gate(day))
    return (gate + timedelta(seconds=15), gate + timedelta(minutes=15))


def close_window(session, at):
    now = instant(at)
    if now >= et(session["session_date"], "23:50"):
        return None
    return max((t for t in close_checks(session) if t <= now), default=None)


def request_close(prices, book, settings, session, at, previous):
    # Call after draining any user-selected batch. It always takes priority.
    window = close_window(session, at)
    if window is None or prices.active is not None:
        return previous
    token = (window, tuple(names(settings)))
    if previous == token:
        return previous
    latest = book.latest("daily_refresh", at)
    attempted = (
        latest
        and latest.get("symbols") == list(token[1])
        and not latest.get("interrupted")
        and instant(latest["started"]) >= window
    )
    if not attempted and not complete_refresh(book, settings, at):
        prices.request(settings, at)
    return token


class DailyRefresh:
    """Keep one in-flight batch and only the latest selection waiting.

    No database handles or user material pass to the downloader. Only market
    symbols go to the existing free source. A new request supersedes the rest
    of an old list, not the immutable receipts already acquired.
    """

    def __init__(self, home, *, clock, stop):
        self.where = private(home / "received")
        self.clock = clock
        self.stop = stop
        self.results = SimpleQueue()
        self.pending = None
        self.active = None
        self.cancel = None
        self.recheck = None

    def scheduled(self, book, settings, requested, due):
        """A check begun before this deadline may still leave an uncovered close."""
        if self.active:
            running, started = self.active
            if self.pending is not None or self.cancel.is_set():
                return  # The new user selection is already next.
            if names(settings) == names(running):
                if instant(started) < due:
                    # Do not discard the three good responses of a partial batch.
                    self.recheck = due
                return
        else:
            last = book.latest("daily_refresh", requested)
            if (
                last
                and not last.get("interrupted")
                and last["symbols"] == list(names(settings))
                and instant(last["started"]) >= due
            ):
                return
        self.request(settings, requested)

    def request(self, settings, requested):
        if self.active:
            if (
                self.pending is None
                and names(settings) == names(self.active[0])
                and not self.cancel.is_set()
            ):
                return
            self.pending = settings, requested
            self.cancel.set()
            return
        if self.stop.is_set():
            return
        self.active = settings, requested
        self.cancel = Event()
        Thread(
            target=self._fetch, args=(names(settings), self.cancel), daemon=True, name="daily-input"
        ).start()

    def _fetch(self, symbols, cancel):
        successes = []
        gaps = []
        try:
            configure_ca()
            for symbol in symbols:
                if cancel.is_set() or self.stop.is_set():
                    break
                try:
                    result = market_feed.fetch(symbol, "1d", self.where)
                    if result["status"] == "ok" and type(result.get("receipt_id")) is str:
                        successes.append((symbol, result["receipt_id"], result.get("available_at")))
                    else:
                        code = result.get("error")
                        gaps.append(
                            symbol
                            + "/"
                            + (
                                code
                                if type(code) is str and re.fullmatch("[A-Z0-9_]{1,64}", code)
                                else "DAILY_SOURCE_ERROR"
                            )
                        )
                except Exception:
                    # Do not leak a provider response or exception into the journal.
                    gaps.append(symbol + "/DAILY_SOURCE_ERROR")
        except Exception:
            gaps.append("DAILY_SOURCE_CONFIG")
        finally:
            self.results.put((successes, gaps))

    def drain(self, feed):
        if self.active is None:
            return None
        try:
            successes, gaps = self.results.get_nowait()
        except Empty:
            return None
        settings, requested = self.active
        queued, recheck = self.pending, self.recheck
        self.active = self.pending = self.recheck = None
        try:
            finished = self.clock()
            reports = feed.archive(self.where, settings, as_of=finished)
            received = {row["ref"] for row in reports if row["rows"] > 0}
            attempts = {key for _, key, _ in successes}
            # A different, damaged old receipt does not describe the new request.
            archive_gaps = sorted(
                {
                    r["symbol"] + "/DAILY_RECEIPT_REJECTED"
                    for r in reports
                    if r.get("error") and r["ref"] not in attempts
                }
            )
            checked = []
            seen = set()
            for symbol, ref, ready in successes:
                receipt = _receipt(feed, self.where, symbol, ref, ready, requested, finished)
                if receipt is None or ref in seen:
                    gaps.extend(["DAILY_RECEIPT_REJECTED", symbol + "/DAILY_RECEIPT_REJECTED"])
                    continue
                seen.add(ref)
                checked.append(receipt)
            row = dict(
                started=requested,
                finished=finished,
                symbols=list(names(settings)),
                successful=len(checked),
                received=len(checked),
                newly_imported=len(received & seen),
                receipts=checked,
                archive_gaps=archive_gaps,
                gaps=sorted(set(gaps)),
                interrupted=self.cancel.is_set(),
                production=False,
            )
            key = digest(canonical([requested, row["symbols"]]))
            feed.book.once(
                "daily_refresh/" + key, finished, lambda: feed.book.send("daily_refresh", key, row)
            )
            return row
        finally:
            if queued:
                self.request(*queued)
            elif recheck is not None and not self.stop.is_set():
                # Sample the clock after the first batch, never backdate a fetch.
                at = self.clock()
                chosen = feed.book.latest("selection", at)
                if (
                    chosen
                    and names(chosen) == names(settings)
                    and not complete_refresh(feed.book, settings, at)
                ):
                    self.request(chosen, at)
