"""Use the same book, review, ranking, training and engine as the app, in fixture mode."""
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import timedelta
from trading_system.runtime import desk, service, result
from unittest import TestCase
from math import log
from trading_system.runtime.engine import Engine
from trading_system.runtime.book import Book, selection
from trading_system.runtime.clock import et
from trading_system.core import instant
from trading_system.slots import MINUTE

if __package__:
    from . import test_research_runtime as lab
else:
    import test_research_runtime as lab
day = lab.TARGET
first = "2026-12-25"
old = lab.SETTINGS
new = selection(
    "UNIT",
    "MKT",
    "SECT",
    old["peers"],
    category="test",
    weights={k: 100 if k == "barrier" else 0 for k in old["weights"]},
)


def populate(engine, *, missing=False, amplitude=False):
    a, b = lab.article(), lab.article(lab.APPLE)
    data = lab.checked(a) + lab.checked(b)
    for j, symbol in enumerate(lab.NAMES, 1):
        if missing and j == 6:
            continue
        job = lab.company([a, b], symbol=symbol, index=j)
        if j == 1:
            job["basis"]["barrier"].update(
                stage="multiple_customers_and_advantage",
                customers=["example1", "example2"],
                advantage="test",
            )
        data += lab.checked(job)
    data += lab.checked(lab.event([a]))
    if amplitude:
        data += lab.checked(
            dict(
                kind="event_prior",
                type="earnings",
                direction_group="positive",
                unit="log_bps",
                by="author",
                article_refs=[lab.ref(a)],
                approved=True,
                approval_ref="reviewed/anonymous",
                approved_at=lab.clock("15:00"),
                valid_until=lab.clock("15:00", day),
                surprise="no_baseline",
                available_at=lab.clock("15:01"),
                on_bps=-2,
                id_bps=6,
            )
        )
    with engine.b.transaction():
        for item in data:
            engine.feed.put(
                dict(fixture=True, kind="news", available_at=item["available_at"], record=item)
            )
        for d, market in list(lab.market().items())[-85:]:
            for name, quote in market.items():
                engine.feed.put(dict(kind="daily", fixture=True, day=d, symbol=name, **quote))
        start = instant(engine.dates[day]["open_at"])
        for i in range(10):
            t = start + i * MINUTE
            for j, name in enumerate(("UNIT", "MKT", "SECT")):
                p = 110 + j + i * 0.03
                engine.feed.put(
                    dict(
                        kind="minute",
                        fixture=True,
                        day=day,
                        symbol=name,
                        start=t.isoformat(),
                        end=(t + MINUTE).isoformat(),
                        source="fixture",
                        available_at=(t + MINUTE + timedelta(seconds=2)).isoformat(),
                        open=p - 0.01,
                        close=p,
                        low=p - 0.02,
                        high=p + 0.03,
                        volume=102 + i,
                        vwap=p,
                        spread_bps=1.0,
                        slippage_bps=0.5,
                    )
                )
    engine.b.select(lab.clock("14:00"), **old)
    service.preview(engine, old, lab.clock("14:01"))


def prepared(root, *, missing=False, amplitude=False):
    b = Book(root / "fixture", "fixture")
    e = Engine(b, first, day)
    populate(e, missing=missing, amplitude=amplitude)
    return e


def scheduled(e, settings):
    service.preview(e, settings, lab.clock("17:01"))
    preview = desk.project(e.b, at=lab.clock("17:02"))
    e.run(through=et(day, "09:38:08").isoformat())
    return preview


def add_closes(e, available=None):
    b = e.b
    with b.transaction():
        for j, symbol in enumerate(("UNIT", "MKT", "SECT", *lab.NAMES[1:])):
            p = 110 + j
            e.feed.put(
                dict(
                    kind="daily",
                    fixture=True,
                    day=day,
                    symbol=symbol,
                    open=p,
                    close=p + 0.9 - 0.1 * j,
                    high=p + 1.2,
                    low=p - 0.2,
                    volume=1480,
                    source="fixture",
                    available_at=available or et(day, "16:00:10").isoformat(),
                    adjustment="adjusted",
                    adjustment_version="fixture",
                )
            )


