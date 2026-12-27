"""Synthetic offline originals through the weekend controller and first Monday issue."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import test_company_handoff as handoff
import test_research_runtime as lab
from trading_system.core import instant
from trading_system.runtime import service
from trading_system.runtime.book import Book
from trading_system.runtime.day_residual import recorded
from trading_system.runtime.engine import Engine
from trading_system.runtime.signal_kernel import window


class ResidualHandoff(TestCase):
    def test_reviewed_earnings_and_late_receipt_at_the_same_checkpoint(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        timely = handoff.from_reviewed_index(root)
        self.addCleanup(timely.b.close)
        day = lab.TARGET
        cutoff = lab.clock("23:59", "2026-12-27")

        # Same reviewed articles, companies, ballots and event. Delay only the
        # transport of its final review until after both preparation cutoffs.
        late = Engine(Book(root / "late", "fixture"), handoff.first, day)
        self.addCleanup(late.b.close)
        late.b.select(lab.clock("13:00"), **lab.SETTINGS)
        handoff.add_history(late)
        rows = timely.feed.envelopes("news", lab.clock("14:00"))
        (event_ref,) = [lab.ref(r) for _, r in rows if r.get("kind") == "event"]
        with late.b.transaction():
            for at, r in rows:
                if r.get("source_sha256") == event_ref:
                    self.assertEqual(r["decision"], "approved")
                    at = lab.clock("08:45", day)
                late.feed.put(dict(kind="news", fixture=True, available_at=at, record=r))

        service.preview(late, lab.SETTINGS, lab.clock("14:01"))
        self.assertEqual(len(late.feed.records("news", cutoff)), len(rows) - 1)
        self.assertEqual(len(late.feed.records("news", lab.clock("08:45", day))), len(rows))

        def issue(engine):
            # The early-close fixture originally has a doji. Supply a closed,
            # non-neutral OHLC revision before freezing either card.
            bar = engine.feed.panel(lab.SETTINGS, lab.clock("14:00"), day)[lab.DAY]["UNIT"]
            c = bar["close"]
            engine.feed.put(
                dict(bar, open=c - 1, low=c - 1.1, high=c + 0.1, available_at=lab.clock("14:30"))
            )
            engine.run(through=handoff.et(day, "09:32:08").isoformat())
            b = engine.b
            row = b.read("daily", day)
            card, cp = row["card"], row["checkpoint"]
            self.assertTrue(row["issued"])
            self.assertEqual((row["revision"], card["at"]), ("v1", cutoff))
            self.assertEqual(card, b.read("prior", cp["card"]))
            research = b.read("research", cp["research"])
            company = next(r for r in research["companies"] if r["symbol"] == "UNIT")
            self.assertEqual((company["status"], company["start"]), ("active", False))
            self.assertEqual(research["review"]["reviewed_at"], cutoff)
            trial = recorded(row)
            self.assertIsNotNone(trial)
            self.assertEqual(trial["through"], lab.DAY)
            candle = card["day_slot"]["contribution_bps"]
            self.assertNotEqual(candle, 0)
            self.assertEqual(trial["candle_contribution_bps"], candle)
            from trading_system.runtime import day_segments

            segment = day_segments.recorded("fixture", row)
            self.assertEqual(segment["status"], "research")
            self.assertEqual(segment["previous"], trial["version"])
            self.assertEqual(segment["event_status"], trial["event_status"])
            self.assertEqual(segment["candle_contribution_bps"], candle)
            self.assertEqual(segment["unpriced_events"], bool(research["events"]))
            self.assertFalse(segment["published"])
            delta = (trial["reversal_bps"] - card["weak"]["components"]["reversal"]) / 2
            self.assertNotAlmostEqual(delta, 0)
            self.assertAlmostEqual(trial["mu_close"], card["mu_close"] + delta)

            # Recompute the unclipped six-minute drift against the original
            # intraday mean. Matching only the displayed version is insufficient.
            slot = b.read("slot", day + "/0")
            p, f = slot["prediction"], slot["features"]
            self.assertEqual(f["card_digest"], cp["card"])
            self.assertEqual(p["card_version"], card["version"])
            self.assertFalse(p["production"] or p["published"] or trial["published"])
            win = window(card, 0, instant(slot["end"]), f["duration"], f["scope"][3])
            drift = (card["mu_id"] - f["r_sofar_bps"]) * win.fraction
            self.assertLess(abs(drift), win.cap_bps)
            self.assertAlmostEqual(p["drift"], drift)
            return research, card, trial

        research, card, trial = issue(timely)
        (event,) = research["events"]
        (impact,) = card["events"]["impacts"]
        self.assertEqual(event["available_at"], lab.clock("13:17"))
        self.assertEqual(event["revision"], 1)
        self.assertEqual(trial["event_status"], "matched")
        self.assertEqual(trial["event"]["kind"], "earnings")
        self.assertEqual(trial["event"]["age"], 0)
        self.assertEqual(lab.ref(event), impact["version"])
        self.assertEqual(trial["event"]["version"], impact["version"])
        self.assertAlmostEqual(trial["event"]["weight"], event["direction"] * event["intensity"])
        self.assertAlmostEqual(trial["event"]["weight"], 0.2 * 0.46)
        self.assertLess(trial["damping"], 1)

        missing, other, control = issue(late)
        self.assertFalse(missing["events"] or other["events"]["impacts"])
        self.assertEqual(control["panel_version"], trial["panel_version"])
        self.assertEqual(control["event_status"], "missing_or_partial")
        self.assertIsNone(control["event"])
        self.assertEqual(control["damping"], 1)
