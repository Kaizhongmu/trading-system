"""Restart after a genuine equity halt. Normal exports, verifier and book throughout."""
from copy import deepcopy
from datetime import timedelta
from math import log
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, decode, digest, instant
from trading_system.runtime import approved_source as src, approved_view, connections
from trading_system.runtime.book import Book
from trading_system.runtime.feature_producer import PRODUCER, ROLES
from trading_system.runtime.minute_producer_source import _packet
from trading_system.runtime.outcomes import bind
from trading_system.shadow_exchange import store_new, private_dir, private_read
from trading_system.slots import MINUTE

if __package__:
    from .approved_slot_fixture import Sample, DAY, SETTINGS, original, witness_proposal, deliver_panel
else:
    from approved_slot_fixture import Sample, DAY, SETTINGS, original, witness_proposal, deliver_panel

SEC = timedelta(seconds=1)


class Resumption(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = home = Path(temp.name).resolve()
        self.book = Book(home / "fixture", "fixture")
        self.addCleanup(lambda: self.book.close())
        self.s = s = Sample(self.book, event="current", alter=dict(producer=PRODUCER))
        self.assertTrue(s.activate()["slot_ready"])
        self.session = s.daily["session"]
        self.open = instant(self.session["open_at"])
        self.plan = decode(private_read(s.root / "approval.json"))
        out = private_dir(home / "export", create=True)
        self.v = private_dir(home / "checker", create=True)
        start = dict(
            approval=s.pin,
            fixture=True,
            reviewer="observer",
            verified_at=(self.open - 2 * MINUTE).isoformat(),
            guard={},
            exports=src._location(out),
            verification=src._location(self.v),
        )
        opening = store_new(self.v / "opening.json", canonical(start))
        store_new(
            home / "minute-producer.json",
            canonical({DAY: dict(exports=str(out), verification=str(self.v), opening_pin=opening)}),
        )
        self.stream = out / (DAY + ".jsonl")
        self.stream.touch(mode=0o600)
        self.poll = connections.MinutePoll(home, stream=True)

    def tick(self, now):
        with patch("trading_system.minute_intake._now", return_value=now), patch.object(
            connections, "stamp", return_value=now.isoformat()
        ):
            return self.poll.tick(self.s.e, now, SETTINGS)

    def minute(self, j, minute, expected):
        end = self.open + (1 + j) * MINUTE
        seen = (end + 3 * SEC).isoformat()
        status = {2: "halted", 3: "resumed"}.get(j)
        observed = {}
        with self.stream.open("ab") as out:
            for leg in ROLES:
                bar = decode(minute[leg][j]["raw"].encode())
                symbol = bar["instrument_id"]
                row = {
                    k: bar[k]
                    for k in (
                        "kind",
                        "source_ref",
                        "venue_scope",
                        "currency",
                        "price_basis",
                        "adjustment_version",
                        "corporate_action_as_of",
                        "halt_status",
                        "open",
                        "high",
                        "low",
                        "close",
                        "volume",
                        "vwap",
                        "spread_bps",
                    )
                }
                row.update(
                    symbol=symbol,
                    fixture=True,
                    is_final=True,
                    is_backfill=False,
                    exchange=self.session["exchange"],
                    start=bar["bar_start"],
                    end=bar["bar_end"],
                    published_at=(end + 0.25 * SEC).isoformat(),
                )
                if status and leg == "equity":
                    row["halt_status"] = status
                raw = canonical(row) + b"\n"
                out.write(raw)
                _, payload, envelope = _packet(
                    raw, symbol, self.plan, self.s.pin, self.session, end, True, end + SEC, end + SEC
                )
                observed[symbol] = digest(envelope)
                expected[leg].append(dict(raw=payload.decode(), sha256=digest(payload), frozen_at=seen))
        self.assertIsNone(self.tick(end + SEC))
        name = end.strftime("%Y%m%dT%H%MZ")
        receipt = private_read(self.s.root / (name + ".capture"))
        proof = dict(
            approval=self.s.pin,
            end=end.isoformat(),
            reviewer="observer",
            capture=digest(receipt),
            verified_at=(end + 2 * SEC).isoformat(),
            envelopes=observed,
        )
        store_new(self.v / (name + ".verified"), canonical(proof))
        result = self.tick(end + 3 * SEC)
        self.assertEqual((result["status"], result["rows"]), ("HALTED" if status else "MINUTE_ONLY", 3))

    def test_resume_on_new_pair_and_do_not_label_across_halt(self):
        s = self.s
        expected = {k: [] for k in ROLES}
        for i in range(6):
            m, sig, ev = deepcopy(original(i, s.event))
            end = instant(sig.slot_end)
            deliver_panel(s, ev, i)
            for j in range(i * 2, i * 2 + 2):
                self.minute(j, ev["delivery"]["minutes"], expected)
            s.e.shadow.prime(s.e, end + 4 * SEC)
            if i == 1:
                self.assertEqual(s.slot(i)["forecast"]["reason_codes"], ["HALTED_OR_WARMUP"])
                self.assertFalse((s.delivery / "1.json").exists())
                self.book.close()
                self.book = Book(self.home / "fixture", "fixture")
                s.reopen(self.book)
                self.poll = connections.MinutePoll(self.home, stream=True)
                continue
            ev["delivery"]["minutes"] = deepcopy(expected)
            f = ev["features"]
            refs = set(ev["approved_refs"]) - {f["market_snapshot_ref"], f["transform_audit_ref"]}
            f.update(market_snapshot_ref=bind(expected), transform_audit_ref=bind(ev["delivery"]))
            ev["approved_refs"] = refs | {f["market_snapshot_ref"], f["transform_audit_ref"]}
            for health in ev["health"].values():
                health["available_at"] = (end + 3 * SEC).isoformat()
            witness_proposal(s, i, m, ev)
            s.e.shadow.prime(s.e, end + 6 * SEC)
            rec = s.slot(i)
            self.assertEqual(rec["forecast"]["kind"], "PREDICTION", rec["forecast"])
            self.assertEqual(rec["features"]["factors"][0]["value"]["raw"], 3)
            if i == 2:
                self.assertEqual(rec["market_control"]["first_kind"], "close")
                self.assertEqual(rec["market_control"]["start_ref"], expected["market"][3]["sha256"])
                self.assertIn("live", approved_view.current(self.book, rec["at"], enabled=True))
        scope = dict(day=DAY, symbol="AA")
        crossed = approved_view.project(self.book, rec["at"], slot=0, **scope)
        self.assertEqual(crossed["settlement_gaps"], ["SHADOW_WINDOW_INTERRUPTION"])
        self.assertIsNone(crossed["label"])
        recovered = approved_view.project(self.book, rec["at"], slot=2, **scope)
        self.assertEqual(recovered["status"], "mature")
        self.assertAlmostEqual(recovered["label"]["actual_bps"], 10000 * log(103 / 102.4))
        self.assertEqual(self.book.verify()["labels"], 1)
