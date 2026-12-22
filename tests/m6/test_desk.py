"""Isolated boundary tests only. No research packet, network access or trading."""
from datetime import date, timedelta
from pathlib import Path
import tempfile
from unittest import TestCase

from trading_system.core import canonical, decode, digest
from trading_system.desk import _live_grid, _stop_codes
from trading_system.desk_audit import anchored, audit, exclusive
from trading_system.desk_inputs import _articles, inside, load_plan, settings
from trading_system.shadow_exchange import Exchange, private_read, store_new
from trading_system.trading_clock import calendar_rows


T = "2025-04-07T15:00:00Z"
LATER = "2025-04-07T15:00:00.000001Z"
VERSIONS = dict(data="unit", code="unit", prompt=None, model=None, factor=None,
                parameter="unit", rules="unit")


def _lead(published):
    return dict(article_id="unit", revision=1, title="t", translated_title=None,
                publisher="p", channel="c", source_url="https://example.invalid/",
                source_record_ref="ref", credibility="media", published_at=published,
                published_text=None, time_precision="exact", first_seen_at=T, available_at=T,
                domains=["unit"], evidence_level="headline", claim_type="unverified", summary=None,
                facts=[], attributed_opinions=[], duplicate_of=None, admission="lead",
                coverage="partial", missing_fields=["summary", "translated_title"])


