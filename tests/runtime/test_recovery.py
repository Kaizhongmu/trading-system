"""Isolated corruptions, cross-period clocks and repeatability. No live samples."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, digest, instant
from trading_system.runtime import desk, guard, outcomes, review_io, service, workspace
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from trading_system.runtime.metrics import report
from test_application import FIRST, LAST, SETTINGS, fill
import test_research_runtime as lab


def stamp(day=FIRST, t="00:00"):
    return et(day, t).isoformat()


class Recovery(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.b = Book(self.root / "test", "fixture")
        self.addCleanup(lambda: self.b.close())
        self.engine = Engine(self.b, FIRST, LAST)
        self.feed = self.engine.feed

    def test_receipts_cover_values_times_and_missing_rows(self):
        self.b.select(stamp(), **SETTINGS)
        fill(self.engine, n=8)
        self.engine.run(through=stamp(t="09:38:08"))
        inside = self.b.verify()
        self.assertGreater(inside["labels"], 0)
        for sql in (
            "UPDATE labels SET body=x'7b7d'",
            "DELETE FROM labels",
            "UPDATE pending SET base=10",
            "DELETE FROM pending",
            "UPDATE inputs SET ready='2026-02-02' WHERE rowid=2",
            "UPDATE jobs SET at='2026-01-01'",
            "DELETE FROM seals",
            "UPDATE seals SET previous='bad' WHERE seq=2",
        ):
            with self.subTest(sql=sql):
                self.b.conn.execute("BEGIN")
                try:
                    self.b.conn.execute(sql)
                    with self.assertRaises(ValueError):
                        self.b.verify()
                finally:
                    self.b.conn.rollback()
        self.assertEqual(self.b.verify(), inside)
        copy = self.root / "replica"
        snap = workspace.snapshot(self.b, copy)
        self.assertEqual(snap["entries"], inside)
        self.assertFalse(snap["independent_media_verified"])
        self.assertEqual(digest((copy / "journal.sqlite3").read_bytes()), snap["digest"])

    def test_never_delete_aged_unverified_copy(self):
        # Exercise the same retention code without ever writing a real-mode record.
        old = self.root / "backups" / "2025-05-05"
        old.mkdir(mode=0o700, parents=True)
        (self.root / "backups").chmod(0o700)
        (old / "journal.sqlite3").write_bytes(b"unverified")
        (old / "receipt.json").write_bytes(canonical(dict(mode="local", digest=digest(b"unverified"))))
        with patch.object(service, "stamp", return_value=stamp()):
            service._backup(self.b, self.root, FIRST)
        self.assertEqual((old / "journal.sqlite3").read_bytes(), b"unverified")
        self.assertEqual(self.b.latest("retention", stamp())["review_required"], [old.name])

    def test_configuration_not_dropped(self):
        proposed = selection(
            "UNIT",
            "AAA",
            "BBB",
            signal={"ridge": 0.2},
            research={"sigma_days": 31},
            safety={"T17_windows": 2},
        )
        self.b.select(stamp(), **proposed)
        self.assertEqual(self.b.latest("selection", stamp()), proposed)
        with self.assertRaises(ValueError):
            selection("UNIT", "AAA", "BBB", signal={"ridge": True})
        with self.assertRaises(ValueError):
            selection("UNIT", "AAA", "BBB", safety={"T17_windows": 1})
        with self.assertRaises(ValueError):
            selection("UNIT", "AAA", "BBB", research={"sigma_days": -3})

    def test_late_selection_does_not_replace_locked_v1(self):
        self.b.select(stamp(), **SETTINGS)
        fill(self.engine, n=2)
        self.b.select(stamp(LAST, "08:45"), **dict(SETTINGS, category="updated", minutes=6))
        self.engine.run(through=stamp(LAST, "09:32:08"))
        row = self.b.read("daily", LAST)
        self.assertTrue(row["issued"])
        self.assertEqual(row["settings"], SETTINGS)
        self.assertEqual(row["revision"], "v1")
        self.assertEqual(self.b.read("slot", LAST + "/0")["selection"], outcomes.bind(SETTINGS))
        bases = [x for x in self.b.history("checkpoint", stamp(LAST, "10:00"), 10) if x["target"] == LAST]
        self.assertEqual(bases[0]["parent"], bases[1]["card"])
        for date in (FIRST, "2026-11-28"):
            state = desk.project(self.b, at=stamp(LAST, "09:32:08"), day=date)
            cutoff = instant(stamp(date, "23:59:59.999999"))
            for entry in [
                *state["tasks"],
                state["training"],
                state["learning"],
                state["research"],
                state["card"],
            ]:
                if entry:
                    self.assertLessEqual(instant(entry["at"]), cutoff)
        state = desk.project(self.b, at=stamp(LAST, "09:32:08"), day=FIRST, slot=0)
        self.assertEqual(len(state["series"]), 1)
        self.assertEqual(state["counts"]["slot"], 1)

    def test_revision_without_a_parent_cannot_fit(self):
        self.b.select(stamp(LAST, "08:05"), **SETTINGS)
        fill(self.engine, n=2)
        for t in self.engine.tasks(LAST, SETTINGS):
            if t.part == "v2" or t.name == "activate":
                self.engine.execute(t)
        self.assertIsNone(self.b.latest("training", stamp(LAST, "09:10")))
        self.assertIsNone(self.b.latest("checkpoint", stamp(LAST, "09:10")))
        self.assertFalse(self.b.read("daily", LAST)["issued"])

    def test_mandatory_withdrawal_overrides_the_fallback(self):
        self.b.select(stamp(), **SETTINGS)
        fill(self.engine, n=2)
        self.engine.run(through=stamp(LAST, "08:29"))
        from trading_system.runtime import research

        original = research.analyze

        def withdrawal(**kwargs):
            result = original(**kwargs)
            result["review"].update(allow_prior=False, status="blocked")
            result["version"] = outcomes.bind({k: v for k, v in result.items() if k != "version"})
            return result

        with patch.object(research, "analyze", side_effect=withdrawal):
            self.engine.run(through=stamp(LAST, "09:32:08"))
        day = self.b.read("daily", LAST)
        self.assertEqual(day["revision"], "v2")
        self.assertFalse(day["issued"])
        self.assertIn("AGENT3_BLOCKED", day["gaps"])
        self.assertIsNone(self.b.read("slot", LAST + "/0")["prediction"]["mean_bps"])

    def test_coverage_incident_stops_prepared_card(self):
        from trading_system.runtime import daily

        self.b.select(stamp(), **SETTINGS)
        fill(self.engine, n=2)
        old = daily.prior

        def breach(**kwargs):
            card = old(**kwargs)
            card["gaps"].append("T16_COVERAGE_ID")
            card["version"] = outcomes.bind({k: v for k, v in card.items() if k != "version"})
            return card

        with patch.object(daily, "prior", side_effect=breach):
            self.engine.run(through=stamp(t="09:00"))
        self.assertFalse(self.b.read("daily", FIRST)["issued"])
        self.assertTrue(guard.outstanding(self.b, stamp(t="09:30"), "AAA", "PART1"))

    def test_quality_holds_persist_and_do_not_cross_parts(self):
        self.b.select(stamp(), **SETTINGS)
        fill(self.engine, n=2)
        self.engine.run(through=stamp(t="13:02"))
        self.assertTrue(self.b.read("safety", FIRST)["parts"]["PART2"]["T18"]["would_alert"])
        self.b.close()
        self.b = Book(self.root / "test", "fixture")
        engine = Engine(self.b, FIRST, LAST)
        engine.run(through=stamp(LAST, "09:32:08"))
        self.assertTrue(self.b.read("daily", LAST)["issued"])
        self.assertIn("HOLD_ALL", self.b.read("slot", LAST + "/0")["prediction"]["gaps"])
        self.assertTrue(guard.outstanding(self.b, stamp(LAST, "09:35"), "OTHER", "PART2"))
        self.assertFalse(guard.outstanding(self.b, stamp(LAST, "09:35"), "AAA", "PART1"))

    def test_daily_prefix_cannot_block_later_minute_initialization(self):
        prior = "2026-11-25"
        self.b.select(stamp(prior), **SETTINGS)
        fill(self.engine)
        engine = Engine(self.b, LAST, LAST, initialization=dict(first=prior, minute_from=FIRST))
        engine.run(through=stamp(LAST, "09:32:08"))
        self.assertTrue(self.b.read("daily", prior)["issued"])
        self.assertEqual(self.b.read("review", prior)["counts"]["planned"], 0)
        self.assertEqual(set(self.b.read("safety", prior)["parts"]), {"PART1"})
        early = self.b.read("review", FIRST)
        self.assertEqual(early["counts"]["planned"], 102)
        self.assertEqual(early["counts"]["labeled"], 102)
        self.assertEqual(self.b.read("safety", FIRST)["parts"]["PART2"]["T16"]["sessions"], 1)
        self.assertEqual(self.b.latest("training", stamp(LAST, "09:33"))["samples"], 102)

    def test_warm_minute_plan_preserves_missing_day_hold(self):
        prior = "2026-11-25"
        self.b.select(stamp(prior), **SETTINGS)
        fill(self.engine)
        engine = Engine(self.b, LAST, LAST, initialization=dict(first=prior, minute_from=prior))
        engine.run(through=stamp(LAST, "00:00"))
        self.assertEqual(self.b.read("review", prior)["counts"]["planned"], 192)
        self.assertTrue(self.b.read("safety", prior)["parts"]["PART2"]["T18"]["would_alert"])
        self.assertIn("HOLD_AAA", self.b.read("slot", FIRST + "/0")["prediction"]["gaps"])

    def test_prewarm_is_excluded_from_deployment(self):
        self.b.select(stamp(), **SETTINGS)
        fill(self.engine)
        warm = dict(first=FIRST, minute_from=FIRST)
        engine = Engine(self.b, LAST, LAST, initialization=warm)
        engine.run(through=stamp(LAST, "09:32:08"))
        self.assertEqual(self.b.latest("training", stamp(LAST, "09:33"))["samples"], 102)
        data = report(self.b, LAST, LAST, stamp(LAST, "09:33"))
        self.assertEqual(data["counts"]["sessions"], 1)
        self.assertEqual(data["counts"]["checked"], 1)
        self.assertEqual(data["counts"]["labeled"], 0)
        self.assertEqual(
            self.b.read("daily", LAST)["checkpoint"]["initial"]["at"], stamp("2026-11-29", "23:59")
        )
        self.assertEqual(workspace.initialization(self.feed, SETTINGS, LAST, LAST)["minute_from"], FIRST)

    def test_halts_and_unknown_basis_never_generate_a_cross_day_label(self):
        self.b.select(stamp(), **SETTINGS)
        self.b.once(
            "issue",
            stamp(t="09:00"),
            lambda: self.b.send("daily", FIRST, dict(symbol="AAA", day=FIRST, issued=True)),
        )
        day = self.engine.dates[FIRST]
        prev = day["previous_session"]
        original = dict(
            kind="daily",
            symbol="AAA",
            available_at=day["close_at"],
            day=FIRST,
            source="fixture",
            open=50,
            high=50,
            low=50,
            close=50,
            volume=100,
            fixture=True,
        )
        with self.assertRaisesRegex(ValueError, "UNTRADABLE"):
            self.feed.put(dict(original, halt_status="halted"))
        self.feed.put(dict(original, day=prev, open=100, high=100, low=100, close=100))
        self.feed.put(original)
        self.b.once("finish", stamp(t="14:00"), lambda: self.engine.settle(stamp(t="14:00")))
        label = next(self.b.rows("daily", stamp(t="14:00"), labeled=True))[2]
        self.assertIsNone(label["close"])
        self.assertIsNone(label["on"])

    def test_malformed_transport_is_rejected_before_commit(self):
        for kind in ("learning", "news", "source_gap", "execution", "review_receipt"):
            with self.assertRaisesRegex(ValueError, "MISSING_RECORD"):
                self.feed.put(dict(kind=kind, fixture=True, available_at=stamp()))
        row = dict(
            kind="gap",
            available_at=stamp(),
            channel=lab.WEB,
            publisher="Fixture",
            reason="no_session",
            observed_at=stamp(),
        )
        self.feed.put(dict(kind="source_gap", fixture=True, available_at=stamp(), record=row))
        self.assertEqual(self.feed.records("news", stamp()), [row])

    def test_same_news_archive_yields_newly_visible_items(self):
        # Stub only the physical sink to keep the archive in an isolated test directory.
        src = self.root / "news" / "Skill1-fixture"
        src.mkdir(parents=True)
        rows = [lab.article(), lab.article(article_id="future", available_at=lab.clock("13:30"))]
        (src / "articles.jsonl").write_bytes(b"\n".join(map(canonical, rows)))
        ledger = set()

        def store(records, *, ref, received):
            if ref in ledger:
                return 0
            ledger.add(ref)
            return len(records)

        with patch.object(self.feed, "news", side_effect=store):
            for t, expected in (("13:06", 1), ("14:00", 2), ("14:01", 0)):
                data = workspace.sources(self.feed, SETTINGS, lab.clock(t), news=src.parent)
                self.assertEqual(data["news"][0]["rows"], expected)
        self.assertEqual(len(ledger), 2)

    def test_execution_evidence_is_bound_and_replay_cannot_self_credit(self):
        record = dict(
            day=FIRST,
            slot=0,
            symbol="AAA",
            instrument_id="AAA",
            verified_ref="external",
            available_at=stamp(t="10:00"),
        )
        self.feed.put(
            dict(kind="execution", fixture=True, available_at=record["available_at"], record=record)
        )
        self.assertFalse(review_io.executions(self.feed, "AAA", stamp(t="09:59")))
        self.assertEqual(review_io.executions(self.feed, "AAA", stamp(t="10:01"))[(FIRST, 0)], record)
        self.feed.put(
            dict(
                kind="execution",
                fixture=True,
                available_at=stamp(t="10:05"),
                record=dict(record, verified_ref="conflict"),
            )
        )
        self.assertFalse(review_io.executions(self.feed, "AAA", stamp(t="10:06")))
        self.assertEqual(
            review_io.admitted(self.b, self.feed, stamp(t="11:00"), SETTINGS, None), ([], [])
        )

    def test_first_eligible_execution_is_separate_from_minute_and_beta(self):
        self.b.select(stamp(), **SETTINGS)
        fill(self.engine, n=3)
        begin = stamp(t="09:31")
        event = dict(
            available_at=begin,
            first_published_at=stamp(t="09:30"),
            symbols=["AAA"],
            event_id="demo",
            first_day=FIRST,
        )

        def start():
            outcomes.register_events(self.b, self.feed, SETTINGS, self.engine.dates, [event], begin)

        self.b.once("start", begin, start)
        key, origin, _ = next(self.b.rows("event_origin", begin))
        item = self.b.read("event_window", key + "/0")
        self.assertTrue(origin["beta"])
        traded = [d for d, s in self.engine.dates.items() if s["open_at"]]
        after = stamp(t="13:01")

        def label(at, base=origin):
            return outcomes._event_label(self.feed, self.engine.dates, traded, item, base, at)

        self.assertEqual(label(after, dict(origin, beta=None))[1], "NO_PRE_EVENT_BETA")
        self.assertEqual(label(begin)[1], "ADJUSTED_LABEL_MISSING")
        self.assertEqual(label(after)[1], "PARTIAL_TRADE_MISSING")
        trade = dict(
            at=stamp(t="09:31:01"),
            available_at=stamp(t="09:31:02"),
            event_id=event["event_id"],
            symbols=["AAA", "BBB", "CCC"],
            adjusted=[70.0, 72.0, 74.0],
            verified_ref="independent-fixture",
            first_executable=True,
            adjustment="adjusted",
            adjustment_version="fixture-1",
            interruptions=[],
        )

        def send(row):
            self.feed.put(
                dict(kind="event_trade", record=row, fixture=True, available_at=stamp(t="13:02"))
            )

        for change in (
            dict(first_executable=False),
            dict(at=stamp(t="09:32")),
            dict(interruptions=[begin]),
        ):
            with self.assertRaises(ValueError):
                send(dict(trade, **change))
        send(trade)
        self.assertEqual(label(after)[1], "PARTIAL_TRADE_MISSING")
        due = stamp(t="13:02")
        final, reason = label(due)
        self.assertIsNone(reason)
        self.assertTrue(final["partial"])
        self.assertIsNone(final["on_bps"])
        self.assertEqual(final["first_trade_ref"], outcomes.bind(trade))
        self.assertEqual(final["available_at"], due)
        self.b.once(
            "settled", due, lambda: outcomes.settle_events(self.b, self.feed, self.engine.dates, due)
        )
        self.assertEqual(next(self.b.rows("event_window", due, labeled=True))[2], final)
        self.assertEqual(len(list(self.b.rows("event_window", after, labeled=True))), 0)

    def test_reweight_keeps_locked_facts_across_preview_and_preparation(self):
        a, b = lab.article(), lab.article(lab.APPLE)
        source = lab.checked(a) + lab.checked(b)
        for i, name in enumerate(lab.NAMES, 1):
            source += lab.checked(lab.company([a, b], symbol=name, index=i))
        engine = Engine(self.b, lab.DAY, lab.TARGET)
        with self.b.transaction():
            for record in source:
                self.feed.put(
                    dict(fixture=True, kind="news", available_at=record["available_at"], record=record)
                )
        at = lab.clock("15:05")
        first, second = lab.SETTINGS, dict(
            lab.SETTINGS, weights=dict(lab.SETTINGS["weights"], growth=30, maturity=0)
        )
        self.b.select(at, **first)
        service.preview(engine, first, at)
        old = engine.previous_research(first, at, preview=True)
        self.assertIsNotNone(old["score"])
        self.b.select(lab.clock("16:00"), **second)
        service.preview(engine, second, lab.clock("16:01"))
        current = engine.previous_research(second, lab.clock("16:02"), preview=True)
        self.assertEqual(old["assessment_at"], current["assessment_at"])
        self.assertNotEqual(old["selection_ref"], current["selection_ref"])
        self.assertNotEqual(old["score"], current["score"])
        self.assertEqual(old, engine.previous_research(first, at, preview=True))
        self.assertIsNone(engine.previous_research(second, lab.clock("16:03")))
        task = next(
            t for t in engine.tasks("2026-12-25", second) if t.name == "prepare" and t.part == "friday"
        )
        engine.execute(task)
        registered = engine.previous_research(second, task.when.isoformat())
        self.assertEqual(registered["score"], current["score"])
        self.assertEqual(registered["assessment_at"], task.when.isoformat())

    def test_news_flag_changes_on_evidence_and_halt(self):
        timing = dict(
            published_at=lab.clock("12:01"),
            first_seen_at=lab.clock("12:02"),
            body_seen_at=lab.clock("12:03"),
            first_knowable_at=lab.clock("12:04"),
            available_at=lab.clock("12:05"),
        )
        a, b = lab.article(**timing), lab.article(lab.APPLE, **timing)
        engine = Engine(self.b, lab.DAY, lab.DAY)
        source = (
            lab.checked(a)
            + lab.checked(b)
            + lab.checked(lab.company([a, b], available_at=lab.clock("12:09"), quarters=[]))
        )
        event = lab.event([a], major=True, available_at=lab.clock("12:18"))
        for ballot in event["ballots"]:
            ballot.update(intensity=0.9, at=lab.clock("12:17"))
        listing = dict(
            kind="listing",
            symbol="UNIT",
            article_refs=[lab.ref(a)],
            status_ref=lab.ref(a),
            status="halted",
            by="author",
            available_at=lab.clock("12:20"),
        )
        for rec in source + lab.checked(event) + lab.checked(listing):
            self.feed.put(dict(kind="news", fixture=True, available_at=rec["available_at"], record=rec))
        flags = []
        for t in ("12:14", "12:19", "12:21"):
            self.b.once(
                "flag/" + t, lab.clock(t), lambda: flags.append(engine._flag(lab.SETTINGS, lab.clock(t)))
            )
        self.assertFalse(flags[0]["major"])
        self.assertTrue(flags[1]["major"])
        self.assertTrue(flags[2]["blocked"])
        self.assertFalse(flags[2]["major"])
        self.assertEqual(len(self.b.history("event_flag/UNIT", lab.clock("14:00"), 10)), 3)
