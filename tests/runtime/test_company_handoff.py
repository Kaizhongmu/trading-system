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


def populate(
    engine, *, missing=False, amplitude=False, neutral=False, valid_until=None, include_event=True
):
    a, b = lab.article(), lab.article(lab.APPLE)
    data = lab.checked(a) + lab.checked(b)
    for j, symbol in enumerate(lab.NAMES, 1):
        if missing and j == 6:
            continue
        job = lab.company([a, b], symbol=symbol, index=j)
        if valid_until:
            job["valid_until"] = valid_until
        if j == 1:
            job["basis"]["barrier"].update(
                stage="multiple_customers_and_advantage",
                customers=["example1", "example2"],
                advantage="test",
            )
        data += lab.checked(job)
    event = lab.event([a])
    if neutral:
        for vote in event["ballots"]:
            vote["direction"] = 0.05
    if include_event:
        data += lab.checked(event)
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
    add_history(engine)
    engine.b.select(lab.clock("14:00"), **old)
    service.preview(engine, old, lab.clock("14:01"))


def alerted_packet(p, report):
    """Five separately reviewed messages, including the obsolete plan reviewed last."""

    def send(kind, when, **fields):
        batch = report("agent3")
        batch["event"] = []
        batch[kind] = [dict(sources=[0], symbol="UNIT", **fields)]
        return p.send("agent3", batch, when=when)

    measure = dict(
        category="test",
        unit="unit",
        observed_on=lab.DAY,
        purpose="measurement",
        scope="security",
        sector=None,
        subsector=None,
        period=None,
        metric_type=None,
    )
    readings = [
        send("indicator", "13:20", **measure, metric=metric, value=value)
        for metric, value in [("demand", 6), ("capacity", 15)]
    ]
    macro = dict(type="macro", scheduled_day=day, major=True, transmission=None, schedule_ref="A")
    stale = send("upcoming", "13:20", **macro, cancelled=False)
    remove = send("upcoming", "13:21", **macro, cancelled=True)
    keep = send(
        "upcoming", "13:21", **dict(macro, type="expiry", major=False, schedule_ref="B"), cancelled=False
    )
    todo = readings + [keep, remove]
    packets = {k: p.row(k, "13:22")["packet"] for k in todo + [stale]}
    for k in todo:
        p.review(packets[k], "13:23")
    for k in todo:
        assert p.row(k, "13:24")["status"] == "delivered"
    p.review(packets[stale], "13:25")
    assert p.row(stale, "13:26")["status"] == "delivered"


