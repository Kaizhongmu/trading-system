"""Background public daily requests. The service thread alone writes its journal."""
from __future__ import annotations

from queue import Empty, SimpleQueue
import re
from threading import Event, Thread

from .. import market_feed
from ..core import digest, canonical, instant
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
        queued = self.pending
        self.active = self.pending = None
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