def close_and_settle(e, settings, *, delayed):
    add_closes(e)
    if delayed:
        task = next(t for t in e.tasks(day, settings) if t.name == "prepare" and t.part == "v1")
        e.clock = lambda: task.when + timedelta(milliseconds=398)
    else:
        task = next(t for t in e.tasks(day, settings) if t.name == "review")
    e.execute(task)
    return e.clock() if delayed else task.when


class Rank(TestCase):
    def test_saved_weight_changes_rank_and_precision_then_the_same_prior_reaches_minutes(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            e = prepared(root)
            b = e.b
            try:
                old_view = desk.project(b, at=lab.clock("14:02"))["research"]
                target = next(x for x in old_view["companies"] if x["symbol"] == "UNIT")
                self.assertEqual((target["rank"], target["total"]), (6, 3.15))
                b.select(lab.clock("17:00"), **new)
                preview = scheduled(e, new)["research"]
                first = preview["companies"][0]
                self.assertEqual((first["rank"], first["total"]), (1, 5.0))
                self.assertEqual(first["score_version"], target["score_version"])
                self.assertEqual(preview["rank"], 1)
                at = et(day, "09:38:08").isoformat()
                daily = result.project(b, at, symbol="UNIT", day=day)
                source = daily["basis"]
                self.assertEqual(source["company"]["score_version"], first["score_version"])
                self.assertEqual(source["company"]["rank"], 1)
                w = source["coefficient_inputs"]
                self.assertEqual((w["score"], w["multiplier"]), (5, 1.2))
                stats = source["precision"]["alpha_id_bps"]
                p = 1 / stats["prior_variance"]
                q = 1.2 / stats["data_variance"]
                estimate = (stats["local"] * q + stats["prior"] * p) / (p + q)
                self.assertAlmostEqual(estimate, daily["parameters"]["alpha_id_bps"]["estimate"])
                self.assertEqual(daily["downstream"]["count"], 4)
                self.assertEqual(len(source["events"]), 1)
                self.assertEqual(len(source["titles"]), 2)
                self.assertIsNone(source["events"][0]["id"])
                self.assertEqual(source["events"][0]["mode"], "NO_COLD_AMPLITUDE")
                for k in range(4):
                    snap = result.project(b, at, symbol="UNIT", day=day, slot=k)
                    self.assertEqual(snap["card_version"], daily["card_version"])
                    self.assertEqual(snap["basis"], source)
                    self.assertEqual(snap["status"], "pending" if k else "mature")
                    if not k:
                        self.assertAlmostEqual(
                            snap["points"][0]["actual_bps"], 10000 * log((110 + 0.03 * 7) / (110 + 0.03))
                        )
                saved = b.verify()
            finally:
                b.close()
            restored = Book(root / "fixture", "fixture")
            try:
                self.assertEqual(restored.verify(), saved)
                self.assertEqual(result.project(restored, at, symbol="UNIT", day=day), daily)
                # A later selection must never rewrite this card or score.
                restored.select(et(day, "10:01").isoformat(), **old)
                read = result.project(restored, et(day, "10:02").isoformat(), symbol="UNIT", day=day)
                self.assertEqual(read["basis"], source)
                record = restored.read("daily", day)
                cp = dict(record["checkpoint"], research="absent")
                with self.assertRaisesRegex(ValueError, "RESEARCH"):
                    result._base(restored, dict(record, checkpoint=cp), at)
            finally:
                restored.close()

    def test_missing_peer_is_neutral_and_never_promoted_using_zero_weight(self):
        with TemporaryDirectory() as folder:
            e = prepared(Path(folder).resolve(), missing=True)
            b = e.b
            try:
                b.select(lab.clock("17:00"), **new)
                preview = scheduled(e, new)["research"]
                self.assertIsNone(preview["rank"])
                daily = result.project(b, et(day, "09:38:08").isoformat(), symbol="UNIT", day=day)
                source = daily["basis"]
                self.assertIsNone(source["company"]["score"])
                self.assertEqual(set(source["company"]["missing_fields"]), {"growth", "profitability"})
                self.assertEqual(source["coefficient_inputs"]["multiplier"], 1)
                self.assertIsNone(source["coefficient_inputs"]["score"])
            finally:
                b.close()

    def test_event_prior_residual_and_late_night_registration_are_separate(self):
        with TemporaryDirectory() as folder:
            e = prepared(Path(folder).resolve(), amplitude=True)
            b = e.b
            try:
                b.select(lab.clock("17:00"), **new)
                scheduled(e, new)
                query = dict(symbol="UNIT", day=day)
                early = result.project(b, et(day, "09:38:08").isoformat(), **query)
                (event,) = early["basis"]["events"]
                self.assertEqual(event["mode"], "DECAY")
                self.assertAlmostEqual(event["on"], 0.3 * 0.5 * (-2))
                self.assertAlmostEqual(event["id"], 0.3 * 0.5 * 6)
                self.assertEqual(early["event_results"][0]["reason"], "BEFORE_CLOSE")
                self.assertNotIn("id_bps", early["event_results"][0])
                clock = close_and_settle(e, new, delayed=True)
                cutoff = et(day, "23:59")
                hidden = result.project(b, cutoff.isoformat(), **query)
                self.assertEqual(hidden["status"], "pending")
                self.assertEqual(hidden["event_results"][0]["reason"], "PENDING_EVENT_RECEIPT")
                report = result.project(b, clock.isoformat(), **query)
                self.assertEqual(report["status"], "mature")
                self.assertEqual(report["basis"], early["basis"])
                self.assertEqual(report["card_version"], early["card_version"])
                self.assertEqual(instant(report["label_at"]), clock)
                self.assertEqual(instant(report["label_cutoff"]), cutoff)
                (label,) = report["event_results"]
                self.assertEqual(label["status"], "mature")
                self.assertEqual(instant(label["input_cutoff"]), cutoff)
                self.assertEqual(instant(label["label_at"]), clock)
                self.assertEqual(label["event_id"], event["event_id"])
                observed = 10000 * (
                    log(110.9 / 110)
                    - label["market_beta"] * log(111.8 / 111)
                    - label["sector_beta"] * log(112.7 / 112)
                )
                self.assertAlmostEqual(observed, label["id_bps"])
                self.assertEqual(
                    result.project(b, clock.isoformat(), slot=0, **query)["event_results"], [label]
                )
                self.assertEqual(result.project(b, et(day, "09:38:08").isoformat(), **query), early)
                self.assertEqual(len(list(b.rows("event_origin", clock.isoformat()))), 1)
                self.assertEqual(len(list(b.rows("event_window", clock.isoformat(), labeled=True))), 1)
                b.verify()
            finally:
                b.close()

    def test_late_review_then_restart_preserves_labels_and_prepare_cutoff(self):
        with TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            e = prepared(root, amplitude=True)
            b = e.b
            try:
                b.select(lab.clock("17:00"), **new)
                scheduled(e, new)
                task = next(t for t in e.tasks(day, new) if t.name == "prepare" and t.part == "v1")
                now = task.when + timedelta(milliseconds=398)
                e.clock = lambda: now
                close_and_settle(e, new, delayed=False)
                before = b.conn.execute("SELECT * FROM labels ORDER BY rowid").fetchall()
                self.assertEqual([r[0] for r in before], ["slot", "slot", "daily", "event_window"])
            finally:
                b.close()
            reopened = Book(root / "fixture", "fixture")
            try:
                e = Engine(reopened, first, day)
                e.clock = lambda: now + timedelta(milliseconds=100)
                self.assertTrue(e.execute(task))
                self.assertFalse(e.execute(task))
                self.assertEqual(reopened.read("checkpoint", task.key)["matured_errors"], 0)
                self.assertEqual(
                    reopened.read("task", task.key)["settled"],
                    dict(minutes=0, daily=0, events=dict(filled=0, gaps={})),
                )
                self.assertEqual(
                    reopened.conn.execute("SELECT * FROM labels ORDER BY rowid").fetchall(), before
                )
                self.assertEqual(reopened.verify()["labels"], 4)
                for topic in ("daily", "event_window"):
                    self.assertFalse(list(reopened.rows(topic, task.when.isoformat(), labeled=True)))
                    self.assertEqual(len(list(reopened.rows(topic, now.isoformat(), labeled=True))), 1)
                report = result.project(reopened, now.isoformat(), symbol="UNIT", day=day)
                self.assertEqual(report["event_results"][0]["status"], "mature")
                self.assertEqual(instant(report["label_at"]), now)
            finally:
                reopened.close()

    def test_legacy_delay_needs_correct_prepare_and_same_transaction(self):
        from unittest.mock import patch
        from trading_system.runtime import outcomes

        for separate in (False, True):
            with self.subTest(separate=separate), TemporaryDirectory() as folder:
                e = prepared(Path(folder).resolve(), amplitude=True)
                b = e.b
                try:
                    b.select(lab.clock("17:00"), **new)
                    scheduled(e, new)
                    deferred = []

                    def legacy(book, topic, key, data):
                        if separate and topic == "daily":
                            deferred.append((topic, key, data))
                        else:
                            book.label(topic, key, data)

                    with patch.object(outcomes, "_record", legacy):
                        at = close_and_settle(e, new, delayed=True)
                    if separate:
                        b.once("different", at.isoformat(), lambda: b.label(*deferred[0]))
                    cutoff = et(day, "23:59")
                    before = b.conn.execute("SELECT * FROM seals ORDER BY seq").fetchall()
                    for slot in (None, 0, 1):
                        kw = dict(symbol="UNIT", day=day, slot=slot)
                        earlier = result.project(b, (at - timedelta(microseconds=1)).isoformat(), **kw)
                        self.assertEqual(earlier["event_results"][0]["status"], "pending")
                        if separate and slot is None:
                            with self.assertRaisesRegex(ValueError, "LABEL_TIMESTAMP"):
                                result.project(b, at.isoformat(), **kw)
                            continue
                        value = result.project(b, at.isoformat(), **kw)
                        self.assertEqual(value["status"], "mature")
                        self.assertEqual(instant(value["event_results"][0]["label_at"]), at)
                        self.assertAlmostEqual(value["event_results"][0]["id_bps"], 23.7613985979)
                        if slot != 0:
                            self.assertEqual(instant(value["label_at"]), at)
                            self.assertEqual(instant(value["label_cutoff"]), cutoff)
                        if slot == 1:
                            self.assertAlmostEqual(
                                value["points"][0]["actual_bps"], 10000 * log(110.27 / 110.09)
                            )
                    self.assertEqual(
                        b.conn.execute("SELECT * FROM seals ORDER BY seq").fetchall(), before
                    )
                    b.verify()
                finally:
                    b.close()

    def test_legacy_v2_with_no_new_baseline_can_still_settle_previous_stock(self):
        from unittest.mock import patch
        from trading_system.runtime import outcomes

        with TemporaryDirectory() as folder:
            e = prepared(Path(folder).resolve(), amplitude=True)
            b = e.b
            try:
                b.select(lab.clock("17:00"), **new)
                scheduled(e, new)
                sunday, monday = "2027-01-03", "2027-01-04"
                e = Engine(b, first, monday)
                empty = selection("VOID", "MKT", "SECT")
                b.select(et(sunday, "23:57").isoformat(), **empty)
                v1 = next(t for t in e.tasks(sunday, empty) if t.name == "prepare" and t.part == "v1")
                v2 = next(t for t in e.tasks(monday, empty) if t.name == "prepare" and t.part == "v2")
                e.execute(v1)
                self.assertEqual(b.read("task", v1.key)["status"], "NO_PRIOR")
                add_closes(e, et(monday, "08:29").isoformat())
                now = v2.when + timedelta(milliseconds=398)
                e.clock = lambda: now
                with patch.object(outcomes, "_record", lambda book, *args: book.label(*args)):
                    e.execute(v2)
                self.assertEqual(b.read("task", v2.key)["status"], "NO_V1_BASELINE")
                self.assertIsNone(b.recorded("daily", day, v2.when.isoformat()))
                for k in (None, 0, 1):
                    r = result.project(b, now.isoformat(), symbol="UNIT", day=day, slot=k)
                    self.assertEqual(r["status"], "mature")
                    self.assertEqual(instant(r["event_results"][0]["label_at"]), now)
                self.assertIsNone(b.read("checkpoint", v2.key))
                b.verify()
            finally:
                b.close()

    def test_legacy_consumers_use_only_verified_labels_and_actual_clocks(self):
        from unittest.mock import patch
        from trading_system.runtime import outcomes, daily_shadow, metrics

        for separate in (False, True):
            with self.subTest(separate=separate), TemporaryDirectory() as folder:
                e = prepared(Path(folder).resolve(), amplitude=True)
                b = e.b
                try:
                    b.select(lab.clock("17:00"), **new)
                    scheduled(e, new)
                    delayed = []

                    def record(book, *args):
                        if separate:
                            delayed.append(args)
                        else:
                            book.label(*args)

                    with patch.object(outcomes, "_record", record):
                        at = close_and_settle(e, new, delayed=True)
                    if separate:
                        b.once("unrelated", at.isoformat(), lambda: [b.label(*r) for r in delayed])
                    ts = at.isoformat()
                    row = metrics.report(b, day, day, ts)["days"][0]
                    (history,) = result.navigation(b, ts)
                    slots = {x[0]: x[3] for x in history["slots"]}
                    self.assertIs(history["labeled"], None if separate else True)
                    self.assertIs(slots[1], None if separate else True)
                    self.assertIs(slots[0], True)
                    self.assertIs(slots[2], False)
                    seen = result.project(b, ts, symbol="UNIT", day=day, slot=0)
                    self.assertEqual(seen["status"], "mature")
                    (event,) = seen["event_results"]
                    if separate:
                        self.assertEqual(event["reason"], "LABEL_TIMESTAMP")
                        self.assertNotIn("id_bps", event)
                    else:
                        self.assertEqual(event["status"], "mature")
                    count = int(not separate)
                    self.assertEqual((row["checked"], row["issued"], row["labeled"]), (4, 4, 1 + count))
                    self.assertEqual(row["settled"], bool(count))
                    if separate:
                        with self.assertRaisesRegex(ValueError, "LABEL_TIMESTAMP"):
                            daily_shadow._label(b, day, ts)
                        self.assertEqual(row["reasons"]["LABEL_TIMESTAMP"], 1)
                    else:
                        self.assertEqual(instant(row["label_at"]), at)
                        self.assertEqual(instant(e._errors(new, ts)["id"][0]["available_at"]), at)
                        self.assertEqual(instant(e._samples(new, ts)[1]["matured_at"]), at)
                        self.assertEqual(instant(daily_shadow._label(b, day, ts)["available_at"]), at)
                    friday = "2027-01-08"
                    e = Engine(b, first, friday)
                    task = next(
                        t for t in e.tasks(friday, new) if t.name == "prepare" and t.part == "friday"
                    )
                    e.execute(task)
                    self.assertEqual(b.read("checkpoint", task.key)["matured_errors"], count)
                    self.assertEqual(b.read("training", task.key)["samples"], 1 + count)
                    self.assertEqual(b.read("fit_review", task.key)["n_labels"], count)
                    b.verify()
                finally:
                    b.close()
