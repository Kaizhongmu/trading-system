"""Private temporary arithmetic fixtures. Never read a real receipt or issue a card."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from trading_system.core import canonical, decode, digest, instant
from trading_system.events import ballot_subject, point_subject
from trading_system.health import Guard
from trading_system.intake import EvidenceIndex
from trading_system.part1 import Packet
from trading_system.runtime import approved_daily as approved
from trading_system.shadow_exchange import store_new


# Reuse the three independent M2 contract fixtures under ordinary runtime discovery.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "m2"))
try:
    import test_shadow_contract_qa as qa
    import test_shadow_to_slot_qa as slot
    import test_previous_admission_qa as events
    import test_reviewed_fit as fit
finally:
    sys.path.pop(0)


SCOPE = dict(symbol=qa.sy, target_session=qa.day["session_date"], at=qa.consumed)


def _latest_event(daily):
    """The same anonymous event, delivered with this batch's Agent 3 delta."""
    ref = "unit@1"
    event = dict(
        events.event,
        article_refs=[ref],
        primary_evidence_ref=ref,
        available_at=qa.freeze,
        effective_from=qa.freeze,
        reviewed_at=qa.freeze,
    )
    article = dict(
        article_id="unit",
        revision=1,
        title="t",
        translated_title=None,
        publisher="p",
        channel="c",
        source_url=None,
        source_record_ref="QA-only",
        credibility="official",
        published_at=event["first_published_at"],
        published_text=None,
        time_precision="exact",
        first_seen_at=event["first_known_at"],
        available_at=event["first_known_at"],
        domains=["g"],
        evidence_level="body",
        claim_type="fact",
        summary="unit",
        facts=["test-claim"],
        attributed_opinions=[],
        duplicate_of=None,
        admission="evidence",
        coverage="complete",
        missing_fields=[],
    )
    path = "records/" + ref + ".json"
    packet = qa.packet(
        "article", article, "skill1", "agent3", path, None, qa.asof, run=qa.batch.run_id, ver=ref
    )
    env = canonical(
        dict(
            decode(packet.envelope),
            message_type="news.article",
            as_of=qa.asof,
            message_id=qa.batch.run_id + "/" + ref,
            is_shadow=False,
        )
    )
    hashes = digest(env), digest(packet.raw)
    sources = dict(
        items=[(env, packet.raw, path)],
        cutoff=qa.asof,
        frozen_at=qa.freeze,
        verified_bodies={hashes[1]},
        conflicts=(),
        authorized_sources={("agent3", "p", "c", "QA-only", *hashes)},
    )
    index = EvidenceIndex(**sources)
    scan, _ = qa.fixture.empty_receipts(qa.row)["scans"]["p", "c"]
    scan = canonical(dict(decode(scan), article_refs=[ref]))
    coverage = qa.fixture.run_rows(
        qa.row,
        evidence=index,
        scans={("p", "c"): (scan, digest(scan))},
        registrations={"QA-only": [(ref, *hashes)]},
    )
    proof = dict(
        envelope_hash=hashes[0],
        snapshot_hash=hashes[1],
        claim_hash=qa.mid(["fact", "test-claim"]),
        observed_at=event["first_known_at"],
    )
    key = event["point_in_time_evidence_ref"]
    point = canonical(
        dict(
            point_in_time_evidence_ref=key,
            subject_digest=point_subject(event),
            sources={ref: proof},
            verified_at=qa.freeze,
        )
    )
    pending = dict(
        event, model_eligible=False, review_status="pending", review_ref=None, reviewed_at=None
    )
    health = dict(
        qa.quality,
        source_coverage=list(coverage.quality),
        mature_event_days=events.curve["mature_sessions"],
        h_state="POOLED",
    )
    md = qa.m1(health=health)
    md.update(
        events=qa.Snapshot("changes", canonical(dict(rows=[pending]))),
        coverage=coverage,
        articles=index,
        points={key: (point, digest(point))},
        empty_verified=False,
    )
    pins = md["pins"]
    pins[qa.batch, "news.event", "changes"] = digest(md["events"].raw)
    snapshots = [md[k] for k in ("page2", "events", "quality", "calendar")]
    companies = qa._company_roster(
        qa.batch, md["members"], md["company_snapshots"], {}, pins, [item.ref for item in snapshots]
    )
    pins[qa.batch, "reconciliation", "request"] = qa.mid(
        [
            md["members"],
            qa.counts,
            False,
            "request",
            md["windows"],
            qa.freeze,
            coverage.fingerprint,
            [(item.ref, digest(item.raw)) for item in snapshots],
            {key: digest(point)},
            {},
            companies,
        ]
    )
    src = qa.source()
    src["records"] = [dict(event=event, previous_admission_ref=None, response=events.curve)]
    args = qa.daily(src, md)
    args["ballot_reviews"] = {
        events.child: dict(
            verified_at=qa.freeze,
            ballots={
                k: dict(
                    judge_ref=k,
                    isolation_ref=k,
                    subject_digest=ballot_subject(event),
                    submitted_at=qa.freeze,
                    direction=-1,
                    intensity=1,
                )
                for k in event["blind_ballot_refs"]
            },
        )
    }
    h = dict(daily["handoff"], daily_args=args)
    inputs = qa.prepare(h, qa.replay_weekly_to_daily(**h))
    inputs["verified_refs"].add(events.curve["response_id"])
    return inputs, sources


