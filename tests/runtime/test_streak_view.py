"""Isolated accounting probes only. Temporary anchor values have no operational authority."""
from contextlib import closing
from datetime import date, timedelta
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from trading_system.core import canonical, decode, digest
from trading_system.live_streak import registry_pin
from trading_system.runtime.streak_view import summarize
from trading_system.shadow_journal import Journal
from trading_system.trading_clock import calendar_rows

# Keep the canonical M6 slot/receipt generator as the single source of test vectors.
spec = spec_from_file_location(
    "streak_vectors", Path(__file__).resolve().parents[1] / "m6" / "test_live_streak.py"
)
vectors = module_from_spec(spec)
spec.loader.exec_module(vectors)
AT = "2026-11-25T23:00:00Z"
LATER = "2026-12-01T23:00:00Z"


def write(path, obj):
    raw = canonical(obj)
    path.write_bytes(raw)
    path.chmod(0o600)
    return digest(raw)


def collection():
    received = "2026-11-25T14:31:01Z"
    row = dict(
        kind="minute",
        day=vectors.START,
        symbol="AA",
        source="isolated",
        start="2026-11-25T14:30:00Z",
        end="2026-11-25T14:31:00Z",
        received_at=received,
        available_at=received,
        open=1,
        high=2,
        low=1,
        close=2,
        volume=10,
    )
    return dict(mode="prospective", received_at=received, row=row)


