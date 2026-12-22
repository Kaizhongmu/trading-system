"""Offline raw archive boundary tests, using the history-panel fixture format."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from trading_system import daily_history, market_feed
from trading_system.core import canonical, digest
from trading_system.history_panel import audit_history_panel
from trading_system.holdout_prices import audit_pair
from trading_system.shadow_exchange import store_new


END, BOUNDARY, TARGET = "2026-02-13", "2026-02-17", "2026-02-18"
PAST = END + "T22:00:00Z"
EARLY = BOUNDARY + "T21:01:00Z"
NOW = TARGET + "T22:00:00Z"
LATER = TARGET + "T22:01:00Z"
IDS = {"A": 1, "SPY": 2, "B": 3, "C": 4}


def raw(s, days, identity=None, price="3"):
    return b"\n".join(canonical(dict(timestamp=d+"T05:00:00Z", symbol=s,
                                      symbol_id=IDS[s] if identity is None else identity,
                                      is_gap=False, gap_fill_method=0, open=2, high=4,
                                      low=1, close=3, volume=100))
                       for d in days).replace(b'"close":3', b'"close":'+price.encode())


class Holdout(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.short = self.root / "short"
        long = self.root / "long"
        for p in (long, self.short):
            p.mkdir(mode=0o700)
        hids, dids = {}, {}
        days = ["2026-02-12", END]
        for i, s in enumerate(IDS):
            stamp = END+f"T21:0{i}:00Z"
            with patch.object(daily_history, "timestamp", return_value=stamp), \
                    patch.object(daily_history, "monotonic_ns", return_value=i*60_000_000_000), \
                    patch.object(daily_history, "_request", return_value=(None, raw(s, days))):
                hids[s] = daily_history.fetch_history(s, long, start=days[0], end=END,
                                                      exchange="NYSE")["receipt_id"]
            dids[s] = self.write(s, days, 1, stamp)
        params = dict(history_ids=hids, daily_ids=dids, market="SPY", sectors={"A": "B"},
                      comparators=["C"], exchange="NYSE", as_of=PAST, calendar_available_at=PAST)
        panel = audit_history_panel(long, self.short, **params)
        self.args = dict(params=params, expected=panel, boundary=BOUNDARY, target=TARGET, as_of=NOW)

    def write(self, s, days, key=2, stamp=NOW, *, observed=None, reuse=False, **changes):
        data = raw(s, days, **changes)
        record = canonical(dict(symbol=s, source=market_feed.HOST, interval="1d",
                                sha256=digest(data), observed_at=observed or stamp,
                                stored_at=stamp, available_at=stamp, request_seconds=0.01))
        name = f"{s}-{key}"
        rid = name + "-" + digest(record)
        if not reuse:
            store_new(self.short / (name+".raw"), data)
        store_new(self.short / (rid+".json"), record)
        return rid

    def audit(self, **changes):
        return audit_pair(self.short, **dict(self.args, **changes))

    def fill(self):
        return {s: self.write(s, [END, BOUNDARY, TARGET]) for s in IDS}

    def test_only_one_receipt_for_both_prices(self):
        self.assertEqual(self.audit(as_of=PAST)["rows"]["A"]["missing"], [BOUNDARY, TARGET])
        for s in IDS:
            self.write(s, [BOUNDARY], 2, EARLY)
            self.write(s, [TARGET], 3)
        result = self.audit()
        self.assertEqual(result["status"], "GAP")
        self.assertEqual(result["closes"], {})
        self.assertEqual(result["rows"]["A"]["missing"], [])
        self.assertEqual(result["rows"]["A"]["issues"], ["NO_SINGLE_RECEIPT"])

    def test_order_by_visibility_not_filename(self):
        initial = self.fill()
        self.write("A", [BOUNDARY], 9, EARLY)
        self.write("A", [BOUNDARY, TARGET], 3, LATER)
        first = self.audit()
        self.assertTrue(first["ready"])
        self.assertEqual(first["rows"]["A"]["first_available_at"][BOUNDARY], EARLY)
        self.assertEqual(set(first["closes"]), set(IDS))
        self.assertEqual(first["closes"]["B"], {END: 3, BOUNDARY: 3, TARGET: 3})
        self.assertEqual(len(first["rows"]["A"]["receipts"]), 3)
        late = self.audit(as_of=LATER)
        self.assertEqual(late["rows"]["A"]["selected"], initial["A"])
        self.assertEqual(late["closes"], first["closes"])
        self.assertEqual(late["day_credit"], 0)
        self.assertFalse(late["eligible"])
        self.assertEqual(self.audit(as_of=EARLY)["rows"]["A"]["missing"], [TARGET])

    def test_old_boundary_revision_even_if_latest_agrees(self):
        self.write("C", [BOUNDARY], 3, EARLY, price="3." + "0"*15 + "1")
        self.fill()
        self.write("C", [BOUNDARY, TARGET], 4, LATER)
        report = self.audit(as_of=LATER)
        self.assertEqual(report["status"], "CONFLICT")
        self.assertEqual(report["rows"]["C"]["conflicts"], [BOUNDARY])
        self.assertIsNone(report["rows"]["C"]["selected"])
        self.assertEqual(report["closes"], {})
        self.assertEqual(report["rows"]["SPY"]["status"], "READY")

    def test_duplicate_key_change_and_bad_identity(self):
        self.fill()
        self.write("B", [END, BOUNDARY, TARGET], 2, LATER, reuse=True)
        self.write("A", [BOUNDARY, TARGET], 3, LATER, identity=99)
        # The duplicated raw key is an archive fault even at a prior cutoff.
        self.assertIn("REUSED_RECEIPT_KEY", self.audit()["rows"]["B"]["issues"])
        report = self.audit(as_of=LATER)
        self.assertEqual(report["status"], "CONFLICT")
        self.assertIn("REUSED_RECEIPT_KEY", report["rows"]["B"]["issues"])
        self.assertIn("INSTRUMENT_CHANGED", report["rows"]["A"]["issues"])

    def test_reject_unclosed_holiday_and_changed_origin(self):
        self.fill()
        self.write("C", [TARGET], 4, LATER, observed=TARGET+"T20:59:59Z")
        self.write("B", ["2026-02-16", BOUNDARY, TARGET], 4, LATER)
        (self.short / "SPY-1.raw").write_bytes(b"changed")
        report = self.audit(as_of=LATER)
        self.assertIn("SESSION_SEQUENCE", report["rows"]["B"]["issues"])
        self.assertIn("MISSING_FROZEN_RECEIPT", report["rows"]["SPY"]["issues"])
        self.assertIn("INVALID_RECEIPT", report["rows"]["C"]["issues"])
        self.assertEqual(report["closes"], {})

    def test_missing_comparator_preserves_other_evidence(self):
        for s in ("A", "SPY", "B"):
            self.write(s, [BOUNDARY, TARGET])
        result = self.audit()
        self.assertFalse(result["ready"])
        self.assertEqual(result["closes"], {})
        self.assertEqual(result["rows"]["C"]["missing"], [BOUNDARY, TARGET])
        self.assertEqual(result["rows"]["A"]["first_available_at"][TARGET], NOW)
        self.assertEqual(len(result["rows"]["SPY"]["receipts"]), 2)

    def test_gap_and_newer_valid_response_do_not_cancel_out(self):
        self.fill()
        self.write("B", [END, TARGET], 3, LATER)
        blocked = self.audit(as_of=LATER)
        self.assertEqual(blocked["status"], "CONFLICT")
        self.assertIn("SESSION_SEQUENCE", blocked["rows"]["B"]["issues"])
        self.assertEqual(blocked["closes"], {})

    def test_s48_removed_or_truncated_conflicting_metadata(self):
        self.fill()
        rid = self.write("A", [BOUNDARY], 9, EARLY, price="3.01")
        self.assertEqual(self.audit()["status"], "CONFLICT")
        path = self.short / (rid + ".json")
        path.rename(self.root / "removed")
        result = self.audit()
        self.assertIn("ORPHAN_RAW", result["rows"]["A"]["issues"])
        self.assertEqual(result["status"], "CONFLICT")
        self.assertEqual(result["closes"], {})
        (self.root / "removed").rename(self.short / (rid[:-1] + ".json"))
        result = self.audit()
        self.assertIn("INVALID_RECEIPT_NAME", result["rows"]["A"]["issues"])
        self.assertEqual(result["status"], "CONFLICT")
        self.assertEqual(result["closes"], {})

    def test_s48_archive_namespace_and_damage(self):
        self.fill()
        for name in ("AA-9.raw", "A-B-9.raw", "A.B-9.raw", "A-C-9-bad.json",
                     "B-Z-55.raw", "other_input.raw", ".DS_Store"):
            store_new(self.short / name, b"unrelated")
        self.assertTrue(self.audit()["ready"])
        for i, name in enumerate(("A-1.raw.bak", "A-7-bad.json", "A-2.broken",
                                  "A-3.raw.tmp", "A-01.raw", ".A-9.raw", "A-1.corrupt")):
            path = self.short / name
            store_new(path, b"damaged")
            result = self.audit()
            self.assertIn("INVALID_RECEIPT_NAME", result["rows"]["A"]["issues"])
            self.assertEqual(result["status"], "CONFLICT")
            path.rename(self.root / str(i))
        (self.short / "A-2.raw").rename(self.root / "removed")
        self.assertIn("ORPHAN_METADATA", self.audit()["rows"]["A"]["issues"])

    def test_s49_future_pollution_vs_legal_replay(self):
        self.fill()
        self.write("A", [END, BOUNDARY, TARGET], 3, LATER, price="3.01")
        self.assertTrue(self.audit()["ready"])
        self.assertEqual(self.audit(as_of=LATER)["status"], "CONFLICT")
        self.write("C", [END, BOUNDARY, TARGET], 4, "2099-01-01T00:00:00Z")
        result = self.audit()
        self.assertEqual(result["rows"]["C"]["status"], "CONFLICT")
        self.assertEqual(result["closes"], {})

    def test_s50_first_pair_requires_frozen_end(self):
        self.fill()
        self.write("B", [BOUNDARY, TARGET], 9, TARGET+"T21:59:59Z")
        result = self.audit()
        self.assertEqual(result["status"], "GAP")
        self.assertEqual(result["rows"]["B"]["issues"], ["NO_TRAINING_OVERLAP"])
        self.assertEqual(result["rows"]["B"]["missing"], [])
        self.assertIsNone(result["rows"]["B"]["selected"])
        self.assertEqual(result["closes"], {})
        self.write("A", [BOUNDARY, TARGET], 9, NOW)
        self.assertIn("NO_TRAINING_OVERLAP", self.audit()["rows"]["A"]["issues"])

    def test_scope_clock_and_dates(self):
        params = deepcopy(self.args["params"])
        params["comparators"] = []
        for changes in (dict(as_of="2099-01-01T00:00:00Z"), dict(params=params),
                        dict(boundary="2026-02-16"), dict(target="2026-02-19"),
                        dict(expected=dict(self.args["expected"], adjusted=True))):
            with self.subTest(key=list(changes)), self.assertRaises(ValueError):
                self.audit(**changes)