def _material(event):
    if not event:
        return qa.a, qa.prepare(*qa.runwk()), None
    # Collect the admission fixture's setup arguments, then apply all the
    # original verifiers outside the fixture setup.
    with patch.object(events, "build_shadow_prior", lambda **kwargs: kwargs):
        daily = events.prior_from(events.event)
    weekly = dict(
        qa.a, responses=[events.curve], event_reviews={events.curve["response_id"]: events.review}
    )
    originals = None
    if event == "current":
        daily, originals = _latest_event(daily)
    return weekly, daily, originals


def _workbench(symbol, event):
    """Prepare a fresh, uppercase cohort to exercise the application's real selection rules."""
    names = (symbol, "BB", "CC")
    panel = fit.numerical_panel(names)
    material = deepcopy(qa.a)
    material["days"] = [
        replace(r, instrument_id=symbol, adjustment_version="a", currency="USD", venue_scope="v")
        for r in material["days"]
    ]
    rv = {k: material[k] for k in ("days", "har_args", "sessions")}
    audit = material["cohort_audit"]
    audit["weights"] = dict(zip(names, (0.4, 0.3, 0.3)))
    group = material["group"]
    group.update(fit.cohort_parameters(panel, weights=audit["weights"]))
    audit["reviewed_digest"] = fit.review_digest(
        group, panel=panel, weights=audit["weights"], segment="overnight", variance_ddof=1
    )
    baseline = fit.build_baseline(
        panel=panel,
        instrument_id=symbol,
        cohort_id="g1",
        baseline_id="b1",
        endogeneity_report_ref="check",
        change_report_ref="change",
        **rv,
    )["payload"]
    material.update(panel=panel, baseline=baseline, input_digest=fit.weekly_input_digest(**rv))
    segment = material["baseline_review"]
    segment["verified_refs"].update([baseline["fit_report_ref"], baseline["precision_audit_ref"]])
    segment["reviewed_digest"] = fit.segment_review_digest(
        baseline,
        panel=panel,
        as_of=panel.as_of,
        close_times={},
    )
    old_bar, old_m1 = qa._bar, qa.m1

    def current_bar(day):
        return dict(old_bar(day), adjustment_version="a", currency="USD", venue_scope="v")

    def roster(*, health=qa.quality):
        md = old_m1(health=health)
        pins = md["pins"] = {k: v for k, v in md["pins"].items() if k[1] != "news.company"}
        md["members"] = dict.fromkeys(names, "regular")
        md["company_snapshots"] = {}
        for name in names:
            snap = qa.Snapshot("company-" + name, canonical(dict(qa.company(name), symbol=name)))
            md["company_snapshots"][name] = snap
            pins[qa.batch, "news.company", snap.ref] = digest(snap.raw)
        md["page2"] = qa.Snapshot("page", canonical(dict(rows=[qa.obs(name, "g") for name in names])))
        pins[qa.batch, "news.observation", "page"] = digest(md["page2"].raw)
        snaps = [md[k] for k in ("page2", "events", "quality", "calendar")]
        companies = qa._company_roster(
            qa.batch, md["members"], md["company_snapshots"], {}, pins, [s.ref for s in snaps]
        )
        pins[qa.batch, "reconciliation", "request"] = qa.mid(
            [
                md["members"],
                qa.counts,
                True,
                "request",
                md["windows"],
                qa.freeze,
                qa.cov.fingerprint,
                [(s.ref, digest(s.raw)) for s in snaps],
                {},
                {},
                companies,
            ]
        )
        return md

    with patch.multiple(
        qa, sy=symbol, a=material, panel=panel, stock=baseline, _bar=current_bar, m1=roster
    ):
        if not event:
            return _material(False)
        parent, child = events.EventKey(symbol, "earnings", "token", "token").ids()
        record = dict(events.event, instrument_id=symbol, parent_event_id=parent, event_id=child)
        curve, review = events.curve_for(events.group)
        with patch.multiple(events, event=record, child=child, curve=curve, review=review):
            return _material(event)


