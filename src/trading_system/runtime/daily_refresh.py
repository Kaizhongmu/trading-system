"""Background public daily requests. The service thread alone writes its journal."""
from __future__ import annotations

from queue import Empty, SimpleQueue
import re
from threading import Event, Thread

from .. import market_feed
from ..core import digest, canonical
from .inputs import names
from .workspace import configure_ca, private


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
                        successes.append(result["receipt_id"])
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
            # A scheduled intake can have independently ingested the same file.
            missing = [
                key
                for key in successes
                if key not in received
                and not feed.db.execute("SELECT 1 FROM imports WHERE ref=?", (key,)).fetchone()
            ]
            if missing:
                gaps.append("DAILY_RECEIPT_REJECTED")
            for report in reports:
                if report.get("error"):
                    gaps.append(report["symbol"] + "/DAILY_RECEIPT_REJECTED")
            row = dict(
                started=requested,
                finished=finished,
                symbols=list(names(settings)),
                successful=len(successes) - len(missing),
                received=len(received),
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
