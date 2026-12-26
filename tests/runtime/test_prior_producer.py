"""No live inputs or real approvals. The tests supply both independent arithmetic parties."""
from datetime import date, timedelta
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from trading_system.core import canonical, decode, digest, instant, validate
from trading_system.part1 import Packet
from trading_system.runtime import approved_daily, prior_producer as producer
from trading_system.runtime.book import selection
from trading_system.runtime.clock import et
from trading_system.shadow_exchange import private_dir, private_read, store_new

if __package__:
    from . import test_approved_daily as originals
else:
    import test_approved_daily as originals


DAY = "2026-03-31"
AT = et(DAY, "08:45").isoformat()
REVIEWER = "outside"


def prepare(home, *, args=None):
    """Prepare an unissued test day for Session. Keep the release controls outside the inputs."""
    home = Path(home).resolve()
    settings = selection("AA", "MB", "SC", ["BB", "CC"], category="g")
    if args is None:
        args = originals.package(symbol="AA", event="current")
    origin = private_dir(home / "prior-originals", create=True) / "original.json"
    queue = private_dir(home / "prior-drafts", create=True)
    raw = producer.dump(
        weekly=args["weekly"],
        daily=args["daily"],
        article_sources=args["article_sources"],
        received_at=args["received_at"],
        reviewer=REVIEWER,
        fixture=True,
    )
    pin = store_new(origin, raw)
    config = dict(source=str(origin), input_pin=pin, reviewer=REVIEWER, outbox=str(queue))
    store_new(home / producer.CONFIG, canonical({DAY: {"v1": config}}))
    return settings, originals.qa.day, args


def _monday(version):
    qa = originals.qa
    calendar = qa.calendar_rows(
        date(2025, 1, 2), date(2026, 4, 6), available_at=qa.sessions[0]["available_at"]
    )
    days = [d for d in calendar if d["open_at"]]
    row = days[-1]
    target = row["session_date"]
    asof = qa.version_plan(date.fromisoformat(target), calendar, as_of=row["open_at"])
    cutoff = next(c.cutoff_at for c in asof if c.version == version)
    freeze = (instant(cutoff) + timedelta(seconds=10)).isoformat()
    batch = qa.Batch("arithmetic-only", "v", target, cutoff)
    pre = target if version == "v2" else row["previous_session"]
    source = qa.source
    company = qa.company
    original_date = qa.previous["session_date"]

    def company_at_weekly_fit(*args):
        obj = company(*args)
        obj["valuation"]["as_of"] = original_date
        obj["evidence"][0]["source_date"] = original_date
        return obj

    def observation():
        obj = source()
        obj["premarket"].update(
            observed_at=et(pre, "08:20").isoformat(),
            available_at=et(pre, "08:21").isoformat(),
            market_bps=2 if version == "v2" else 1,
        )
        return obj

    fixture = qa.coverage_controls.SourceRows()
    fixture.setUp()
    index = qa.EvidenceIndex(
        [], cutoff=cutoff, frozen_at=freeze, verified_bodies=(), conflicts=(), authorized_sources=()
    )
    fixture.kw.update(qa.fixture.kw)
    fixture.kw.update(evidence=index, as_of=cutoff, target_session=target)
    cov = fixture.run_rows(qa.row, **fixture.empty_receipts(qa.row))
    health = dict(qa.quality, source_coverage=list(cov.quality), session_date=target)
    received = et(target, "08:40" if version == "v2" else "08:00")
    with patch.multiple(
        qa,
        day=row,
        days=days,
        previous=days[-2],
        sessions=calendar,
        asof=cutoff,
        freeze=freeze,
        batch=batch,
        cov=cov,
        source=observation,
        consumed=received.isoformat(),
        fixture=fixture,
        daily_time=(received - timedelta(minutes=1)).isoformat(),
        quality=health,
        company=company_at_weekly_fit,
    ):
        weekly, daily, _ = originals._workbench("AA", False)
    raw = producer.dump(
        weekly=weekly,
        daily=daily,
        received_at=received.isoformat(),
        reviewer="outside",
        fixture=True,
    )
    return row, raw