def package(*, event=False, symbol=qa.sy):
    """Construct synthetic reviewed inputs, without writing to any application store."""
    weekly, daily, originals = _material(event) if symbol == qa.sy else _workbench(symbol, event)
    card = qa.build_shadow_prior(**daily)["prior_card"]
    route = ["qa3", "part2"]
    original = qa.packet(
        "prior",
        card,
        *route,
        "local:" + qa.mid(card),
        "review",
        qa.consumed,
        parents=("b",),
        run="day",
    )
    env = dict(
        decode(original.envelope),
        as_of=qa.asof,
        parent_run_id="weekly",
        valid_until=qa.day["close_at"],
        quality_ref="quality",
    )
    env["versions"]["model"] = "m"
    gates = ["quality", "review", qa.mid([route, env]), card["agent3_review_ref"]]
    inputs = dict(
        weekly=weekly,
        daily=daily,
        prior=Packet(canonical(env), original.raw),
        prior_route=route,
        gate_evidence=gates,
        received_at=qa.consumed,
        article_sources=originals,
    )
    if originals is not None:
        index = daily["handoff"]["daily_args"]["delivery_inputs"]["articles"]
        return deepcopy(inputs, {id(index): index})
    return deepcopy(inputs)


def _shift(session, minutes):
    stamp = instant(session["open_at"]) + timedelta(minutes=minutes)
    return dict(session, open_at=stamp.isoformat())


def _panel(feeds, ref, offset):
    before = [r for r in qa.days[:-1] if r["session_type"] == "regular"][-252:]
    dates = [_shift(row, offset) for row in before]
    return [
        slot.point(row, bucket, ref, feeds, i % 10) for bucket in range(13) for i, row in enumerate(dates)
    ]


@lru_cache(maxsize=4)
def _history_pins(feed_bytes, ref):
    feeds = decode(feed_bytes)
    return {str(n): qa.mid(_panel(feeds, ref, n)) for n in range(0, 30, 2)}


def _rising_pair(name, pair, index):
    # All three sources have the unchanged opening pair. Later equity, market,
    # and sector closes move by +10, -4, and +2 cents per minute respectively.
    step = {"equity": 10, "market": -4, "sector": 2}[name]
    for j, item in enumerate(pair):
        start = 10200 + (2 * (index - 1) + j) * step
        close = start + step
        bar = dict(
            decode(item["raw"].encode()),
            open=start / 100,
            close=close / 100,
            low=(min(start, close) - 1) / 100,
            high=(max(start, close) + 1) / 100,
            vwap=(start + close) / 200,
        )
        item.update(raw=canonical(bar).decode(), sha256=qa.mid(bar))