class DeskTests(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name).resolve()
        self.journal = anchored(self.out)
        self.run = "run-" + "a" * 32
        self.bus = Exchange(run_id=self.run, calendar_version="unit",
                            versions=VERSIONS, journal=self.journal)

    def test_parameters(self):
        p = settings()
        self.assertEqual([p["R01"][k] for k in (
            "group_events", "instrument_events", "mature_sessions")], [15, 30, 10])
        self.assertEqual(sum(p["score_weights"]), 100)
        self.assertEqual(p["R02"]["sessions"], 20)
        self.assertEqual(p["R03"]["independent_copies"], 2)
        self.assertEqual(p["stop_remaining_pct"], 5)
        self.assertFalse(p["orders"] or p["production_signals"])

    def test_private_input(self):
        path = self.out / "input"
        pin = store_new(path, b"unit")
        self.assertEqual(private_read(path, pin), b"unit")
        self.assertRaises(FileExistsError, store_new, path, b"other")
        self.assertRaises(ValueError, load_plan, path, "a" * 64, T)
        self.assertRaises(ValueError, private_read, path, "0" * 64)
        self.assertRaises(ValueError, audit, self.out, "bad")
        for name in ("../a", "b/../c", "/a", "./a", "", "."):
            self.assertRaises(ValueError, inside, self.out, name)
        path.chmod(0o644)
        self.assertRaises(ValueError, private_read, path)

    def test_news_clock_and_binding(self):
        for published in (T, LATER):
            lead = _lead(published)
            body = canonical(lead)
            ledger = dict(unit=dict(symbols=["unit"], sha256=digest(body),
                                    locator="test", observed_at=T))

            def send():
                return self.bus.send("skill1", "agent3", "news.article", lead, as_of=T,
                                     key="unit", reasons=("LEAD",), status="REVIEW_REQUIRED",
                                     missing=lead["missing_fields"])

            if published == T:
                self.assertEqual(1, len(list(_articles(body, ledger, ["unit"], T))))
                key = send()
                lead["title"] = "mutated"
                self.assertEqual(self.bus.receive(key, "agent3", "news.article")["title"], "t")
                self.assertRaises(ValueError, self.bus.receive, key, "review", "news.article")
                self.assertRaises(ValueError, send)
                ledger["unit"]["sha256"] = "a" * 64
                self.assertRaises(ValueError, list, _articles(body, ledger, ["unit"], T))
            else:
                self.assertRaisesRegex(ValueError, "FUTURE_PUBLICATION", list,
                                       _articles(body, ledger, ["unit"], T))
                fresh = Exchange(run_id="b", calendar_version="u",
                                 versions=VERSIONS, journal=self.journal)
                self.bus = fresh
                self.assertRaisesRegex(ValueError, "FUTURE_PUBLICATION", send)

    def test_route_and_dependency(self):
        self.assertRaises(ValueError, self.bus.send, "skill1", "agent3", "news.article",
                          {}, as_of=T, key="unit", dependencies=("missing",))
        self.assertRaises(ValueError, self.bus.send, "skill1", "part1", "news.article",
                          _lead(T), as_of=T, key="unit")
        self.assertRaises(ValueError, self.bus.send, "agent3", "part1", "news.label",
                          {}, as_of=T, key="unit")

    def test_late_observation(self):
        for seconds, micro, end in ((10, 0, "GAP"), (10, 1, "OBSERVED_AFTER_SLA"),
                                    (20, 0, "OBSERVED_AFTER_SLA"), (20, 1, "OBSERVED_AFTER_TIMEOUT")):
            self.assertEqual(_stop_codes(["GAP"], timedelta(seconds=seconds, microseconds=micro))[-1], end)

    def test_slot_grid(self):
        day = date(2025, 11, 28)
        row = calendar_rows(day, day, available_at=T)[0]
        grid, active = _live_grid(row, 2, "2025-11-28T12:54:00-05:00")
        self.assertEqual((len(grid), active), (102, grid[-1]))
        self.assertIsNone(_live_grid(row, 2, "2025-11-28T12:56:00-05:00")[1])
        self.assertEqual(_live_grid(row, 2, "2025-11-28T09:31:59-05:00"), ([], None))
        closed = date(2025, 11, 27)
        self.assertEqual(_live_grid(calendar_rows(closed, closed, available_at=T)[0], 2,
                                    "2025-11-27T10:00:00-05:00"), ([], None))

    def _log(self):
        v = dict(incident_id="gap", scope="all", affected_refs=["unit"],
                 reason_codes=["GAP"], detected_at=T, notified_at=None, last_valid_at=None,
                 state="gap", was_tripped=False, latency_ms=None, recovery_ref=None,
                 mu_approval_ref=None)
        self.bus.send("monitor", "coordinator", "communicate.fault", v, as_of=T, key="gap",
                      status="BLOCKED", reasons=("GAP",))
        d = self.out / self.run
        d.mkdir(mode=0o700)
        note = dict(run_id=self.run, journal=self.journal.verify(), started=T, sealed=LATER)
        store_new(d / "receipt.json", canonical(note))
        return note

    def test_reopen_known_run(self):
        note = self._log()
        with exclusive(self.out) as j:
            self.assertEqual(j.verify(), note["journal"])
            self.assertRaises(ValueError, j.verify, anchors={note["journal"]["head"]: "b"})
            self.assertRaises(ValueError, j.verify, anchors={})
            self.assertRaises(ValueError, j.verify, anchors={"a" * 64: self.run})

    def test_never_recreate_after_ledger_loss(self):
        self._log()
        (self.out / "journal").rename(self.out / "gone")
        self.assertRaisesRegex(ValueError, "LEDGER_MISSING", anchored, self.out)
        self.assertFalse((self.out / "journal").exists())

    def test_mutation_of_existing_slot(self):
        args = ("part2", "review", "predictions.forecast")
        f = dict(instrument_id="unit", target_session="2025-04-07", slot_minutes=2,
                 slot_end=T, kind="NO_PREDICTION", observed_at=T, affected_scope="ALL",
                 quality_ref="q", reason_codes=["GAP"])
        opts = dict(key="unit", as_of=T, quality="q", status="NO_PREDICTION", reasons=("GAP",))
        self.assertEqual(self.bus.send(*args, f, **opts), self.bus.send(*args, f, **opts))
        self.assertEqual(self.journal.verify()["record_count"], 1)
        self.assertRaises(ValueError, self.bus.send, *args, dict(f, observed_at=LATER), **opts)
        self.assertRaises(ValueError, self.bus.send, *args, f, **dict(opts, key="other"))
        exported = decode(self.bus.export())
        self.assertTrue(exported["messages"][0]["envelope"]["is_shadow"])
