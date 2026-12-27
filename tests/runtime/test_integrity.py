"""Counterexamples for the application boundary. No network or real journals."""
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import canonical, instant
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from trading_system.runtime.inputs import Feed, validate_bar
from trading_system.runtime.integrity import price_scope
from trading_system.runtime import outcomes, desk, seals, workspace
from test_application import SETTINGS, FIRST, LAST, fill


def at(time):
    return et(FIRST, time).isoformat()


def bar(**changes):
    return dict(
        dict(
            kind="daily",
            symbol="AAA",
            instrument_id="AAA",
            source="independent",
            day=FIRST,
            available_at=at("13:00"),
            open=5,
            close=6,
            low=4,
            high=7,
            volume=200,
            adjustment="adjusted",
            adjustment_version="v1",
            currency="USD",
        ),
        **changes,
    )


class Identity(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def journal(self, mode, name=None):
        book = Book(self.root / (name or mode), mode)
        self.addCleanup(book.close)
        return book

    def test_nested_and_source_disclosures_never_cross_environment(self):
        delivery = self.root / "sample.jsonl"
        for mode in ("replay", "local"):
            book = self.journal(mode)
            f = Feed(book)
            for original in (
                bar(fixture=True),
                bar(source="fixture"),
                bar(source="test-data"),
                bar(source="Synthetic"),
                bar(detail={"is_synthetic": True}),
                bar(origin="independent/fixture-source"),
                bar(
                    kind="execution",
                    record=dict(
                        available_at=at("13:00"), day=FIRST, symbol="AAA", verified_ref="fixture", slot=0
                    ),
                ),
                bar(kind="news", record=dict(available_at=at("13:00"), fixture=True)),
                bar(kind="news", record=dict(available_at=at("13:00"), citations=[dict(mode="fixture")])),
            ):
                delivery.write_bytes(canonical(original))
                with self.subTest(mode=mode, kind=original["kind"]), self.assertRaisesRegex(
                    ValueError, "MIXED_DATA"
                ):
                    f.load(delivery, received=at("14:00"))
                self.assertIsNone(f.price("AAA", FIRST, at("14:00")))
                self.assertEqual(book.verify()["inputs"], 0)
                self.assertEqual(book.verify()["imports"], 0)
        from trading_system.runtime.integrity import require_environment

        require_environment(
            {"title": "Synthetic materials measured in testing", "fixture": False}, "local"
        )

    def test_no_structured_test_source_can_be_removed_by_reader_projection(self):
        from trading_system.runtime.research_sources import _reader_card
        from trading_system.runtime.integrity import require_environment

        item = dict(
            importMethod="authorized_apple_news_desktop",
            publisher="Reuters",
            id="placeholder",
            originalTitle="公司测试新工具和中文模拟数据",
            capturedAt=at("11:00"),
            isTest=False,
        )
        self.assertEqual(_reader_card(item)["title"], item["originalTitle"])
        for flag in (
            {"method": "fixture"},
            {"method": "synthetic"},
            {"isTest": True},
            {"isFixture": True},
            {"source": "合成数据"},
            {"provider": "模拟数据"},
            {"importMethod": "test"},
            {"meta": {"isTestData": True}},
            {"meta": {"sourceRef": "测试样本"}},
        ):
            with self.subTest(field=flag):
                if "importMethod" in flag:
                    self.assertIsNone(_reader_card(dict(item, **flag)))
                else:
                    with self.assertRaisesRegex(ValueError, "MIXED_DATA"):
                        _reader_card(dict(item, **flag))
                for mode in ("local", "replay"):
                    with self.assertRaisesRegex(ValueError, "MIXED_DATA"):
                        require_environment(dict(kind="news", record=dict(item, **flag)), mode)

    def test_wrong_identifier_and_future_adjustment_cannot_enter(self):
        for change in (
            dict(instrument_id="BBB"),
            dict(currency="GBP"),
            dict(session_date=LAST),
            dict(corporate_action_as_of=at("13:01")),
            dict(adjustment_as_of=at("13:01")),
            dict(price_basis="raw"),
            dict(upstream_at=at("12:59"), adjustment_available_at=at("13:00")),
        ):
            for kind in ("daily", "minute", "pre"):
                with self.subTest(change=change, kind=kind), self.assertRaisesRegex(
                    ValueError, "PRICE_IDENTITY"
                ):
                    validate_bar(bar(kind=kind, **change))
        self.assertEqual(validate_bar(bar(corporate_action_as_of=at("13:00"))), ("AAA", ""))

    def test_daily_and_event_labels_need_the_issued_identity(self):
        book = self.journal("fixture")
        feed = Feed(book)
        engine = Engine(book, FIRST, LAST)
        original = bar(fixture=True)
        issue = dict(day=FIRST, symbol="AAA", issued=True, price_scope=price_scope(original))
        book.once("issue", at("09:00"), lambda: book.send("daily", FIRST, issue))
        for i, change in enumerate(
            (
                dict(source="changed"),
                dict(instrument_id="BBB"),
                dict(currency="EUR"),
                dict(venue_scope="alternate"),
                dict(adjustment_version="v2"),
                dict(corporate_action_as_of=at("13:01")),
            )
        ):
            wrong = dict(original, **change)
            self.assertFalse(outcomes._adjusted(original, wrong))
            with patch.object(feed, "price", return_value=wrong):
                book.once(
                    "audit" + str(i),
                    at("13:01"),
                    lambda: self.assertEqual(
                        outcomes.settle_daily(book, feed, engine.dates, at("13:01")), 0
                    ),
                )
        feed.put(original)
        book.once(
            "audit-pass",
            at("13:02"),
            lambda: self.assertEqual(outcomes.settle_daily(book, feed, engine.dates, at("13:02")), 1),
        )

    def test_wrong_instrument_in_pending_window_cannot_create_return(self):
        book = self.journal("fixture")
        book.select(at("00:00"), **SETTINGS)
        engine = Engine(book, FIRST, LAST)
        fill(engine, n=8)
        engine.run(through=at("09:32:08"))
        key = FIRST + "/0"
        self.assertIsNotNone(book.read("slot", key)["prediction"]["mean_bps"])
        get = engine.feed.price
        mature = at("09:38:08")
        for i, changes in enumerate(
            (
                dict(instrument_id="OTHER"),
                dict(source="other"),
                dict(currency="EUR"),
                dict(adjustment="adjusted"),
                dict(venue_scope="changed"),
                dict(corporate_action_as_of=at("10:00")),
            )
        ):

            def changed(*args, **kwargs):
                r = get(*args, **kwargs)
                return dict(r, **changes) if instant(r["end"]) == instant(at("09:35")) else r

            with patch.object(engine.feed, "price", side_effect=changed):
                book.once(
                    "changed" + str(i),
                    mature,
                    lambda: self.assertEqual(outcomes.settle_minutes(book, engine.feed, mature), 0),
                )
        book.once(
            "correct",
            mature,
            lambda: self.assertEqual(outcomes.settle_minutes(book, engine.feed, mature), 1),
        )

    def test_seal_rejects_new_work_and_detects_old_append(self):
        day = "2026-11-28"
        params = dict(home=self.root, run="closed")
        workspace.replay(
            **params, settings=SETTINGS, start=day, end=day, as_of=et(LAST, "17:00").isoformat()
        )
        book = self.journal("replay", "replays/closed")
        before = book.verify()
        when = et(day, "11:00").isoformat()
        with self.assertRaisesRegex(ValueError, "REPLAY_SEALED"):
            book.select(when, **dict(SETTINGS, symbol="ZZZ"))
        self.assertEqual(book.verify(), before)
        workspace.read_report(**params)
        # Simulate a valid old journal transaction appended *after* its terminal seal.
        db = book.conn
        db.execute("BEGIN IMMEDIATE")
        boundary = seals.begin(db)
        db.execute("INSERT INTO jobs VALUES (?,?)", ("extra", when))
        seals.commit(db, boundary)
        db.commit()
        for operation in (
            book.verify,
            lambda: workspace.read_report(**params),
            lambda: workspace.read_report(self.root),
            lambda: workspace.replay(**params, resume=True),
        ):
            with self.assertRaisesRegex(ValueError, "TERMINAL"):
                operation()

    def test_inclusive_ten_second_boundary_and_finish(self):
        for extra, expected in ((1999999, True), (2000000, True), (2000001, False)):
            book = self.journal("local", "timing" + str(extra))
            book.select(at("00:00"), **SETTINGS)
            engine = Engine(book, FIRST, LAST, clock=lambda: when)
            job = next(t for t in engine.tasks(FIRST, SETTINGS) if t.name == "slot")
            when = job.when + timedelta(microseconds=extra)
            engine.execute(job)
            self.assertEqual(book.read("slot", FIRST + "/0") is not None, expected)
            self.assertEqual(book.read("task", job.key)["status"] == "MISSED", not expected)

    def test_halt_survives_correction_and_freezes_past_labels_until_verified_resume(self):
        import test_research_runtime as lab
        from trading_system.runtime import restrictions

        book = self.journal("fixture")
        book.select(at("00:00"), **SETTINGS)
        engine = Engine(book, FIRST, LAST)
        fill(engine, n=22)

        def receive(*items):
            for row in items:
                engine.feed.put(
                    dict(kind="news", available_at=row["available_at"], record=row, fixture=True)
                )

        a = lab.article(
            published_at=at("09:02"),
            first_seen_at=at("09:03"),
            body_seen_at=at("09:04"),
            first_knowable_at=at("09:05"),
            available_at=at("09:06"),
            symbols=["AAA"],
        )
        hold = dict(
            kind="listing",
            by="author",
            status_ref=lab.ref(a),
            article_refs=[lab.ref(a)],
            symbol="AAA",
            status="halted",
            available_at=at("09:32:30"),
        )
        amended = dict(
            a,
            revision=2,
            updated_at=at("09:35:00"),
            body_seen_at=at("09:35:01"),
            body_sha256=lab.ref("correction"),
            first_knowable_at=at("09:35:03"),
            available_at=at("09:35:04"),
        )
        resume = dict(
            hold,
            status_ref=lab.ref(amended),
            article_refs=[lab.ref(amended)],
            exchange="NYSE",
            status="active",
            instrument="common",
            valid_until=at("15:00"),
            available_at=at("09:39"),
        )
        receive(*lab.checked(a), *lab.checked(hold), amended)
        engine.run(through=at("09:38:08"))
        old = book.read("slot", FIRST + "/0")
        self.assertIsNotNone(old["prediction"]["mean_bps"])
        state = desk.project(book, at=at("09:38:08"))
        self.assertIsNone(state["card"])
        self.assertFalse(state["activated"])
        self.assertIn("INACTIVE_TARGET", state["day_gaps"])
        for i in (1, 2, 3):
            self.assertIn(
                "INACTIVE_TARGET", book.read("slot", FIRST + "/" + str(i))["prediction"]["gaps"]
            )
        self.assertTrue(restrictions.blocked(engine.feed, SETTINGS, at("09:38:08")))
        self.assertFalse(list(book.rows("slot", at("09:38:08"), labeled=True)))
        self.assertTrue(desk.project(book, at=at("09:38:08"), slot=0)["activated"])
        receive(lab.checked(amended, when=at("09:38:10"))[1], *lab.checked(resume))
        engine.run(through=at("09:50:08"))
        self.assertFalse(restrictions.blocked(engine.feed, SETTINGS, at("09:42")))
        self.assertIsNone(book.read("slot", FIRST + "/4")["prediction"]["mean_bps"])
        recovered = book.read("slot", FIRST + "/5")
        self.assertIsNotNone(recovered["prediction"]["mean_bps"], recovered["prediction"]["gaps"])
        self.assertGreater(recovered["features"]["quality"]["restart_minute"], 0)
        self.assertEqual(book.read("slot", FIRST + "/0"), old)
        labels = {key for key, _, _ in book.rows("slot", at("09:50:08"), labeled=True)}
        self.assertNotIn(FIRST + "/0", labels)
        self.assertIn(FIRST + "/5", labels)
        book.once(
            "daily-block",
            at("13:05"),
            lambda: self.assertEqual(
                outcomes.settle_daily(book, engine.feed, engine.dates, at("13:05")), 0
            ),
        )

    def test_qa20_eligibility_must_survive_compute_through_actual_issue(self):
        import test_research_runtime as lab

        for i, expiry in enumerate(("09:32:07", "09:32:08.5", "09:32:09.9", "09:32:10.1")):
            book = self.journal("fixture", "boundary" + str(i))
            book.select(at("00:00"), **SETTINGS)
            engine = Engine(book, FIRST, LAST)
            fill(engine, n=8)
            article = lab.article(
                published_at=at("09:02"),
                first_seen_at=at("09:03"),
                body_seen_at=at("09:04"),
                first_knowable_at=at("09:05"),
                available_at=at("09:06"),
                symbols=["AAA"],
            )
            listing = dict(
                kind="listing",
                by="author",
                status_ref=lab.ref(article),
                article_refs=[lab.ref(article)],
                symbol="AAA",
                status="active",
                exchange="NYSE",
                instrument="common",
                valid_until=at(expiry),
                available_at=at("09:20"),
            )
            for row in [*lab.checked(article), *lab.checked(listing)]:
                engine.feed.put(
                    dict(kind="news", available_at=row["available_at"], record=row, fixture=True)
                )
            engine.run(through=at("09:30"))
            slot = next(t for t in engine.tasks(FIRST, SETTINGS) if t.name == "slot")
            times = iter([slot.when, slot.when + timedelta(seconds=1.9)])
            engine.clock = lambda: next(times)
            engine.execute(slot)
            rec = book.read("slot", FIRST + "/0")
            blocked = i < 3
            self.assertEqual("INACTIVE_TARGET" in rec["prediction"]["gaps"], blocked)
            self.assertEqual(rec["prediction"]["mean_bps"] is None, blocked)
            self.assertEqual(book.verify()["pending"], int(not blocked))
            if blocked:
                self.assertFalse((rec["frozen"] or {}).get("issued_at"))

    def test_transport_cannot_rewrite_frozen_assessment(self):
        import test_research_runtime as lab

        book = self.journal("fixture")
        feed = Feed(book)
        a, b = lab.article(), lab.article(lab.APPLE)
        initial = lab.checked(a) + lab.checked(b)
        for i, symbol in enumerate(lab.NAMES, 1):
            initial += lab.checked(lab.company([a, b], symbol=symbol, index=i))
        for r in initial:
            feed.put(dict(kind="news", available_at=r["available_at"], record=r, fixture=True))
        left = lab.clock("23:59")
        late = lab.clock("10:00", "2026-12-25")
        right = lab.clock("23:59", "2026-12-25")
        first = lab.run(feed.records("news", left))
        changed = lab.company([a, b], index=20, available_at=lab.clock("13:15"))
        for row in lab.checked(changed):
            feed.put(dict(kind="news", available_at=late, record=row, fixture=True))
        self.assertEqual(first, lab.run(feed.records("news", left)))
        now = lab.run(feed.records("news", right), previous=first, at=right)
        self.assertEqual(first["assessment_at"], now["assessment_at"])
        self.assertEqual(first["rank"], 6)
        self.assertEqual(now["rank"], first["rank"])
        self.assertEqual(now["score"], first["score"])
        prior = next(c for c in first["companies"] if c["symbol"] == "UNIT")
        current = next(c for c in now["companies"] if c["symbol"] == "UNIT")
        self.assertEqual(current["score_version"], prior["score_version"])
        self.assertEqual(instant(current["as_of"]), instant(late))
        self.assertEqual(current["source_version"], lab.ref(changed))
        self.assertEqual(lab.run(feed.records("news", right), at=right)["rank"], 1)

    def test_envelope_preserves_inner_article_identity_and_does_not_extend_major_window(self):
        import test_research_runtime as lab
        from trading_system.runtime.research_evidence import register
        from trading_system.runtime.signal_kernel import major_event

        a = lab.article()
        original = lab.checked(a)
        receipt = lab.clock("13:20")
        late = [dict(kind="news", record=r, available_at=receipt) for r in original]
        now = lab.clock("13:21")
        e = register(late, at=now, start=instant(lab.clock("12:00")))[1]
        self.assertEqual(e[lab.ref(a)]["reviewed_at"], receipt)
        old = register(late + original, at=now, start=instant(lab.clock("12:00")))[1]
        self.assertEqual(old[lab.ref(a)]["reviewed_at"], a["available_at"])
        self.assertFalse(
            major_event(
                dict(major=True, assessed_at=a["available_at"], available_at=receipt, intensity=1),
                instant(now),
            )
        )
        feed = Feed(self.journal("fixture", "study"))
        feed.put(
            dict(
                kind="learning",
                record=dict(verified_at=a["available_at"]),
                available_at=receipt,
                fixture=True,
            )
        )
        self.assertEqual(feed.records("learning", lab.clock("13:19")), [])
        self.assertEqual(instant(feed.records("learning", now)[0]["verified_at"]), instant(receipt))

    def test_issue_visibility_expiring_cost_and_late_compute(self):
        from test_signal_review import example
        from trading_system.runtime.signal_kernel import verified
        from trading_system.fills import _first_pair

        for extra in (1_900_000, 2_000_000, 2_000_001):
            book = self.journal("fixture", "case" + str(extra))
            book.select(at("00:00"), **SETTINGS)
            engine = Engine(book, FIRST, LAST)
            job = next(t for t in engine.tasks(FIRST, SETTINGS) if t.name == "slot")
            start, finish = job.when, job.when + timedelta(microseconds=extra)
            ex = example(FIRST, engine.dates[FIRST], 0)["row"]["execution"]
            for q in (*ex["samples"], *ex["costs"]):
                q["instrument_id"] = "AAA"
            original = engine.feed.put

            def cost(row, *args, **kwargs):
                if (
                    row["kind"] == "minute"
                    and row["symbol"] == "AAA"
                    and instant(row["end"]) == et(FIRST, "09:32")
                ):
                    row.update(
                        spread_bps=0.1,
                        cost_evidence=dict(
                            source="unit",
                            instrument_id="AAA",
                            verified_ref="fixture",
                            slot=0,
                            slot_end=row["end"],
                            available_at=row["available_at"],
                            effective_at=row["end"],
                            valid_until=(start + timedelta(seconds=0.5)).isoformat(),
                            costs=ex["costs"],
                            samples=ex["samples"],
                        ),
                    )
                return original(row, *args, **kwargs)

            with patch.object(engine.feed, "put", side_effect=cost):
                fill(engine, n=8)
            engine.run(through=at("09:30"))
            ticks = iter((start, finish))
            engine.clock = lambda: next(ticks)
            engine.execute(job)
            self.assertIsNone(book.latest("slot", start.isoformat()))
            rec = book.latest("slot", finish.isoformat())
            p = rec["prediction"]
            self.assertEqual(rec["at"], finish.isoformat())
            self.assertEqual(rec["input_cutoff"], start.isoformat())
            if extra > 2000000:
                self.assertIn("LATE_COMPUTE", p["gaps"])
                self.assertIsNone(p["mean_bps"])
                continue
            self.assertTrue(verified(p))
            self.assertEqual(p["issued_at"], finish.isoformat())
            self.assertEqual(rec["frozen"]["issued_at"], p["issued_at"])
            self.assertTrue(rec["features"]["quality"]["cost_expired"])
            self.assertIsNone(p["cost_bps"])
            self.assertEqual(p["direction"], "NONE")
            for entry in (start + timedelta(seconds=1), finish):
                pair, _ = _first_pair(
                    [entry, entry + timedelta(minutes=6)], instant(p["issued_at"]), et(FIRST, "13:00")
                )
                self.assertIsNone(pair)

    def test_recovery_uses_incident_part_and_requires_an_independent_receipt(self):
        import os
        from trading_system.runtime import guard
        from trading_system.core import digest

        book = self.journal("local")
        feed = Feed(book)
        book.once(
            "trigger",
            at("10:00"),
            lambda: guard.trip(book, at("10:00"), "PART2", "AAA", ["SYMBOL_STALE"]),
        )
        key = guard.outstanding(book, at("10:00"), "AAA", "PART2")[0][0]
        note = dict(
            symbol="AAA",
            purpose="recovery",
            scope="AAA",
            incident=key,
            available_at=at("10:01"),
            mode="local",
            day=FIRST,
            cause_resolved=True,
            health_ref="health",
            review_ref="review",
        )
        folder = self.root / "reviews"
        folder.mkdir(mode=0o700)

        def accept(row):
            feed.put(dict(kind="review_receipt", record=row, available_at=at("10:01")))
            ident = digest(canonical(row))
            path = folder / (ident + ".json")
            path.write_bytes(
                canonical(
                    dict(
                        review_ref=row["review_ref"],
                        decision="approved",
                        reviewer="independent_qa",
                        purpose="recovery",
                        receipt=ident,
                        incident=key,
                        reviewed_at=at("10:02"),
                    )
                )
            )
            path.chmod(0o600)
            os.utime(path, (instant(at("10:02")).timestamp(),) * 2)

        def restore(t):
            return guard.recover(book, feed, t, SETTINGS["symbol"])

        accept(dict(note, part="PART1", review_ref="conflicting"))
        book.once("wrong", at("10:03"), lambda: self.assertEqual(restore(at("10:03")), []))
        accept(note)
        book.once("reviewed", at("10:04"), lambda: self.assertEqual(restore(at("10:04")), []))
        self.assertEqual(guard.status(book, feed, at("10:04"), "AAA")[0][0]["progress"]["stage"], "MU")
        self.assertEqual(len(guard.outstanding(book, at("10:04"), "AAA", "PART2")), 1)
        self.assertEqual(len(guard.outstanding(book, at("10:03"), "AAA", "PART2")), 1)

    def test_bad_volume_is_rejected_in_isolation(self):
        book = self.journal("fixture")
        feed = Feed(book)
        inbox = self.root / "inbox"
        inbox.mkdir(mode=0o700)
        for n, v in enumerate((10**310, 2)):
            (inbox / (str(n) + ".jsonl")).write_bytes(canonical(bar(fixture=True, volume=v)))
        with patch.object(workspace, "stamp", return_value=at("14:00")):
            received = workspace.inbox(feed, self.root)
            self.assertEqual(workspace.inbox(feed, self.root), [])
        self.assertEqual([r["status"] for r in received], ["rejected", "received"])
        self.assertEqual(book.verify()["inputs"], 1)
        self.assertEqual(feed.price("AAA", FIRST, at("14:00"))["volume"], 2)