class StreakView(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.home = self.tmp / "desk"
        self.root = self.home / "live-01"
        self.home.mkdir(mode=0o700)
        self.root.mkdir(mode=0o700)
        self.packet = self.root / "packet.json"
        self.witness = self.tmp / "witness.json"
        self.db = self.root / "journal" / "journal.sqlite3"
        env = patch.dict(os.environ, TRADING_LIVE01_WITNESS=str(self.witness), TRADING_LIVE01_ANCHOR="")
        env.start()
        self.addCleanup(env.stop)
        fixture = self.f = vectors.Streak()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.journal = Journal(self.db.parent)
        self.plans = {p["object_id"]: p for p in (fixture.a, fixture.b, fixture.c)}

    def rows(self, day=0, **cases):
        return {k: [self.f.record(plan, day, **cases.get(k, {}))] for k, plan in self.plans.items()}

    def seal(self, records, *, receipts=(), at=AT, plans=None, mode="prospective", exclude=(), **changes):
        """Stand-in for an independent reviewer, confined to a private temporary directory."""
        plans = self.plans if plans is None else plans
        packet = dict(
            schema="LIVE-01/packet/1",
            mode=mode,
            first_day=vectors.START,
            calendar_available_at=vectors.AVAILABLE,
            plans=plans,
            records=records,
            collections=list(receipts),
        )
        registry = registry_pin(plans)
        with closing(sqlite3.connect(self.db.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            anchors = {
                h: decode(b)["envelope"]["run_id"]
                for h, b in conn.execute("SELECT hash,body FROM receipts")
            }
        pins = self.f.pins | {registry} | {vectors.pin(["LIVE-01/collection", r]) for r in receipts}
        w = dict(
            schema="LIVE-01/witness/1",
            mode="prospective",
            decision="approved",
            reviewer="separate-review",
            reviewed_at=at,
            valid_until="2026-12-23T23:59:59Z",
            packet_digest=write(self.packet, packet),
            registry_digest=registry,
            verified_pins=sorted(pins - set(exclude)),
            journal_anchors=anchors,
            journal_digest=digest(self.db.read_bytes()),
        )
        w.update(changes)
        os.environ["TRADING_LIVE01_ANCHOR"] = write(self.witness, w)
        return w

    def test_no_witness_or_missing_source_never_bootstraps_trust(self):
        before = list(self.tmp.rglob("*"))
        got = summarize(self.home, at=AT)
        self.assertEqual((got["status"], got["live_streak"], got["verified"]), ("NO_ANCHOR", 0, False))
        self.assertTrue(got["recovery"])
        self.assertEqual(before, list(self.tmp.rglob("*")))
        self.seal({})
        self.packet.unlink()
        self.assertEqual(summarize(self.home, at=AT)["status"], "NO_PACKET")
        self.assertFalse(self.packet.exists())

    def test_verified_intersection_anonymous_and_readonly(self):
        receipt = collection()
        witness = self.seal(self.rows(), receipts=[receipt, receipt])

        def snapshot():
            return [
                (f, f.stat().st_mtime_ns, digest(f.read_bytes()))
                for f in sorted(self.tmp.rglob("*"))
                if f.is_file()
            ]

        before = snapshot()
        got = summarize(self.home, at=AT)
        self.assertEqual(before, snapshot())
        self.assertEqual(got["status"], "VERIFIED", got)
        self.assertEqual(
            [
                got[k]
                for k in (
                    "collection_days",
                    "benchmark_days",
                    "paired_days",
                    "common_days",
                    "live_streak",
                    "longest",
                )
            ],
            [1] * 6,
        )
        self.assertEqual(
            got["days"],
            [dict(day=vectors.START, collected=True, benchmarks=9, paired=9, common=True, gaps=[])],
        )
        self.assertEqual(len(got["objects"]), 3)
        self.assertTrue(got["verified"] and got["collection_verified"])
        self.assertFalse(got["orders"] or got["production"] or got["released"])
        shown = canonical(got).decode()
        for raw in (
            str(self.tmp),
            "candidate-one",
            "separate-review",
            "isolated",
            "AA",
            witness["registry_digest"],
            witness["journal_digest"],
            witness["verified_pins"][0],
        ):
            self.assertNotIn(raw, shown)

    def test_same_target_extra_object_and_incomplete_registry(self):
        rows = self.rows()
        self.plans["four"] = vectors.plan("four")
        self.seal(rows)
        got = summarize(self.home, at=AT)
        self.assertEqual((got["paired_days"], got["common_days"], len(got["objects"])), (1, 0, 4))
        self.assertIn("NO_REVIEWED_RECORD", got["gaps"])
        self.seal(rows, registry_digest=registry_pin({"one": self.f.a}))
        self.assertEqual(summarize(self.home, at=AT)["status"], "UNVERIFIED_REGISTRY")

    def test_no_target_substitution(self):
        self.plans.pop("two")
        self.seal(self.rows())
        got = summarize(self.home, at=AT)
        self.assertEqual(got["status"], "INCOMPLETE_REGISTRY")
        self.assertEqual((got["benchmark_days"], got["paired_days"], got["common_days"]), (1, 1, 0))
        self.assertFalse(got["verified"])

    def test_individual_maturity_safety_and_proxy_versus_pairing(self):
        self.seal(
            self.rows(
                one=dict(missing=["candidate"]),
                two=dict(ofi="SIGNED_VOLUME_PROXY"),
                three=dict(safe=False),
            )
        )
        got = summarize(self.home, at=AT)
        self.assertEqual((got["days"][0]["benchmarks"], got["days"][0]["paired"]), (8, 2))
        self.assertEqual((got["paired_days"], got["common_days"], got["live_streak"]), (1, 0, 0))
        obj = {r["target"]: r["benchmarks"] for r in got["objects"]}
        self.assertEqual(obj["overnight"]["zero_return"], dict(matured=1, paired=0))
        self.assertEqual(obj["return_6min_bps"]["ofi_only"], dict(matured=0, paired=0))
        self.assertIn("TRUE_OFI_UNAVAILABLE", got["gaps"])
        self.assertIn("NO_SAFETY_RECEIPT", got["gaps"])

    def test_open_market_holiday_early_close_and_stale_snapshot(self):
        self.seal(self.rows())
        open_session = summarize(self.home, at="2026-11-27T17:59:59Z")
        self.assertEqual((open_session["pending"], open_session["live_streak"]), (["2026-11-27"], 1))
        closed = summarize(self.home, at="2026-11-27T18:00:00Z")
        self.assertEqual((closed["common_days"], closed["live_streak"], closed["longest"]), (1, 0, 1))
        self.assertEqual([d["day"] for d in closed["days"]], [vectors.START, "2026-11-27"])
        expired = summarize(self.home, at="2026-12-23T23:59:59Z")
        self.assertEqual((expired["status"], expired["common_days"]), ("UNVERIFIED_WITNESS", 0))

    def test_missing_leg_pin_is_never_inferred_from_the_packet(self):
        rows = self.rows()
        rec = rows["one"][0]
        sample = rec["samples"][0]
        name = "zero_return"
        missing = vectors.pin(
            [
                rec["plan_digest"],
                vectors.START,
                rec["sample_set_ref"],
                "A",
                sample["end"],
                sample["input_ref"],
                name,
                sample["controls"][name],
            ]
        )
        self.seal(rows, exclude=[missing])
        got = summarize(self.home, at=AT)
        self.assertEqual((got["days"][0]["paired"], got["live_streak"]), (8, 0))
        self.seal(rows, exclude=[registry_pin(self.plans)])
        self.assertEqual(summarize(self.home, at=AT)["status"], "UNVERIFIED_REGISTRY")

    def test_replay_fixture_and_late_candidate(self):
        rows = self.rows(one=dict(mode="fixture"), three=dict(mode="historical"), two=dict(late=True))
        self.seal(rows)
        got = summarize(self.home, at=AT)
        self.assertEqual((got["benchmark_days"], got["paired_days"], got["live_streak"]), (1, 0, 0))
        for mode in ("replay", "fixture"):
            self.assertEqual(summarize(self.home, at=AT, mode=mode)["status"], "NON_LIVE")
            self.seal(rows, mode=mode, receipts=[collection()])
            got = summarize(self.home, at=AT)
            self.assertEqual((got["status"], got["collection_days"]), ("UNVERIFIED_PACKET", 0))

    def test_collection_does_not_require_model_or_prove_any_pair(self):
        self.seal({}, plans={}, receipts=[collection()])
        got = summarize(self.home, at=AT)
        self.assertEqual((got["collection_days"], got["benchmark_days"], got["common_days"]), (1, 0, 0))
        self.assertFalse(got["verified"])
        self.assertTrue(got["collection_verified"])
        bad = []
        for k in ("fixture", "is_backfill", "replay", "historical", "halted"):
            row = collection()
            row["row"][k] = True
            bad.append(row)
        late = collection()
        late["received_at"] = late["row"]["received_at"] = late["row"][
            "available_at"
        ] = "2026-11-25T14:31:10.000001Z"
        self.seal({}, receipts=bad + [late, dict(collection(), mode="fixture")])
        got = summarize(self.home, at=AT)
        self.assertEqual((got["collection_days"], got["live_streak"]), (0, 0))
        self.assertIn("INVALID_COLLECTION", got["gaps"])
        self.seal(
            {}, receipts=[collection()], exclude=[vectors.pin(["LIVE-01/collection", collection()])]
        )
        self.assertEqual(summarize(self.home, at=AT)["collection_days"], 0)

    def test_each_collection_clock_and_duplicate_date(self):
        def receipt(kind, received_at, available_at, **values):
            return dict(
                mode="prospective",
                received_at=received_at,
                row=dict(
                    kind=kind,
                    day=vectors.START,
                    symbol="AA",
                    source="isolated",
                    available_at=available_at,
                    **values
                ),
            )

        close, before = "2026-11-25T21:00:00Z", "2026-11-25T20:59:59Z"
        early, pre = "2026-11-25T12:29:00Z", "2026-11-25T12:30:00Z"
        prices = dict(open=1, high=2, low=1, close=2, volume=10)
        each = [
            receipt("daily", close, close, **prices),
            receipt("pre", pre, pre, observed_at=early, pre_bps=2),
        ]
        for receipts in ([each[0]], [each[1]], each + [collection()]):
            self.seal({}, receipts=receipts)
            got = summarize(self.home, at=AT)
            self.assertEqual(got["collection_days"], 1)
            self.assertNotIn("INVALID_COLLECTION", got["gaps"])
        late = collection()
        late["row"]["available_at"] = "2026-11-25T14:31:10.000001Z"
        self.seal(
            {},
            receipts=[
                receipt("daily", before, close, **prices),
                late,
                receipt("pre", early, pre, observed_at=pre, pre_bps=2),
            ],
        )
        got = summarize(self.home, at=AT)
        self.assertEqual(got["collection_days"], 0)
        self.assertIn("INVALID_COLLECTION", got["gaps"])

    def test_untrusted_rewrite_witness_and_path(self):
        w = self.seal({})
        self.packet.write_bytes(self.packet.read_bytes() + b" ")
        self.assertEqual(summarize(self.home, at=AT)["status"], "UNVERIFIED_PACKET")
        w["packet_digest"] = digest(self.packet.read_bytes())
        write(self.witness, w)
        self.assertEqual(summarize(self.home, at=AT)["status"], "UNVERIFIED_WITNESS")
        inside = self.home / "self.json"
        os.environ["TRADING_LIVE01_ANCHOR"] = write(inside, w)
        os.environ["TRADING_LIVE01_WITNESS"] = str(inside)
        self.assertEqual(summarize(self.home, at=AT)["status"], "UNVERIFIED_WITNESS")
        # Simulate a directory alias on a case-insensitive volume.
        os.environ["TRADING_LIVE01_WITNESS"] = str(self.witness)
        with patch.object(Path, "samefile", return_value=True):
            self.assertEqual(summarize(self.home, at=AT)["status"], "UNVERIFIED_WITNESS")
        link = self.tmp / "redirect"
        link.symlink_to(self.witness)
        os.environ["TRADING_LIVE01_WITNESS"] = str(link)
        self.assertEqual(summarize(self.home, at=AT)["status"], "UNVERIFIED_WITNESS")

    def test_original_journal_anchor_omission_and_export_mismatch(self):
        rows = self.rows()
        self.seal(rows, journal_anchors={})
        self.assertEqual(summarize(self.home, at=AT)["status"], "UNVERIFIED_JOURNAL")
        self.seal(dict(rows, two=[]))
        self.assertEqual(summarize(self.home, at=AT)["status"], "UNVERIFIED_JOURNAL")
        rows["one"][0]["journal"]["previous"] = "a" * 64
        self.seal(rows, receipts=[collection()])
        got = summarize(self.home, at=AT)
        self.assertEqual(
            (got["status"], got["live_streak"], got["collection_days"]), ("UNVERIFIED_JOURNAL", 0, 1)
        )

    def test_no_future_review_self_approval_or_disappearing_journal(self):
        rows = self.rows()
        for changes in (
            dict(reviewed_at=LATER),
            dict(reviewer=" model "),
            dict(reviewer=" Coordinator "),
            dict(decision="pending"),
            dict(reviewed_at="2026-11-25T20:59:59Z"),
        ):
            self.seal(rows, **changes)
            self.assertEqual(summarize(self.home, at=AT)["live_streak"], 0)
        self.seal(rows)
        self.db.unlink()
        self.assertEqual(summarize(self.home, at=AT)["status"], "UNVERIFIED_JOURNAL")
        self.assertFalse(self.db.exists())
        self.assertEqual(summarize(self.home, at="2099-01-01T00:00:00Z")["status"], "CLOCK")

    def test_late_review_cannot_fill_an_earlier_hole(self):
        edge = timedelta(hours=7, minutes=58) // timedelta(microseconds=1)
        rows = self.rows(one=dict(clock=(0, 0, 0, edge + 1)), three=dict(clock=(0, 0, 0, edge)))
        second = self.rows(day=1)
        self.seal({k: v + second[k] for k, v in rows.items()}, at="2026-11-27T23:00:00Z")
        got = summarize(self.home, at="2026-11-27T23:00:00Z")
        self.assertEqual([d["paired"] for d in got["days"]], [6, 9])
        self.assertEqual((got["common_days"], got["live_streak"]), (1, 1))
        self.assertIn("LATE_REVIEW", got["days"][0]["gaps"])

    def test_matching_database_digest_does_not_replace_original_chain_audit(self):
        rows = self.rows()
        with closing(sqlite3.connect(self.db)) as db:
            with db:
                db.execute("UPDATE sqlite_sequence SET seq=seq+1 WHERE name='receipts'")
        self.seal(rows)
        got = summarize(self.home, at=AT)
        self.assertEqual((got["status"], got["paired_days"]), ("UNVERIFIED_JOURNAL", 0))

    def test_ten_joint_sessions_and_following_gap_never_authorize_release(self):
        self.f.days = [
            s
            for s in calendar_rows(
                date.fromisoformat(vectors.START), date(2026, 12, 10), available_at=vectors.AVAILABLE
            )
            if s["open_at"]
        ]
        rows = {k: [] for k in self.plans}
        for i in range(10):
            for k, v in self.rows(i).items():
                rows[k].extend(v)
        at = self.f.days[9]["session_date"] + "T23:00:00Z"
        self.seal(rows, at=at)
        got = summarize(self.home, at=at)
        self.assertEqual((got["live_streak"], got["common_days"], got["minimum"]), (10, 10, 10))
        self.assertFalse(got["production"] or got["released"] or got["orders"])
        later = summarize(self.home, at="2026-12-10T23:00:00Z")
        self.assertEqual((later["live_streak"], later["longest"], later["common_days"]), (0, 10, 10))