def _retime(index, signal, evaluation, review, session, clock, *, rising, spread=3):
    """One frozen model, continuous minute prefixes and slot-specific reference panels."""
    assert 0 <= index < 195
    bucket, offset = divmod(2 * index, 30)
    feeds = review["feeds"]
    key = "spread_bps"
    ref = slot.series_ref(signal.instrument_id, key, feeds)
    review["history"][key] = _history_pins(canonical(feeds), ref).copy()
    points = _panel(feeds, ref, offset)
    current = slot.point(_shift(session, offset), bucket, ref, feeds, spread)
    z = slot.normalize_seasonal(
        current,
        points,
        sessions=clock["sessions"],
        fit_at=review["fit_at"],
        series_ref=ref,
        binary=False,
    )["value"]
    end = current["slot_end"]
    minutes = {name: [] for name in feeds}
    for i in range(index + 1):
        for name, pair in slot.minutes(_shift(session, 2 * i), feeds).items():
            if rising and i:
                _rising_pair(name, pair, i)
            if name == "equity" and spread != 3:
                for point in pair:
                    bar = dict(decode(point["raw"].encode()), spread_bps=spread)
                    point.update(raw=canonical(bar).decode(), sha256=qa.mid(bar))
            minutes[name].extend(pair)
    delivery = dict(minutes=minutes, history={key: points})
    features = evaluation["features"]
    close = decode(minutes["equity"][-1]["raw"].encode())["close"]
    features.update(
        slot_end=end,
        last_bar_start=_shift(session, index * 2)["open_at"],
        last_bar_end=end,
        available_at=end,
        received_at=end,
        r_sofar_bps=slot.log_bps(100, close),
        market_snapshot_ref=qa.mid(minutes),
        transform_audit_ref=qa.mid(delivery),
    )
    (factor,) = features["factors"]
    factor.update(source_bar_end=end, effective_from=end)
    factor["value"].update(z=z, reference_ref=ref, raw=spread)
    refs = {
        slot.DECISION,
        "o",
        features["market_snapshot_ref"],
        features["transform_audit_ref"],
        ref,
    }
    health = {name: dict(end=end, available_at=end, status="READY") for name in feeds}
    evaluation.update(health=health, delivery=delivery, approved_refs=refs, at=end)
    return replace(signal, slot_end=end)


def _slot_inputs(daily, index=0, *, rising=False, spread=3):
    # Capture only the original arithmetic fixture's generated arguments. The
    # subjects of the tests are the real coordinator, Replay and Replay.evaluate.
    symbol = daily["prior"]["instrument_id"]
    with patch.object(slot, "Replay") as factory, patch.object(slot, "sy", symbol):
        slot.m3(daily["prior"])
        args = factory.call_args.kwargs
        (signal,) = factory.return_value.evaluate.call_args.args
        evaluation = factory.return_value.evaluate.call_args.kwargs
    prior, session, clock = (args.pop(k) for k in ("prior", "session", "clock"))
    review, gates = args["factor_review"], args["gate_evidence"]
    if symbol != qa.sy:
        review["feeds"]["market"]["instrument_id"] = "MB"
        review["feeds"]["sector"]["instrument_id"] = "SC"
        review["roster"] = {symbol: dict(market_index="MB", sector_index="SC", peers=["BB", "CC"])}
        gates[7] = qa.mid(review["roster"])
    signal = _retime(index, signal, evaluation, review, session, clock, rising=rising, spread=spread)
    review.update(prior_envelope=daily["prior_envelope"], prior_route=daily["prior_route"])
    gates[2] = qa.mid([review["prior_route"], review["prior_envelope"]])
    gates[-1] = qa.mid(review)
    args["verified_digest"] = qa.mid(
        [
            prior,
            session,
            args["model"],
            args["table"],
            args["as_of"],
            args["slot_minutes"],
            args["threshold"],
            gates,
            clock,
            review,
        ]
    )
    evaluation["receipt"] = qa.mid(
        [
            args["verified_digest"],
            vars(signal),
            evaluation["health"],
            evaluation["halted"],
            evaluation["warm"],
            evaluation["features"],
            evaluation["cost"],
            evaluation["cost_ref"],
            evaluation["bucket"],
            evaluation["flags"],
            sorted(evaluation["approved_refs"]),
            evaluation["at"],
            evaluation["delivery"],
        ]
    )
    return args, signal, evaluation