class PriorProducer(unittest.TestCase):
    def test_no_ready_card_needed_and_frozen_pending_envelope(self):
        with TemporaryDirectory() as root:
            home = Path(root).resolve()
            settings, session, args = prepare(home)
            row = producer.produce(home, settings, session, AT, "fixture")
            self.assertEqual(row["status"], "REVIEW_REQUIRED", row["gaps"])
            self.assertEqual(row["prior"], decode(args["prior"].raw))
            self.assertEqual(row["sources"]["event_count"], 1)
            self.assertNotIn("test-claim", str(row))
            self.assertFalse(row["issued"] or row["production"] or row["day_credit"])
            target = home / "prior-drafts" / (DAY + ".AA.v1.json")
            packet = decode(private_read(target, row["draft_pin"]))
            env = packet["envelope"]
            validate("communicate.envelope", env)
            self.assertEqual((env["status"], env["consumer"]), ("REVIEW_REQUIRED", REVIEWER))
            self.assertIsNone(env["review_ref"])
            self.assertIsNone(env["approval_ref"])
            self.assertEqual(env["snapshot_hash"], digest(args["prior"].raw))
            self.assertEqual(
                row,
                producer.produce(home, settings, session, et(DAY, "08:50").isoformat(), "fixture"),
            )
            self.assertEqual(len(list(target.parent.iterdir())), 1)
            # A new local hash cannot make a modified draft match the original calculation.
            packet["prior"]["mu_on_bps"] += 1
            target.write_bytes(canonical(packet))
            altered = producer.produce(home, settings, session, AT, "fixture")
            self.assertEqual(altered["gaps"], ["PRIOR_DRAFT_CONFLICT"])
            self.assertEqual(private_read(target), canonical(packet))

    def test_external_release_supplies_only_the_reviewed_envelope_and_gates(self):
        with TemporaryDirectory() as root:
            home = Path(root).resolve()
            settings, session, args = prepare(home)
            row = producer.produce(home, settings, session, AT, "fixture")
            self.assertEqual(row["status"], "REVIEW_REQUIRED", row["gaps"])
            source = private_read(home / "prior-originals/original.json")
            body = private_read(home / "prior-drafts" / (DAY + ".AA.v1.json"))
            proof = (source, row["input_pin"], body, row["draft_pin"])
            received = et(DAY, "08:46").isoformat()
            scope = dict(
                settings=settings, session=session, reviewer=REVIEWER, mode="fixture", at=received
            )
            checked = producer.verify(*proof, **scope)
            self.assertEqual(checked["prior"], row["prior"])
            # In-memory role separated from production. No application code signs this.
            env = decode(args["prior"].envelope)
            env["input_snapshot_refs"].append(row["draft_pin"])
            for key in ("generated_at", "effective_from", "available_at"):
                env[key] = received
            route = args["prior_route"]
            gates = args["gate_evidence"].copy()
            gates[2] = originals.qa.mid([route, env])
            release = dict(
                envelope=canonical(env),
                prior_route=route,
                gate_evidence=gates,
                received_at=received,
            )
            with self.assertRaisesRegex(ValueError, "PRIOR_RELEASE_BINDING"):
                producer.handoff(*proof, **scope, **dict(release, envelope=args["prior"].envelope))
            with self.assertRaisesRegex(ValueError, "DAILY_PRIOR_REVIEW"):
                producer.handoff(*proof, **scope, **dict(release, gate_evidence=gates[:-1]))
            approved = producer.handoff(*proof, **scope, **release)
            # Exact custody bytes produced by a separate packager with the original control.
            expected = approved_daily.dump(
                **dict(
                    args,
                    prior=Packet(canonical(env), args["prior"].raw),
                    received_at=received,
                    gate_evidence=gates,
                )
            )
            self.assertEqual(approved, expected)
            saved = approved_daily.verify(
                approved, digest(expected), symbol="AA", target_session=DAY, at=received
            )
            self.assertEqual(saved["prior"], row["prior"])
            audit = et(DAY, "08:48").isoformat()
            frozen = et(DAY, "08:50").isoformat()
            with patch.object(
                originals.slot, "m3", partial(originals.slot.m3, asof3=frozen, audit3=audit)
            ):
                params, signal, evaluation = originals._slot_inputs(saved)
            engine = approved_daily.part2(saved, **params, at=evaluation["at"])
            self.assertEqual(engine.prior_id, row["prior_card_id"])
            self.assertEqual(engine.mu, row["prior"]["mu_id_bps"])
            result = engine.evaluate(signal, **evaluation)
            self.assertIsNotNone(result["diagnostic"])
            self.assertFalse(result["published"])

    def test_monday_keeps_sunday_v1_and_same_morning_v2_distinct(self):
        with TemporaryDirectory() as root:
            home = Path(root).resolve()
            orig = private_dir(home / "prior-originals", create=True)
            outbox = private_dir(home / "prior-drafts", create=True)
            settings = selection("AA", "MB", "SC", ["BB", "CC"], category="g")
            versions = {}
            for v in ("v1", "v2"):
                session, raw = _monday(v)
                path = orig / (v + ".json")
                versions[v] = dict(
                    source=str(path),
                    input_pin=store_new(path, raw),
                    reviewer=REVIEWER,
                    outbox=str(outbox),
                )
            day = session["session_date"]
            store_new(home / producer.CONFIG, canonical({day: versions}))
            early = et(day, "08:15").isoformat()
            later = et(day, "08:45").isoformat()
            self.assertEqual(producer._select({"v1": versions["v1"]}, session, later, None), "v1")
            first = producer.produce(home, settings, session, early, "fixture")
            self.assertEqual(first["status"], "REVIEW_REQUIRED", first["gaps"])
            self.assertEqual(first["version"], "v1")
            self.assertEqual(first["prior"]["premarket_session"], session["previous_session"])
            v1 = outbox / (day + ".AA.v1.json")
            first_bytes = private_read(v1, first["draft_pin"])
            premature = producer.produce(home, settings, session, early, "fixture", version="v2")
            self.assertEqual(premature["gaps"], ["PRIOR_VERSION"])
            pending = producer.produce(
                home, settings, session, et(day, "08:35").isoformat(), "fixture"
            )
            self.assertEqual((pending["version"], pending["gaps"]), ("v2", ["PRIOR_CLOCK"]))
            later_card = producer.produce(home, settings, session, later, "fixture")
            self.assertEqual(later_card["status"], "REVIEW_REQUIRED", later_card["gaps"])
            self.assertEqual(later_card["version"], "v2")
            self.assertEqual(later_card["prior"]["premarket_session"], day)
            self.assertNotEqual(later_card["prior_card_id"], first["prior_card_id"])
            self.assertNotEqual(later_card["prior"]["mu_on_bps"], first["prior"]["mu_on_bps"])
            self.assertEqual(private_read(v1), first_bytes)
            self.assertEqual(len(list(outbox.iterdir())), 2)

    def test_absent_wrong_scope_expiry_and_fixture_quarantine(self):
        with TemporaryDirectory() as root:
            home = Path(root).resolve()
            self.assertIsNone(producer.produce(home, {}, {}, AT, "fixture"))
            settings, session, _ = prepare(home)
            for symbol, now, mode, reason in (
                ("BB", AT, "fixture", "DAILY_SCOPE"),
                ("AA", et(DAY, "08:29").isoformat(), "fixture", "PRIOR_CLOCK"),
                ("AA", session["open_at"], "fixture", "PRIOR_CLOCK"),
                ("AA", AT, "local", "MIXED_DATA"),
            ):
                with self.subTest(reason=reason):
                    row = producer.produce(home, dict(settings, symbol=symbol), session, now, mode)
                    self.assertEqual((row["status"], row["gaps"]), ("BLOCKED", [reason]))
                    self.assertIsNone(row["prior"])
            self.assertIsNone(
                producer.produce(
                    home, settings, dict(session, session_date="2026-04-01"), AT, "fixture"
                )
            )
            stamps = iter((et(DAY, "09:29:59"), et(DAY, "09:30")))
            crossed = producer.produce(
                home, settings, session, AT, "fixture", clock=stamps.__next__
            )
            self.assertEqual(crossed["gaps"], ["PRIOR_CLOCK"])
            source = home / "prior-originals/original.json"
            source.write_bytes(private_read(source) + b" ")
            bad_pin = producer.produce(home, settings, session, AT, "fixture")
            self.assertEqual(bad_pin["gaps"], ["PRIOR_INPUT_PIN"])
            self.assertFalse(list((home / "prior-drafts").iterdir()))

    def test_missing_or_replaced_receipts_never_create_a_draft(self):
        args = originals.package(symbol="AA", event="current")
        for change, reason in (
            ("signed", "SIGNED_REVIEW_REQUIRED"),
            ("events", "DAILY_DELIVERY_REQUIRED"),
            ("reviewed_digest", "DAILY_REVIEW"),
            ("band_pin", "DAILY_REVIEW"),
        ):
            with self.subTest(change=change), TemporaryDirectory() as root:
                home = Path(root).resolve()
                daily = args["daily"]
                stage = daily["handoff"]["daily_args"]
                target = {"signed": stage, "events": stage["delivery_inputs"]}.get(change, daily)
                with patch.dict(target, {change: None}):
                    settings, session, _ = prepare(home, args=args)
                row = producer.produce(home, settings, session, AT, "fixture")
                self.assertEqual(row["gaps"], [reason])
                self.assertIsNone(row["draft_pin"])
                self.assertFalse(list((home / "prior-drafts").iterdir()))

    def test_point_only_maintains_both_original_blockers(self):
        qa = originals.qa
        with patch.object(qa, "prepare", partial(qa.prepare, n=0)):
            weekly, daily, sources = originals._workbench("AA", False)
        args = dict(weekly=weekly, daily=daily, article_sources=sources, received_at=qa.consumed)
        with TemporaryDirectory() as root:
            home = Path(root).resolve()
            settings, session, _ = prepare(home, args=args)
            row = producer.produce(home, settings, session, AT, "fixture")
            self.assertEqual(row["gaps"], ["T09_REQUIRED", "INSUFFICIENT_HISTORY"])
            self.assertIsNone(row["prior"])
            self.assertFalse(list((home / "prior-drafts").iterdir()))