def from_reviewed_index(
    root, *, conflict=False, late_profile=False, halted=False, comparisons=False, alerts=False
):
    """Supply public headlines, then independent offline originals and fixture reviews."""
    from test_briefs import Packets, report, write
    from test_search_index import reply
    from trading_system.runtime import search_index

    p = Packets()
    p.root = root
    p.b = Book(root / "fixture", "fixture")
    p.b.select(lab.clock("13:00"), **old)
    engine = Engine(p.b, first, day)
    p.f = engine.feed
    try:
        pairs = {}
        for s in lab.NAMES:
            hits = [
                dict(title="Earnings release " + s, url="https://" + host + "/" + s)
                for host in ("example.org", "independent.net")
            ]
            part = reply(when="13:02", details=hits)
            part["started_at"] = lab.clock("13:01")
            part["request"]["system2_search_query"][0]["domains"] = ["example.org", "independent.net"]
            file = write(
                root / (s + search_index.SUFFIX),
                dict(schema="web-search/1", engine="Web Search", replies=[part], fixture=True),
            )
            got = search_index.receive(p.f, file, clock=lambda: lab.clock("13:03"))
            assert got["rows"] == 2
            batch = p.b.read(search_index.TOPIC, got["batch"])
            p.articles = [x["lead"] for x in batch["topics"][0]["links"]]
            pairs[s] = p.articles
            for i in range(2):
                p.material(i, "13:05", body=s + " " + str(i))
        p.articles = pairs["UNIT"]
        trend = p.send("agent1", when="13:06")
        if late_profile:
            blank = report("agent2")
            blank["company"][0].update(quarters=[], basis=[], name="Synthetic firm UNIT")
            incomplete = p.send("agent2", blank, when="13:06")
        p.review(p.row(trend, "13:07")["packet"], "13:08")
        assert p.row(trend, "13:09")["status"] == "delivered"
        if late_profile:
            original = p.row(incomplete, "13:09")
            assert original["status"] == "awaiting_review"
        service.preview(engine, old, lab.clock("13:09"))
        seed = engine.previous_research(old, lab.clock("13:09"), preview=True)
        assert seed["score"] is None and seed["evidence_count"] == 2
        pending = []
        for i, s in enumerate(lab.NAMES, 1):
            p.articles = pairs[s]
            body = report("agent2")
            for read in body["readings"]:
                read["symbols"] = [s]
            row = body["company"][0]
            row["name"] = "Synthetic firm " + s
            row["symbol"] = s
            if s == "UNIT":
                if halted:
                    row["status"] = "halted"
                row["basis"][0].update(
                    stage="multiple_customers_and_advantage",
                    customers=["test A", "test B"],
                    advantage="advantage",
                )
            for item in row["quarters"]:
                item.update(revenue=str(100 + 10 * i), operating_income=str(2 * i))
            if comparisons:
                empty = dict(
                    source=1,
                    kind="third_party",
                    text="Synthetic market observation",
                    plan=None,
                    quarter_end=None,
                    ps=None,
                    pe=None,
                    peg=None,
                    impact_rank=None,
                    distribution=[],
                    average_target=None,
                    estimate=None,
                    expected=None,
                    actual=None,
                    unit=None,
                )
                row["claims"] = [
                    dict(
                        empty,
                        field="analyst",
                        distribution=[dict(rating="positive", count=5), dict(rating="neutral", count=3)],
                        average_target=None if i == 1 else 18.7,
                        unit="USD",
                        as_of=lab.DAY,
                        valuation_basis=None,
                    ),
                    dict(
                        empty,
                        field="valuation",
                        ps=2 + i,
                        pe=10 + i,
                        peg=1 + i / 10,
                        as_of=lab.DAY,
                        valuation_basis="TTM / EPS growth 3Y",
                    ),
                    dict(empty, field="holdings_13f", quarter_end="2026-09-30", kind="fact"),
                ]
            if alerts and s == "UNIT":
                row["invalidations"] = [
                    dict(
                        metric=m,
                        unit="unit",
                        condition="quarterly risk",
                        op="lt",
                        threshold=8,
                        horizon=2,
                        source=0,
                    )
                    for m in ("demand", "capacity", "supply", "inventory")
                ]
            pending.append(p.send("agent2", body, when="13:10"))
        p.articles = pairs["UNIT"]
        event = p.send("agent3", when="13:10")
        for key in pending + [event]:
            p.review(p.row(key, "13:11")["packet"], "13:12")
        for key in pending:
            assert p.row(key, "13:13")["status"] == "delivered"
        poll = p.row(event, "13:13")["poll"]
        for i in (1, 2, 3):
            p.vote(poll, i, intensity=i / 5 if conflict else 0.3 + 0.08 * i)
        second = p.row(event, "13:15")
        assert second["stage"] == "poll"
        p.review(second["packet"], "13:16")
        assert p.row(event, "13:17")["status"] == "delivered"
        if late_profile:
            assert original["packet"] == p.row(incomplete, "13:17")["packet"]
            p.review(original["packet"], "13:18")
            assert p.row(incomplete, "13:19")["status"] == "delivered"
        if alerts:
            alerted_packet(p, report)
            notice = lab.article(article_id="third", body_sha256=lab.ref("third"))
            withdrawn = dict(
                notice,
                revision=2,
                updated_at=lab.clock("13:36"),
                body_seen_at=lab.clock("13:37"),
                first_knowable_at=lab.clock("13:38"),
                available_at=lab.clock("13:39"),
                body_sha256=lab.ref("revoked"),
            )
            item = dict(
                kind="indicator",
                by="author",
                article_refs=[lab.ref(notice)],
                symbol="UNIT",
                metric="inventory",
                category="test",
                observed_on=lab.DAY,
                unit="unit",
                value=66,
                available_at=lab.clock("13:34"),
            )
            opposite = dict(item, metric="demand", value=12)
            news_in(
                engine,
                lab.checked(notice) + lab.checked(item) + lab.checked(opposite) + lab.checked(withdrawn),
            )
        add_history(engine)
        service.preview(engine, old, lab.clock("14:01"))
        return engine
    except BaseException:
        p.b.close()
        raise


def add_history(engine):
    with engine.b.transaction():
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


def prepared(root, *, missing=False, amplitude=False, neutral=False, valid_until=None):
    b = Book(root / "fixture", "fixture")
    e = Engine(b, first, day)
    populate(e, missing=missing, amplitude=amplitude, neutral=neutral, valid_until=valid_until)
    return e