def part2_args(daily):
    """M3 fixture keyword arguments, excluding daily and the actual usage clock at."""
    return _slot_inputs(daily)[0]


def read(raw, **scope):
    return approved.verify(raw, digest(raw), **dict(SCOPE, **scope))


class Custody(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.args = package()
        cls.raw = approved.dump(**cls.args)
        cls.daily = read(cls.raw)
        cls.m3, cls.signal, cls.evaluation = _slot_inputs(cls.daily)

    def test_reload_and_one_real_replay_call(self):
        with TemporaryDirectory() as temp:
            path = Path(temp).resolve() / "fixture.json"
            pin = store_new(path, self.raw)
            daily = approved.load(path, pin, **SCOPE)
            self.assertEqual(daily, self.daily)
            self.assertEqual(decode(canonical(daily)), daily)
            self.assertEqual(daily["version"], "v1")
            self.assertEqual(
                daily["weekly_receipt"],
                self.args["daily"]["handoff"]["weekly_review"]["reviewed_digest"],
            )
            self.assertEqual(
                daily["sources"]["premarket"]["snapshot_ref"],
                daily["prior"]["premarket_snapshot_ref"],
            )
            self.assertFalse(daily["production"] or daily["published"])
            stock = self.args["weekly"]["baseline"]
            self.assertEqual(daily["weekly"]["cohort"], self.args["weekly"]["group"])
            self.assertEqual(daily["weekly"]["baseline"], stock)
            on = (stock["alpha_on_bps"]["estimate"] + stock["beta_market"]["estimate"]) / 2
            intraday = (stock["alpha_id_bps"]["estimate"] - 0.15 * on) / 2
            self.assertEqual(daily["prior"]["mu_on_bps"], on)
            self.assertEqual(daily["prior"]["mu_id_bps"], intraday)
            self.assertEqual(daily["prior"]["sigma_day_bps"], 4.5)
            engine = approved.part2(daily, **self.m3, at=self.evaluation["at"])
            self.assertEqual(engine.prior_id, daily["prior"]["prior_card_id"])
            self.assertEqual(engine.mu, intraday)
            outcome = engine.evaluate(self.signal, **dict(self.evaluation, guard=Guard({})))
            self.assertIsNotNone(outcome["diagnostic"])
            self.assertEqual(outcome["message"]["reason_codes"], ["OFFLINE_ONLY"])
            self.assertFalse(outcome["published"])
            path.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "PRIVATE_INPUT"):
                approved.load(path, pin, **SCOPE)
            alias = path.with_name("alias.json")
            alias.symlink_to(path)
            with self.assertRaisesRegex(ValueError, "DAILY_ARCHIVE_UNAVAILABLE"):
                approved.load(alias, pin, **SCOPE)

    def test_workbench_ticker_and_same_frozen_model_for_multiple_slots(self):
        from trading_system.runtime.book import Book, selection
        from trading_system.runtime.inputs import Feed

        if __package__:
            from . import approved_minute_fixture as fixture
        else:
            import approved_minute_fixture as fixture

        settings = selection("AA", "MB", "SC", ["BB", "CC"], category="g")
        raw = approved.dump(**package(symbol=settings["symbol"], event="current"))
        daily = read(raw, symbol=settings["symbol"])
        (record,) = daily["sources"]["records"]
        self.assertEqual(daily["prior"]["response_refs"], [record["response_id"]])
        bar = daily["sources"]["previous_close"]
        self.assertEqual(daily["sources"]["previous_close_digest"], qa.mid(bar))
        self.assertEqual(bar["source_ref"], daily["sources"]["previous_close_ref"])
        self.assertEqual(bar["close"], daily["prior"]["previous_close"])
        self.assertEqual((bar["instrument_id"], bar["session_date"]), ("AA", "2026-03-30"))
        self.assertEqual(
            (bar["price_basis"], bar["adjustment_version"], bar["venue_scope"], bar["currency"]),
            ("adjusted", "a", "v", "USD"),
        )
        from trading_system.runtime.integrity import require_environment

        with self.assertRaisesRegex(ValueError, "MIXED_DATA"):
            require_environment(dict(fixture=False, delivery=daily), "local")
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        root, pin = fixture.prepare(home, daily)
        day = daily["session"]["session_date"]
        self.assertEqual(
            decode((home / "minutes.json").read_bytes())[day],
            {"root": str(root), "approval_pin": pin},
        )
        book = Book(home / "fixture", "fixture")
        self.addCleanup(lambda: book.close())
        feed = Feed(book)
        guard, replay, first = Guard({}), None, None
        for index in (0, 1, 2, 3, 194):
            args, signal, evaluation = _slot_inputs(daily, index=index, rising=True)
            if replay is None:
                self.assertEqual(instant(signal.slot_end), instant("2026-03-31T09:32:00-04:00"))
                self.assertEqual(args["factor_review"]["roster"]["AA"]["peers"], settings["peers"])
                replay = approved.part2(daily, **args, at=args["as_of"])
                first = evaluation["delivery"]["minutes"]
                original, _, same = _slot_inputs(daily)
                self.assertEqual(original, args)
                self.assertEqual(same["receipt"], evaluation["receipt"])
            self.assertEqual(args["verified_digest"], replay.model_digest)
            if index < 4:
                reports = fixture.deliver(root, pin, feed, settings, evaluation)
                self.assertEqual([r["rows"] for r in reports], [3, 3])
                self.assertEqual(instant(reports[-1]["end"]), instant(signal.slot_end))
                self.assertEqual(
                    instant(signal.slot_end), instant(f"2026-03-31T09:{32+2*index}:00-04:00")
                )
                ledger = book.verify()
                self.assertEqual(
                    (ledger["inputs"], ledger["imports"]), (6 * (index + 1), 2 * (index + 1))
                )
                if index == 1:
                    book.close()
                    book = Book(home / "fixture", "fixture")
                    feed = Feed(book)
                self.assertEqual(fixture.deliver(root, pin, feed, settings, evaluation), [])
                self.assertEqual(book.verify(), ledger)
                prices = feed.minutes(settings, signal.slot_end, day, signal.slot_end)
                for lane, symbol in (("equity", "AA"), ("market", "MB"), ("sector", "SC")):
                    bars = evaluation["delivery"]["minutes"][lane]
                    self.assertEqual([r["bar_hash"] for r in prices[symbol]], [r["sha256"] for r in bars])
                    self.assertTrue(all(r["approval"] == pin and r["fixture"] for r in prices[symbol]))
                    step = {"AA": 10, "MB": -4, "SC": 2}[symbol]
                    self.assertEqual(prices[symbol][-1]["close"], (10200 + 2 * index * step) / 100)
            for name, bars in evaluation["delivery"]["minutes"].items():
                self.assertEqual(bars[:2], first[name])
                self.assertEqual(len(bars), 2 * (index + 1))
                self.assertEqual(
                    instant(decode(bars[-1]["raw"].encode())["received_at"]),
                    instant(signal.slot_end),
                )
            outcome = replay.evaluate(signal, **dict(evaluation, guard=guard))
            self.assertFalse(outcome["published"])
            if index == 194:
                self.assertIsNone(outcome["diagnostic"])
                self.assertEqual(outcome["message"]["reason_codes"], ["INCOMPLETE_HORIZON"])
            else:
                self.assertIsNotNone(outcome["diagnostic"])
                self.assertEqual(outcome["message"]["reason_codes"], ["OFFLINE_ONLY"])
                with self.assertRaisesRegex(ValueError, "SLOT_SCOPE_OR_REPLAY"):
                    replay.evaluate(signal, **dict(evaluation, guard=guard))
                if index == 3:
                    changed = deepcopy(evaluation)
                    changed["delivery"]["minutes"]["market"][0]["raw"] += " "
                    with self.assertRaisesRegex(ValueError, "FIXTURE_CHANGED"):
                        fixture.deliver(root, pin, feed, settings, changed)
                    self.assertEqual(book.verify(), ledger)

    def test_scope_and_unauthorized_bytes(self):
        with self.assertRaisesRegex(ValueError, "DAILY_ARCHIVE_PIN"):
            approved.verify(self.raw, None, **SCOPE)
        with self.assertRaisesRegex(ValueError, "DAILY_ARCHIVE_PIN"):
            approved.verify(self.raw + b" ", digest(self.raw), **SCOPE)
        for changes, error in (
            (dict(symbol="z"), "DAILY_SCOPE"),
            (dict(target_session="2026-03-30"), "DAILY_SCOPE"),
            (dict(at=qa.daily_time), "DAILY_NOT_AVAILABLE"),
            (dict(at=qa.day["close_at"]), "DAILY_EXPIRED"),
        ):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, error):
                read(self.raw, **changes)
        for obj in (dict(production=False, prior=self.daily["prior"]), self.daily["prior"]):
            with self.assertRaises(ValueError):
                read(canonical(obj))

    def test_weekly_and_matured_data_replayed_even_with_new_archive_pin(self):
        args = deepcopy(self.args)
        days = args["weekly"]["days"]
        days[0] = replace(days[0], bps2=days[0].bps2 + 1)
        with self.assertRaisesRegex(ValueError, "WEEKLY_INPUT"):
            read(approved.dump(**args))
        args = deepcopy(self.args)
        args["weekly"]["baseline_review"]["reviewed_digest"] = digest(b"other")
        with self.assertRaisesRegex(ValueError, "BASELINE_REVIEW"):
            read(approved.dump(**args))
        args = deepcopy(self.args)
        args["daily"]["handoff"]["daily_args"]["signed"].clear()
        with self.assertRaisesRegex(ValueError, "SIGNED_REVIEW_REQUIRED"):
            read(approved.dump(**args))
        args = deepcopy(self.args)
        args["daily"]["band_report"]["reference"] += 1
        with self.assertRaisesRegex(ValueError, "DAILY_BANDS"):
            read(approved.dump(**args))

    def test_replaced_weekly_packet_and_resigned_last_step_do_not_skip_weekly_review(self):
        from trading_system.cohort import review_digest

        changed = qa.weekly(later="2026-03-30T21:02:00.000001Z")
        args = deepcopy(self.args)
        args["daily"]["handoff"].update(changed)
        with self.assertRaisesRegex(ValueError, "DAILY_REVIEW"):
            read(approved.dump(**args))

        # Same fitted mean after a peer's raw volume changes. Even replacing
        # the cohort review and recalculating the last step cannot renew M2.
        args = deepcopy(self.args)
        handoff = args["daily"]["handoff"]
        panel = handoff["panel"]
        i = next(i for i, row in enumerate(panel.rows) if row.instrument_id != qa.sy)
        rows = list(panel.rows)
        rows[i] = replace(rows[i], volume=rows[i].volume + 1)
        new = replace(panel, rows=tuple(rows))
        audit = handoff["cohort_audit"]
        audit["reviewed_digest"] = review_digest(
            args["weekly"]["group"],
            panel=new,
            weights=audit["weights"],
            segment=audit["segment"],
            variance_ddof=audit["variance_ddof"],
        )
        args["weekly"].update(panel=new, cohort_audit=audit)
        handoff["panel"] = new
        raw = approved.dump(**args)
        _, old_replay = qa.runwk()
        args["daily"] = qa.prepare(handoff, old_replay, band=args["daily"]["band_report"])
        for record in (raw, approved.dump(**args)):
            with self.assertRaisesRegex(ValueError, "BASELINE_REPLAY|WEEKLY_BINDING"):
                read(record)

    def test_incomplete_calibration_and_missing_packet_keep_separate_reasons(self):
        cold = qa.prepare(*qa.runwk(), n=0)
        with self.assertRaisesRegex(approved.DailyBlocked, "^T09_REQUIRED$") as caught:
            read(approved.dump(**dict(self.args, daily=cold, prior=None)))
        self.assertEqual(caught.exception.reason_codes, ("T09_REQUIRED", "INSUFFICIENT_HISTORY"))
        with self.assertRaisesRegex(ValueError, "DAILY_PRIOR_REQUIRED"):
            read(approved.dump(**dict(self.args, prior=None)))

    def test_cross_day_or_unsigned_prior_cannot_replace_the_original(self):
        args = deepcopy(self.args)
        args["gate_evidence"].remove("review")
        with self.assertRaisesRegex(ValueError, "DAILY_PRIOR_REVIEW"):
            read(approved.dump(**args))
        args = deepcopy(self.args)
        args["prior"] = replace(args["prior"], raw=canonical(dict(self.daily["prior"], mu_id_bps=0)))
        with self.assertRaisesRegex(ValueError, "DAILY_CARD_MISMATCH"):
            read(approved.dump(**args))
        args = deepcopy(self.args)
        env = dict(decode(args["prior"].envelope), parent_run_id="another")
        args["prior"] = replace(args["prior"], envelope=canonical(env))
        args["gate_evidence"][2] = qa.mid([args["prior_route"], env])
        with self.assertRaisesRegex(ValueError, "DAILY_PRIOR_ROUTE"):
            read(approved.dump(**args))

    def test_historical_event_replay_and_separate_three_ballots(self):
        args = package(event=True)
        daily = read(approved.dump(**args))
        self.assertEqual(daily["prior"]["response_refs"], [events.curve["response_id"]])
        (record,) = daily["sources"]["records"]
        self.assertEqual(record["event_id"], events.child)
        self.assertEqual(record["response_id"], events.curve["response_id"])
        self.assertEqual(len(record["blind_ballot_refs"]), 3)
        self.assertNotIn("residual_bps", str(daily))
        self.assertNotEqual(daily["prior"]["mu_id_bps"], self.daily["prior"]["mu_id_bps"])
        votes = args["daily"]["handoff"]["daily_args"]["ballot_reviews"]
        votes[events.child]["ballots"].pop("third")
        with self.assertRaisesRegex(ValueError, "VOTE_REFS"):
            read(approved.dump(**args))

    def test_current_event_requires_originals_and_verified_point(self):
        args = package(event="current")
        raw = approved.dump(**args)
        daily = read(raw)
        (record,) = daily["sources"]["records"]
        self.assertEqual(record["article_refs"], ["unit@1"])
        self.assertIsNone(record["previous_admission_ref"])
        self.assertEqual(daily["sources"]["articles"]["unit@1"]["admission"], "evidence")
        self.assertTrue(record["point_digest"])
        self.assertNotIn("test-claim", str(daily))
        args3, signal, evaluation = _slot_inputs(daily)
        engine = approved.part2(daily, **args3, at=evaluation["at"])
        self.assertEqual(engine.prior_id, daily["prior"]["prior_card_id"])
        self.assertIsNotNone(engine.evaluate(signal, **evaluation)["diagnostic"])
        without = dict(decode(raw), article_sources=None)
        with self.assertRaisesRegex(ValueError, "DAILY_ARTICLES_REQUIRED"):
            read(canonical(without))
        args["article_sources"]["authorized_sources"].clear()
        with self.assertRaisesRegex(ValueError, "SOURCE_NOT_APPROVED"):
            approved.dump(**args)

    def test_m3_review_clock_model_and_packet(self):
        for stamp in (qa.consumed, qa.day["close_at"]):
            with self.assertRaisesRegex(ValueError, "DAILY_PART2_CLOCK"):
                approved.part2(self.daily, **self.m3, at=stamp)
        for name in ("model", "factor_review", "gate_evidence", "verified_digest"):
            args = deepcopy(self.m3)
            if name == "model":
                args[name]["part1_snapshot_ref"] = "other"
            elif name == "factor_review":
                args[name]["prior_envelope"] = dict(args[name]["prior_envelope"], run_id="other")
            elif name == "gate_evidence":
                args[name].remove("quality")
            else:
                args[name] = digest(b"other")
            with self.subTest(field=name), self.assertRaises(ValueError):
                approved.part2(self.daily, **args, at=args["as_of"])
