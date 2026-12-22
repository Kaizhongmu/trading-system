"""Synthetic local archives. Never use an external provider or a real research pack."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from trading_system import close_receipts as audit, desk_inputs, desk_refresh
from trading_system import market_feed, refresh_sources
from trading_system.core import canonical, decode, digest
from trading_system.shadow_exchange import private_read, store_new


DAY = "2025-11-28"  # Friday after Thanksgiving, 13:00 ET close.
PREV = "2025-11-26"
CAL = "2025-11-25T20:00:00Z"
START = DAY+"T21:00:00Z"
FINISH = DAY+"T21:01:00Z"
AT = DAY+"T21:02:00Z"
NEXT = "2025-12-01T14:30:00Z"


class Close(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for key in ("prices", "candidates", "directory"):
            (self.root / key).mkdir(mode=0o700)
        self.prices = self.root / "prices"
        self.path = self.root / "base"
        review = dict(batch="batch", topic="t", as_of=CAL, valid_until="2026-01-10T00:00:00Z",
                      companies=[dict(symbol=s, category="test") for s in ("A", "B")])
        index = canonical(dict(batch="batch", topic="t"))
        base = dict(version=desk_inputs.settings()["version"], batch="batch", list_version="v",
                    report_through=CAL, effective_session="2025-11-25", candidates="candidates",
                    output="out", prices="prices", market="C", sector={"test": "D"}, comparators=[])
        for k, raw in dict(index=index, evidence=canonical(dict(index_sha256=digest(index))),
                           review=canonical(review), articles=b"\n", ledger=b"{}").items():
            if k == "articles":
                # The plan supports an empty article stream. store_new rejects empty inputs.
                file = self.root / k
                file.touch(mode=0o600)
                base[k] = [k, digest(b"")]
            else:
                base[k] = [k, store_new(self.root / k, raw)]
        self.pin = store_new(self.path, canonical(base))
        for key in ("_check_candidates", "score_rows"):
            mock = patch.object(desk_inputs, key, return_value=[])
            mock.start()
            self.addCleanup(mock.stop)
        guard = patch.object(market_feed, "_request", side_effect=AssertionError("offline"))
        guard.start()
        self.addCleanup(guard.stop)
        self.errors = {}

    def write(self, symbol, dates, seq=2, *, value="3", identity=1, stamp=None):
        stamp = stamp or {1: DAY+"T20:00:00Z", 2: DAY+"T21:00:10Z", 3: DAY+"T21:10:00Z"}[seq]
        raw = b"\n".join(canonical(dict(symbol=symbol, symbol_id=identity,
                                        timestamp=d+"T05:00:00Z", is_gap=False, gap_fill_method=0,
                                        open=2, high=4, low=1, close=3, volume=100)) for d in dates)
        raw = raw.replace(b'"close":3', b'"close":'+value.encode())
        meta = canonical(dict(source=market_feed.HOST, symbol=symbol, interval="1d",
                              sha256=digest(raw), observed_at=stamp, stored_at=stamp,
                              available_at=stamp, request_seconds=0.2))
        key = f"{symbol}-{seq}"
        store_new(self.prices / (key+".raw"), raw)
        store_new(self.prices / (key+"-"+digest(meta)+".json"), meta)

    def seal(self, start=START, finish=FINISH):
        def fetch(symbol, interval, root):
            if symbol in self.errors:
                return market_feed._error(symbol, interval, self.errors[symbol])
            return market_feed.load_latest(symbol, interval, root, as_of=finish)

        with patch.object(refresh_sources, "_now", return_value=start), \
                patch.object(market_feed, "fetch", side_effect=fetch), \
                patch.object(refresh_sources, "_capture", return_value=dict(status="unknown", issues=["gap"])):
            batch = refresh_sources.refresh_once(self.path, self.pin, directory="directory")
        batch["finished_at"] = finish
        return desk_refresh._record(self.path, self.pin, batch)

    def run_at(self, sealed, stamp=AT):
        path, pin = sealed
        return audit.audit_close(path, pin=pin, calendar_available_at=CAL, observed_at=stamp)

    def test_screen_state_and_findings_are_both_required(self):
        for status, issues, resolved in [("screened", [], True), ("screened", ["halt"], False),
                                         ("unknown", [], False), ("unknown", ["missing"], False)]:
            directory = dict(status=status, issues=issues)
            checked = audit._screen(directory)
            self.assertIs(checked["resolved"], resolved)
            self.assertEqual(checked["sha256"], digest(canonical(directory)))
        with self.assertRaisesRegex(ValueError, "CLOSE_SCREEN"):
            audit._screen(dict(status="screened", issues=None))

    def test_same_latest_date_is_not_a_new_close(self):
        self.write("A", [PREV], 1)
        self.write("A", [PREV], value="3." + "0" * 15 + "1")
        self.write("B", [PREV, DAY])
        self.write("C", [DAY], 1, stamp=START)
        self.write("D", ["2025-11-25"])
        sealed = self.seal()
        before = sorted(self.prices.iterdir())
        report = self.run_at(sealed)
        self.assertEqual(before, sorted(self.prices.iterdir()))
        self.assertEqual(report["target_session"], DAY)
        self.assertEqual(report["close_at"], DAY+"T13:00:00-05:00")
        self.assertEqual(report["earliest_fetch_at"], DAY+"T16:00:00-05:00")
        self.assertEqual(report["directory"]["status"], "unknown")
        self.assertIs(report["directory"]["resolved"], False)
        self.assertEqual(report["counts"], dict(total=4, attempted=3, cached=1, arrived=1,
                         failed=0, invalid=0, suspended=0, not_attempted=0, stale=2, with_revisions=1))
        a, b, c, d = report["rows"].values()
        self.assertEqual(a["status"], "stale")
        self.assertEqual(a["lag_sessions"], 1)
        self.assertEqual(a["differences"], {PREV: ["close"]})
        self.assertEqual(a["overlap"], 1)
        self.assertEqual(b["status"], "arrived")
        self.assertEqual(b["kind"], "equity")
        self.assertEqual(c["kind"], "etf")
        self.assertFalse(c["attempted"])
        self.assertEqual(d["lag_sessions"], 2)
        self.assertIsNone(report["published_at"])
        self.assertFalse(report["eligible"] or report["day_credit"])
        self.write("A", [DAY], seq=3)
        self.assertEqual(report, self.run_at(sealed))
        with patch.object(audit, "timestamp", return_value=AT):
            self.assertEqual(report, self.run_at(sealed, None))

    def test_regular_close_and_bad_cache_never_fetched(self):
        # A failed cache check blocks that symbol. Other symbols can still be checked.
        store_new(self.prices / ("A-1-"+"a"*64+".json"), b"damaged")
        self.write("B", [DAY, "2025-12-01"], stamp="2025-12-01T21:00:05Z")
        self.errors = {"C": "HTTP_404", "D": "INVALID_DATA"}
        sealed = self.seal("2025-12-01T21:00:00Z", "2025-12-01T21:01:00Z")
        report = self.run_at(sealed, "2025-12-01T21:05:00Z")
        self.assertEqual(report["session_type"], "regular")
        self.assertEqual(report["earliest_fetch_at"], report["close_at"])
        a, b, c, d = report["rows"].values()
        self.assertEqual(a["status"], "not_attempted")
        self.assertEqual(a["cache_issue"], "INVALID_ARCHIVE")
        self.assertEqual(b["status"], "arrived")
        self.assertEqual(c["status"], "failed")
        self.assertEqual(d["status"], "failed")
        self.assertEqual(report["counts"]["attempted"], 3)

    def test_network_stop_never_promotes_cached_row(self):
        self.write("A", [PREV], 1)
        self.write("B", [PREV], 1)
        self.write("C", [DAY], 1, stamp=START)
        self.errors = {"A": "NETWORK"}
        result = self.run_at(self.seal())
        self.assertEqual(result["counts"]["attempted"], 1)
        a, b, c, d = result["rows"].values()
        self.assertEqual([a["status"], b["status"], c["status"], d["status"]],
                         ["failed", "suspended", "cached", "suspended"])
        self.assertEqual(b["previous"]["latest_session"], PREV)
        self.assertIsNone(b["receipt"])
        self.assertIsNone(a["latest_session"])

    def test_invalid_sequence_and_changed_identity(self):
        self.write("A", [PREV], 1)
        self.write("A", [PREV, DAY], identity=2)
        self.write("B", ["2025-11-27"])  # Thursday, market holiday.
        self.write("C", ["2025-11-25", DAY])
        self.write("D", [PREV])
        report = self.run_at(self.seal())
        self.assertEqual(report["counts"]["invalid"], 3)
        self.assertEqual(report["rows"]["A"]["issues"], ["INSTRUMENT_CHANGED"])
        self.assertIsNone(report["rows"]["A"]["overlap"])
        self.assertEqual(report["rows"]["B"]["receipt"]["unexpected"], ["2025-11-27"])

    def test_open_clock_and_source_guards(self):
        self.errors = {"A": "HTTP_429"}
        sealed = self.seal()
        self.run_at(sealed, "2025-12-01T14:29:59.999999Z")
        for stamp in (NEXT, "2025-12-01T15:00:00Z", "2099-01-01T00:00:00Z", START):
            with self.subTest(stamp=stamp), self.assertRaises(ValueError):
                self.run_at(sealed, stamp)
        with self.assertRaises(ValueError):
            self.run_at((self.path, self.pin))
        with self.assertRaises(ValueError):
            self.run_at((sealed[0], "0"*64))
        with self.assertRaises(ValueError):
            audit.audit_close(sealed[0], pin=sealed[1], calendar_available_at=FINISH, observed_at=AT)
        with patch.object(audit, "timestamp", side_effect=[AT, NEXT]), self.assertRaises(ValueError):
            self.run_at(sealed, None)
        early = DAY+"T20:59:59Z"
        with self.assertRaises(ValueError):
            self.run_at(self.seal(early, early), early)

    def test_new_pin_cannot_replace_reference_or_mask_change(self):
        self.write("A", [PREV], 1)
        self.write("A", [PREV])
        self.errors = {"B": "HTTP_403"}
        path, pin = self.seal()
        for field, value in (("attempted", False), ("receipt_id", "wrong"),
                             ("cache_issue", None), ("available_at", START), ("request_seconds", 4)):
            plan = decode(private_read(path, pin))
            plan["refresh"]["daily"]["A"][field] = value
            other = self.root / field
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.run_at((other, store_new(other, canonical(plan))))
        (self.prices / "A-2.raw").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.run_at((path, pin))