def scheduled(e, settings):
    service.preview(e, settings, lab.clock("17:01"))
    preview = desk.project(e.b, at=lab.clock("17:02"))
    e.run(through=et(day, "09:38:08").isoformat())
    return preview


def add_closes(e, available=None, *, session=day, offset=0):
    b = e.b
    with b.transaction():
        for j, symbol in enumerate(("UNIT", "MKT", "SECT", *lab.NAMES[1:])):
            p = 110 + j + offset * 0.2
            e.feed.put(
                dict(
                    kind="daily",
                    fixture=True,
                    day=session,
                    symbol=symbol,
                    open=p,
                    close=p + 0.9 - 0.1 * j,
                    high=p + 1.2,
                    low=p - 0.2,
                    volume=1480,
                    source="fixture",
                    available_at=available or et(session, "16:00:10").isoformat(),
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


def weekend_peer(root):
    e = prepared(root, missing=True)
    try:
        e.run(through=et(first, "23:59:45").isoformat())
    finally:
        e.b.close()
    e = Engine(Book(root / "fixture", "fixture"), first, day)
    try:
        firm = lab.company([lab.article(), lab.article(lab.APPLE)], symbol=lab.NAMES[-1], index=6)
        with e.b.transaction():
            for record in lab.checked(firm, when=lab.clock("17:18", "2026-12-26")):
                e.feed.put(
                    dict(fixture=True, kind="news", available_at=record["available_at"], record=record)
                )
        e.run(through=et(day, "09:38:08").isoformat())
        return e
    except BaseException:
        e.b.close()
        raise


def news_in(e, rows):
    with e.b.transaction():
        for item in rows:
            e.feed.put(dict(fixture=True, kind="news", available_at=item["available_at"], record=item))


def listing_cycle(root, *, target="UNIT", resume=False, broken=False):
    """An old issuer profile receives approval after a different, newer halt."""
    e = Engine(Book(root / "fixture", "fixture"), first, day)
    a, b = lab.article(), lab.article(lab.APPLE)
    rows = lab.checked(a) + lab.checked(b)
    for i, s in enumerate(lab.NAMES, 1):
        rows += lab.checked(
            lab.company([a, b], symbol=s, index=i), when=lab.clock("15:47" if s == target else "13:13")
        )
    notice = lab.article(
        source_url="https://example.invalid/halt",
        locator="halt",
        article_id="halt",
        title="Synthetic halt",
        body_sha256=lab.ref("halt"),
        published_at=lab.clock("15:00"),
        first_seen_at=lab.clock("15:01"),
        body_seen_at=lab.clock("15:02"),
        first_knowable_at=lab.clock("15:03"),
        available_at=lab.clock("15:04"),
        symbols=[target],
    )
    hold = dict(
        kind="listing",
        symbol=target,
        article_refs=[lab.ref(notice)],
        status_ref=lab.ref(notice),
        status="halted",
        by="author",
        available_at=lab.clock("15:05"),
    )
    amended = dict(
        notice,
        revision=2,
        title="Synthetic correction",
        updated_at=lab.clock("15:50"),
        body_seen_at=lab.clock("15:51"),
        first_knowable_at=lab.clock("15:52"),
        available_at=lab.clock("15:53"),
        body_sha256=lab.ref("amendment"),
    )
    rows += lab.checked(notice) + lab.checked(hold)
    if broken:
        missing = dict(amended, revision=3)
        rows += lab.checked(missing) if target == "UNIT" else [missing]
    else:
        rows += lab.checked(amended)
    if resume:
        if broken:
            amended = lab.article(
                source_url="https://example.invalid/release",
                locator="release",
                article_id="release",
                title="Synthetic release",
                body_sha256=lab.ref("resumed"),
                published_at=lab.clock("16:00"),
                first_seen_at=lab.clock("16:01"),
                body_seen_at=lab.clock("16:02"),
                first_knowable_at=lab.clock("16:03"),
                available_at=lab.clock("16:04"),
                symbols=[target],
            )
            rows += lab.checked(amended)
        release = dict(
            hold,
            status="active",
            exchange="NYSE",
            instrument="common",
            valid_until=lab.clock("14:00", "2027-01-03"),
            article_refs=[lab.ref(amended)],
            status_ref=lab.ref(amended),
            available_at=lab.clock("16:10"),
        )
        rows += lab.checked(release, when=lab.clock("16:11"))
    try:
        news_in(e, rows)
        add_history(e)
        e.b.select(lab.clock("14:00"), **old)
        for minute in ("15:46", "15:48", "16:10", "16:11"):
            service.preview(e, old, lab.clock(minute))
        e.run(through=et(day, "09:38:08").isoformat())
        return e
    except BaseException:
        e.b.close()
        raise


class Rank(TestCase):
    def test_trigger_and_cancel_reach_review_and_prior_with_legacy_restart(self):
        from trading_system.runtime import briefs

        with TemporaryDirectory() as folder:
            root = Path(folder)
            e = from_reviewed_index(root, alerts=True)
            end = et(day, "09:38:08").isoformat()
            try:
                rows = e.feed.records("news", lab.clock("14:01"))
                legacy = [
                    {k: v for k, v in t.items() if k not in ("statement_at", "packet_at")} for t in rows
                ]
                patched = briefs.legacy_statement_receipts(e.b, legacy, lab.clock("14:01"))
                self.assertEqual(len(patched), 9)
                self.assertEqual([patched.get(lab.ref(t), t) for t in legacy], rows)
                e.run(through=end)
                d = desk.project(e.b, at=end)
                c = d["card"]
                r = d["research"]
                self.assertEqual(
                    [x["state"] for x in r["schedule_decisions"]], ["cancelled", "scheduled"]
                )
                self.assertEqual(c["event_flags"], ["earnings", "expiry", "news"])
                self.assertEqual(c["research_version"], r["version"])
                review = e.b.latest("agent3_review", end)
                (t,) = (x for x in review["review"]["tasks"] if x["reason"] == "REASSESS")
                self.assertEqual(
                    (t["owner"], t["scope"], t["check"]["value"]), ("Agent2", "UNIT/demand", 6)
                )
                records = next(
                    row["invalidation"] for row in r["observations"] if row["symbol"] == "UNIT"
                )
                self.assertEqual(
                    [x["state"] for x in records], ["triggered", "clear", "unknown", "unknown"]
                )
                self.assertTrue(records[-1]["withdrawn"])
                self.assertEqual(instant(records[-1]["withdrawn_at"]), instant(lab.clock("13:39")))
                self.assertIsNone(records[-1]["value"])
                self.assertEqual(records[-1]["evidence_refs"], [])
                self.assertEqual(records[0], t["check"])
                self.assertEqual(instant(records[0]["source_available_at"]), instant(lab.clock("13:24")))
                self.assertEqual(instant(records[0]["available_at"]), instant(lab.clock("13:39")))
                point = result.project(e.b, end, symbol="UNIT", day=day, slot=0)
                self.assertEqual((point["status"], point["card_version"]), ("mature", c["version"]))
                self.assertEqual(point["basis"]["company"]["score"], 3.15)
                e.b.verify()
            finally:
                e.b.close()
            b = Book(root / "fixture", "fixture", readonly=True)
            try:
                self.assertEqual(desk.project(b, at=end)["research"], r)
                self.assertEqual(result.project(b, end, symbol="UNIT", day=day, slot=0), point)
            finally:
                b.close()

    def test_partial_analyst_keeps_score_and_equivalent_dated_peers_reach_mature_slot(self):
        with TemporaryDirectory() as folder:
            e = from_reviewed_index(Path(folder), comparisons=True)
            end = et(day, "09:38:08").isoformat()
            try:
                e.run(through=end)
                point = result.project(e.b, end, symbol="UNIT", day=day, slot=0)
                d = desk.project(e.b, at=end)
                panel = d["research"]
                company = next(r for r in panel["companies"] if r["symbol"] == "UNIT")
                self.assertEqual(len(company["detail"]["quarters"]), 4)
                self.assertEqual((panel["score"], panel["rank"]), (3.15, 6))
                self.assertIn("analyst.average_target", company["gaps"])
                self.assertNotIn("analyst.distribution", company["gaps"])
                (rating,) = company["detail"]["claims"]["analyst"]
                self.assertEqual(rating["distribution"], {"positive": 5, "neutral": 3})
                self.assertIsNone(rating["average_target"])
                by_key = {x["metric"]: x for x in panel["comparisons"]["UNIT"]}
                self.assertEqual(set(by_key), {"rule40", "ps", "pe", "peg"})
                self.assertEqual((by_key["ps"]["median"], by_key["ps"]["difference"]), (6, -3))
                self.assertEqual(len(by_key["pe"]["peers"]), 5)
                self.assertEqual(point["status"], "mature")
                self.assertEqual(point["basis"]["company"]["score"], 3.15)
                self.assertEqual(d["card"]["version"], point["card_version"])
                e.b.verify()
            finally:
                e.b.close()

    def test_old_empty_packet_approved_after_accepted_financials(self):
        from trading_system.runtime import briefs, restrictions

        for halted in (False, True):
            with self.subTest(halted=halted), TemporaryDirectory() as folder:
                root = Path(folder)
                e = from_reviewed_index(root, late_profile=True, halted=halted)
                end = et(day, "09:38:08").isoformat()
                try:
                    rows = e.feed.records("news", lab.clock("14:01"))
                    legacy = [
                        {k: v for k, v in r.items() if k not in ("statement_at", "packet_at")}
                        for r in rows
                    ]
                    receipts = briefs.legacy_statement_receipts(e.b, legacy, lab.clock("14:01"))
                    self.assertEqual(len(receipts), 7)
                    self.assertEqual([receipts.get(lab.ref(r), r) for r in legacy], rows)
                    self.assertEqual(
                        briefs.legacy_statement_receipts(e.b, legacy, lab.clock("13:05")), {}
                    )
                    for when in ("13:13", "13:19", "14:01"):
                        out = lab.run(rows, at=lab.clock(when))
                        firm = next(r for r in out["companies"] if r["symbol"] == "UNIT")
                        self.assertEqual(firm["status"], "halted" if halted else "active")
                        self.assertEqual(firm["status_declared_at"], lab.clock("13:10"))
                        self.assertEqual(firm["status_at"], lab.clock("13:13"))
                        self.assertEqual(len(firm["detail"]["quarters"]), 4)
                        self.assertEqual(
                            (out["score"], out["rank"]), (None, None) if halted else (3.15, 6)
                        )
                    e.run(through=end)
                    point = result.project(e.b, end, symbol="UNIT", day=day, slot=0)
                    d = desk.project(e.b, at=end)
                    if halted:
                        self.assertEqual(point["status"], "stopped")
                        self.assertIn(
                            (instant(lab.clock("13:13")), None),
                            restrictions.intervals(e.feed, "UNIT", end),
                        )
                        self.assertIsNone(d["card"])
                    else:
                        self.assertEqual(point["status"], "mature")
                        self.assertEqual(point["basis"]["company"]["score"], 3.15)
                        self.assertEqual(d["card"]["version"], point["card_version"])
                    e.b.verify()
                finally:
                    e.b.close()

    def test_broken_edition_chain_never_releases_a_prior_interruption(self):
        from trading_system.runtime.restrictions import intervals

        for target in ("UNIT", lab.NAMES[-1]):
            for release in (False, True):
                with self.subTest(symbol=target, resume=release), TemporaryDirectory() as folder:
                    e = listing_cycle(Path(folder), target=target, resume=release, broken=True)
                    end = et(day, "09:38:08").isoformat()
                    try:
                        before = desk.project(e.b, at=lab.clock("16:10"))["research"]
                        firm = next(r for r in before["companies"] if r["symbol"] == target)
                        self.assertEqual(firm["status"], "halted")
                        self.assertEqual(firm["status_at"], lab.clock("15:05"))
                        self.assertTrue(firm["awaiting_resumption"])
                        self.assertEqual(before["quality"]["errors"]["ARTICLE_CHAIN_INVALID"], 1)
                        self.assertIsNone(before["rank"])
                        self.assertIn(
                            (
                                instant(lab.clock("15:05")),
                                instant(lab.clock("16:11")) if release else None,
                            ),
                            intervals(e.feed, target, end),
                        )
                        point = result.project(e.b, end, symbol="UNIT", day=day, slot=0)
                        self.assertEqual(point["status"], "mature" if release else "stopped")
                        if release:
                            self.assertEqual(point["basis"]["company"]["score"], 2.9)
                        else:
                            self.assertIsNone(desk.project(e.b, at=end)["card"])
                        e.b.verify()
                    finally:
                        e.b.close()

    def test_status_only_profile_then_saturday_first_financials_survive_restart(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            a, b = lab.article(), lab.article(lab.APPLE)
            e = Engine(Book(root / "fixture", "fixture"), first, day)
            friday = et(first, "23:59:45").isoformat()
            end = et(day, "09:38:08").isoformat()
            try:
                news_in(
                    e,
                    lab.checked(a)
                    + lab.checked(b)
                    + lab.checked(lab.company([a, b], basis={}, quarters=[])),
                )
                add_history(e)
                e.b.select(lab.clock("14:00"), **old)
                e.run(through=friday)
                initial = desk.project(e.b, at=friday)["research"]
                self.assertIsNone(initial["score"])
                e.b.verify()
            finally:
                e.b.close()
            e = Engine(Book(root / "fixture", "fixture"), first, day)
            try:
                for j, sym in enumerate(lab.NAMES, 1):
                    co = lab.company(
                        [a, b], symbol=sym, index=j, available_at=lab.clock("17:10", "2026-12-26")
                    )
                    news_in(e, lab.checked(co, when=lab.clock("17:18", "2026-12-26")))
                e.run(through=end)
                active = desk.project(e.b, at=end)
                research = active["research"]
                self.assertEqual((research["score"], research["rank"]), (2.9, 6))
                self.assertEqual(research["score_at"], lab.clock("23:59", "2026-12-27"))
                self.assertEqual(sum(c["rank"] is not None for c in research["companies"]), 6)
                outcome = result.project(e.b, end, symbol="UNIT", day=day, slot=0)
                self.assertEqual(outcome["status"], "mature")
                self.assertEqual(outcome["card_version"], active["card"]["version"])
                self.assertEqual(outcome["basis"]["company"]["score"], 2.9)
                self.assertIsNone(outcome["basis"]["coefficient_inputs"]["score"])
                self.assertEqual(outcome["basis"]["coefficient_inputs"]["multiplier"], 1.0)
                self.assertEqual(desk.project(e.b, at=friday)["research"], initial)
                e.b.verify()
            finally:
                e.b.close()

    def test_late_old_profile_and_revised_halt_only_release_on_new_approved_status(self):
        from trading_system.runtime.restrictions import intervals

        for symbol in (lab.NAMES[0], lab.NAMES[-1]):
            for resume in (False, True):
                with self.subTest(symbol=symbol, resume=resume), TemporaryDirectory() as folder:
                    root = Path(folder)
                    e = listing_cycle(root, target=symbol, resume=resume)
                    end = et(day, "09:38:08").isoformat()
                    try:
                        for t in ("15:46", "15:48", "16:10", "16:11"):
                            page = desk.project(e.b, at=lab.clock(t))["research"]
                            company = next(c for c in page["companies"] if c["symbol"] == symbol)
                            restored = resume and t == "16:11"
                            self.assertEqual(company["status"], "active" if restored else "halted")
                            self.assertEqual(
                                company["status_at"], lab.clock("16:11" if restored else "15:05")
                            )
                            self.assertEqual(
                                company.get("awaiting_resumption", False), not restored and t >= "16:10"
                            )
                            self.assertEqual(page["rank"], 6 if restored else None)
                        self.assertIn(
                            (
                                instant(lab.clock("15:05")),
                                instant(lab.clock("16:11")) if resume else None,
                            ),
                            intervals(e.feed, symbol, end),
                        )
                        current = desk.project(e.b, at=end)
                        slot = result.project(e.b, end, symbol="UNIT", day=day, slot=0)
                        if resume:
                            self.assertEqual(slot["status"], "mature")
                            self.assertEqual(slot["card_version"], current["card"]["version"])
                            self.assertEqual(slot["basis"]["company"]["score"], 2.9)
                            self.assertEqual(slot["basis"]["coefficient_inputs"]["multiplier"], 0.99)
                        else:
                            self.assertIsNone(current["card"])
                            self.assertEqual(slot["status"], "stopped")
                        e.b.verify()
                    finally:
                        e.b.close()
                    b = Book(root / "fixture", "fixture")
                    try:
                        self.assertEqual(result.project(b, end, symbol="UNIT", day=day, slot=0), slot)
                    finally:
                        b.close()

    def test_midcycle_first_score_enters_the_card_without_retrofitting_the_baseline(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            at = et(day, "09:38:08").isoformat()
            b = weekend_peer(root).b
            try:
                friday = desk.project(b, at=et(first, "23:59:45").isoformat())["research"]
                self.assertIsNone(friday["score"])
                self.assertIsNone(friday["rank"])
                active = desk.project(b, at=at)
                page = active["research"]
                self.assertEqual((page["score"], page["rank"]), (3.15, 6))
                self.assertEqual(page["score_at"], lab.clock("23:59", "2026-12-27"))
                self.assertEqual(page["assessment_at"], friday["assessment_at"])
                self.assertEqual(page["next_assessment_at"], friday["next_assessment_at"])
                first_slot = result.project(b, at, symbol="UNIT", day=day, slot=0)
                self.assertEqual(first_slot["status"], "mature")
                self.assertEqual(first_slot["card_version"], active["card"]["version"])
                basis = first_slot["basis"]
                self.assertEqual(basis["company"]["first_assessed_at"], friday["assessment_at"])
                self.assertEqual(basis["company"]["assessed_at"], page["score_at"])
                self.assertEqual(basis["company"]["score"], page["score"])
                self.assertEqual(basis["company"]["version"], active["card"]["research_version"])
                self.assertIsNone(basis["fitted_company"]["score"])
                self.assertIsNone(basis["coefficient_inputs"]["score"])
                self.assertEqual(basis["coefficient_inputs"]["multiplier"], 1.0)
                b.verify()
            finally:
                b.close()
            b = Book(root / "fixture", "fixture")
            try:
                self.assertEqual(result.project(b, at, symbol="UNIT", day=day, slot=0), first_slot)
            finally:
                b.close()

    def test_reviewed_event_survives_refresh_then_flows_to_card_slot_and_label(self):
        for conflict in (True, False):
            with self.subTest(conflict=conflict), TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                e = from_reviewed_index(root, conflict=conflict)
                b = e.b
                try:
                    start = desk.project(b, at=lab.clock("14:02"))["research"]
                    self.assertEqual((len(start["trends"]), start["rank"], start["score"]), (1, 6, 3.15))
                    (entry,) = start["event_status"]["rows"]
                    self.assertTrue(entry["changed"])
                    self.assertIsNone(entry["receipt"])
                    service.preview(e, old, lab.clock("14:03"))
                    second = desk.project(b, at=lab.clock("14:04"))["research"]
                    self.assertEqual(second["event_delta"], [])
                    self.assertEqual(second["event_status"]["rows"], [dict(entry, changed=False)])
                    b.select(lab.clock("17:00"), **new)
                    scheduled(e, new)
                    at = et(day, "09:38:08").isoformat()
                    d = desk.project(b, at=at)
                    self.assertEqual(d["research"]["rank"], 1)
                    (item,) = d["research"]["event_status"]["rows"]
                    self.assertEqual(item["version"], entry["version"])
                    out = result.project(b, at, symbol="UNIT", day=day, slot=0)
                    self.assertEqual(out["basis"]["coefficient_inputs"]["multiplier"], 1.2)
                    point = out["points"][0]
                    actual = 10000 * log((110 + 0.03 * 7) / (110 + 0.03))
                    self.assertAlmostEqual(
                        point["model"]["error_bps"], actual - point["model"]["mean_bps"]
                    )
                    self.assertEqual(item["status"], "withheld" if conflict else "eligible")
                    if conflict:
                        self.assertIsNone(item["receipt"])
                        self.assertEqual(item["exclusions"], ["intensity"])
                        self.assertEqual(out["basis"]["events"], [])
                        self.assertFalse(list(b.rows("event", at)))
                    else:
                        receipt = item["receipt"]
                        self.assertEqual(receipt["card"], out["card_version"])
                        self.assertEqual(receipt["input"], out["basis"]["events"][0]["version"])
                        self.assertEqual(b.read("event", receipt["input"])["version"], entry["version"])
                        self.assertEqual(receipt["effect"]["mode"], "NO_COLD_AMPLITUDE")
                        self.assertIsNone(receipt["effect"]["id"])
                        self.assertEqual(len(list(b.rows("event", at))), 1)
                    add_closes(e)
                    close = et(day, "16:01:10").isoformat()
                    e.run(through=close)
                    date = result.project(b, close, symbol="UNIT", day=day)
                    self.assertEqual(date["status"], "mature")
                    self.assertEqual(len(date["event_results"]), int(not conflict))
                    if not conflict:
                        self.assertEqual(date["event_results"][0]["status"], "mature")
                    totals = b.verify()
                finally:
                    b.close()
                restored = Book(root / "fixture", "fixture", readonly=True)
                try:
                    self.assertEqual(restored.verify(), totals)
                    self.assertEqual(
                        desk.project(restored, at=at)["research"]["event_status"]["rows"], [item]
                    )
                    self.assertEqual(result.project(restored, close, symbol="UNIT", day=day), date)
                finally:
                    restored.close()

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

    def test_neutral_event_matures_on_six_trading_dates_without_a_direction_increment(self):
        end = "2027-01-12"
        with TemporaryDirectory() as folder:
            e = prepared(
                Path(folder).resolve(),
                amplitude=True,
                neutral=True,
                valid_until=lab.clock("14:00", "2027-01-18"),
            )
            b = e.b
            try:
                b.select(lab.clock("17:00"), **new)
                initial = scheduled(e, new)
                self.assertEqual(initial["research"]["events"][0]["direction"], 0.05)
                e = Engine(b, first, end)
                dates = [d for d, s in e.dates.items() if day <= d <= end and s["open_at"]]
                for i, d in enumerate(dates):
                    add_closes(e, session=d, offset=i)
                before = et(day, "09:38:08").isoformat()
                early = result.project(b, before, symbol="UNIT", day=day)
                ref = early["card_version"]
                self.assertEqual(early["basis"]["events"], [])
                self.assertEqual(early["basis"]["tracked_events"][0]["direction_group"], "neutral")
                self.assertTrue(
                    all(x["status"] == "pending" and "id_bps" not in x for x in early["event_windows"])
                )
                e.run(through=et(end, "16:01:00").isoformat())
                report = result.project(b, et(end, "16:01:01").isoformat(), symbol="UNIT", day=day)
                self.assertEqual(ref, report["card_version"])
                self.assertEqual(report["basis"], early["basis"])
                self.assertEqual(result.project(b, before, symbol="UNIT", day=day), early)
                stages = report["event_windows"]
                self.assertEqual([x["k"] for x in stages], [0, 1, 2, 3, 5, 10])
                self.assertEqual(
                    [x["day"] for x in stages],
                    ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-05", "2027-01-12"],
                )
                for x in stages:
                    self.assertEqual(x["status"], "mature", x)
                    baseline = 110 + x["k"] * 0.2
                    changes = [log((baseline + j + 0.9 - 0.1 * j) / (baseline + j)) for j in range(3)]
                    y = 10000 * (
                        changes[0] - x["market_beta"] * changes[1] - x["sector_beta"] * changes[2]
                    )
                    self.assertAlmostEqual(x["id_bps"], y)
                    self.assertGreaterEqual(instant(x["label_at"]), instant(x["input_cutoff"]))
                midday = et("2027-01-05", "12:00").isoformat()
                earlier = result.project(b, midday, symbol="UNIT", day=day, slot=0)
                self.assertEqual(
                    [x["status"] for x in earlier["event_windows"]], ["mature"] * 4 + ["pending"] * 2
                )
                self.assertEqual(len(list(b.rows("event_origin", midday))), 1)
                self.assertEqual(len(list(b.rows("event_window", midday, labeled=True))), 5)
                check = desk.project(b, at=midday, day=day)["research"]["event_tracking"]
                self.assertEqual([x["status"] for x in check["windows"]], ["mature"] + ["pending"] * 5)
                b.verify()
            finally:
                b.close()

    def test_expiry_blocks_future_labels_and_a_newly_selected_symbol_gets_existing_event(self):
        from trading_system.runtime import outcomes

        with TemporaryDirectory() as folder:
            e = prepared(Path(folder).resolve(), neutral=True)
            b = e.b
            try:
                at = lab.clock("14:02")
                original = desk.project(b, at=at)["research"]["events"]
                self.assertEqual(len(original), 1)
                alternate = selection("OTHERA", "MKT", "SECT")
                b.once(
                    "other-list",
                    at,
                    lambda: outcomes.register_events(b, e.feed, alternate, e.dates, original, at),
                )
                self.assertEqual(len(list(b.rows("event", at))), 1)
                self.assertEqual(len(list(b.rows("event_origin", at))), 0)
                b.select(lab.clock("17:00"), **new)
                scheduled(e, new)
                later = "2027-01-12"
                dates = [d for d, s in e.dates.items() if day <= d <= later and s["open_at"]]
                for i, d in enumerate(dates):
                    add_closes(e, session=d, offset=i)
                now = et(later, "16:01").isoformat()
                b.once("outcomes", now, lambda: e.settle(now))
                entry = result.project(b, now, symbol="UNIT", day=day)
                self.assertEqual(len(list(b.rows("event", now))), 1)
                self.assertEqual(len(list(b.rows("event_origin", now))), 1)
                self.assertEqual(len(list(b.rows("event_window", now))), 11)
                self.assertEqual(len(list(b.rows("event_window", now, labeled=True))), 4)
                for point in entry["event_windows"]:
                    if point["k"] <= 3:
                        self.assertEqual(point["status"], "mature")
                    else:
                        self.assertEqual(point["reason"], "EVENT_INTERRUPTED")
                        self.assertNotIn("id_bps", point)
                b.verify()
            finally:
                b.close()
