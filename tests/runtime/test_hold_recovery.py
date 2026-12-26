"""Temporary clocks, made-up evidence, disposable guarded decisions. No live recovery."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from unittest import TestCase

from trading_system.core import canonical, instant, digest, check
from trading_system.runtime import desk, guard, approved_view, result
from trading_system.runtime.engine import Engine
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from approved_slot_fixture import Sample, DAY
from test_application import FIRST, SETTINGS, fill


def stamp(h, day=FIRST):
    return et(day, h).isoformat()


def trigger(e, time, part="PART2", scope="AAA", reason="SYMBOL_STALE"):
    b = e.b
    check(b.mode == "fixture", "FIXTURE_ONLY")
    b.once("stopped/" + time + scope + part, time, lambda: guard.trip(b, time, part, scope, [reason]))
    return next(k for k, x in guard.outstanding(b, time, scope, part) if reason in x["reasons"])


class Receipt:
    """No fixture is allowed outside a new, private temporary journal."""

    def __init__(self, e, incident, now, **changes):
        b = e.b
        self.root = b.root.parent / "reviews"
        check(
            b.mode == "fixture" and Path(gettempdir()).resolve() in self.root.resolve().parents,
            "FIXTURE_ONLY",
        )
        self.root.mkdir(mode=0o700, exist_ok=True)
        self.issue = b.read("incident", incident)
        self.row = dict(
            symbol=b.latest("selection", now)["symbol"],
            purpose="recovery",
            mode="fixture",
            scope=self.issue["scope"],
            part=self.issue["part"],
            day=now[:10],
            available_at=now,
            cause_resolved=True,
            health_ref="health-" + incident,
            review_ref="review-" + incident,
            incident=incident,
        )
        self.row.update(changes)
        self.key = digest(canonical(self.row))
        self.pin = self.root / (self.key + ".json")
        self.confirmation = self.root / ("mu-" + self.key + ".json")
        e.feed.put(dict(kind="review_receipt", fixture=True, record=self.row, available_at=now))

    def save(self, path, t, doc):
        path.write_bytes(canonical(doc))
        path.chmod(0o600)
        os.utime(path, (instant(t).timestamp(),) * 2)

    def review(self, at, **changes):
        doc = dict(
            receipt=self.key,
            decision="approved",
            review_ref=self.row["review_ref"],
            reviewer="independent_qa",
            purpose="recovery",
            incident=self.row["incident"],
            reviewed_at=at,
            fixture=True,
        )
        doc.update(changes)
        self.save(self.pin, at, doc)
        return self

    def approved(self, at, **changes):
        doc = dict(
            approved_by="Mu",
            purpose="recovery",
            decision="approved",
            receipt=self.key,
            review_pin=digest(self.pin.read_bytes()),
            approved_at=at,
            notified_at=self.issue["at"],
            mu_approval_ref="synthetic-" + self.key,
            fixture=True,
            **{k: self.row[k] for k in ("incident", "part", "scope", "health_ref", "review_ref")},
        )
        doc.update(changes)
        self.save(self.confirmation, at, doc)
        return self


class Recover(TestCase):
    def setUp(self):
        t = TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.home = Path(t.name).resolve()
        self.path = self.home / "fixture"
        self.b = Book(self.path, "fixture")
        self.addCleanup(lambda: self.b.close())

    def setup_day(self, until="09:00", n=12):
        self.b.select(stamp("00:00"), **SETTINGS)
        self.e = Engine(self.b, FIRST, FIRST)
        fill(self.e, n=n)
        self.e.run(through=stamp(until))

    def reopen(self):
        before = self.b.verify()
        self.b.close()
        self.b = Book(self.path, "fixture")
        self.assertEqual(self.b.verify(), before)
        self.e = Engine(self.b, FIRST, FIRST)

    def status(self, t):
        return desk.project(self.b, at=stamp(t))

    def receive(self, t):
        return self.e.receive_clearances(stamp(t), SETTINGS)

    def test_late_mu_proof_releases_only_later_closed_bars_with_same_active_card(self):
        self.setup_day()
        key = trigger(self.e, stamp("09:31"))
        self.e.run(through=stamp("09:32:08"))
        first = self.b.read("slot", FIRST + "/0")
        self.assertIn("HOLD_AAA", first["prediction"]["gaps"])
        self.assertEqual(self.status("09:32:08")["incidents"][0]["progress"]["stage"], "HEALTH")
        item = Receipt(self.e, key, stamp("09:32:11"))
        self.assertEqual(self.receive("09:32:12"), [])
        self.assertEqual(self.status("09:32:12")["incidents"][0]["progress"]["stage"], "REVIEW")
        item.review(stamp("09:32:13"))
        self.assertEqual(self.receive("09:32:14"), [])
        state = self.status("09:32:14")
        self.assertEqual(state["incidents"][0]["progress"]["stage"], "MU")
        self.assertEqual(state["incidents"][0]["progress"]["review_seen"], stamp("09:32:14"))
        self.reopen()
        item.approved(stamp("09:33"))
        self.assertEqual(self.receive("09:32:59"), [])
        self.assertEqual(self.receive("09:33:01"), [key])
        self.assertEqual(self.status("09:33:01")["incidents"], [])
        self.assertEqual(self.status("09:33:01")["clearances"][0]["clearance"]["at"], stamp("09:33:01"))
        self.assertEqual(self.status("09:32:59")["incidents"][0]["progress"]["stage"], "MU")
        before = self.b.verify()
        self.assertFalse(self.receive("09:33:02"))
        self.assertEqual(self.b.verify(), before)
        self.e.run(through=stamp("09:34:08"))
        second = self.b.read("slot", FIRST + "/1")
        c = self.status("09:34:08")
        self.assertIsNotNone(second["prediction"]["mean_bps"])
        self.assertEqual(second["prediction"], c["live"]["prediction"])
        self.assertEqual(c["card"]["version"], second["prediction"]["card_version"])
        self.assertEqual(self.b.read("slot", FIRST + "/0"), first)
        self.e.run(through=stamp("09:40:08"))
        history = result.project(self.b, stamp("09:40:08"), symbol="AAA", day=FIRST, slot=1)
        self.assertEqual(history["status"], "mature")
        self.assertEqual(history["card_version"], c["card"]["version"])
        self.assertEqual(
            [k for k, _, _ in self.b.rows("slot", stamp("09:40:08"), labeled=True)], [FIRST + "/1"]
        )
        self.reopen()
        self.assertEqual(self.status("09:40:08")["clearances"][0]["ref"], key)
        self.assertEqual(
            result.project(self.b, stamp("09:40:08"), symbol="AAA", day=FIRST, slot=1), history
        )

    def test_alert_only_release_is_collected_at_slot_and_does_not_end_a_hard_hold(self):
        self.setup_day()
        k = trigger(self.e, stamp("09:29"), reason="T18_DAILY_MISSING")
        h = trigger(self.e, stamp("09:30"), scope="ALL", reason="MARKET_STALE")
        Receipt(self.e, k, stamp("09:31")).review(stamp("09:32:01"))
        hard = Receipt(self.e, h, stamp("09:31:01")).review(stamp("09:32:02"))
        unrelated = trigger(self.e, stamp("09:31:02"), scope="DDD")
        self.e.run(through=stamp("09:32:08"))
        state = self.status("09:32:08")
        self.assertIn("HOLD_ALL", state["live"]["prediction"]["gaps"])
        self.assertEqual([v["ref"] for v in state["incidents"]], [h])
        self.assertEqual([v["ref"] for v in state["clearances"]], [k])
        self.assertEqual(state["clearances"][0]["clearance"]["at"], stamp("09:32:08"))
        hard.approved(stamp("09:33:02"))
        self.e.run(through=stamp("09:34:08"))
        self.assertIsNotNone(self.status("09:34:08")["live"]["prediction"]["mean_bps"])
        self.assertEqual(guard.outstanding(self.b, stamp("09:34:08"), "DDD", "PART2")[0][0], unrelated)

    def test_no_backdated_activation_or_shadow_approval_after_morning_lock(self):
        self.setup_day("08:31")
        k = trigger(self.e, stamp("08:40"), part="PART1", reason="T16_COVERAGE")
        r = Receipt(self.e, k, stamp("08:42")).review(stamp("08:45"))
        self.e.run(through=stamp("09:00"))
        self.assertFalse(self.b.read("daily", FIRST)["issued"])
        self.assertIn("HOLD_PART1", self.status("09:01")["day_gaps"])
        r.approved(stamp("09:02"))
        self.assertEqual(self.receive("09:03"), [k])
        self.e.run(through=stamp("09:32:08"))
        self.assertIsNone(self.status("09:32:08")["card"])
        self.assertIn("NO_USABLE_PRIOR", self.status("09:32:08")["live"]["prediction"]["gaps"])

    def test_clearance_before_activation_keeps_original_card(self):
        self.setup_day("08:31")
        k = trigger(self.e, stamp("08:40"), part="PART1", reason="T16_COVERAGE")
        Receipt(self.e, k, stamp("08:42")).review(stamp("08:45")).approved(stamp("08:59"))
        self.e.run(through=stamp("09:32:08"))
        state = self.status("09:32:08")
        self.assertTrue(state["activated"])
        self.assertEqual(state["clearances"][0]["clearance"]["at"], stamp("09:00"))
        self.assertEqual(state["live"]["prediction"]["card_version"], state["card"]["version"])

    def test_no_cross_part_time_or_evidence_reuse(self):
        self.setup_day()
        k = trigger(self.e, stamp("09:00:01"))
        item = Receipt(self.e, k, stamp("09:01")).review(stamp("09:02"))
        for updates in (
            {"part": "PART1"},
            {"incident": "unknown"},
            {"scope": "ALL"},
            {"review_pin": "a" * 64},
            {"approved_at": stamp("09:01:59")},
            {"notified_at": stamp("08:59")},
            {"health_ref": "wrong"},
            {"day": "2099-12-31"},
            {"symbol": "BBB"},
            {"approved_by": "professional_supervisor"},
            {"mu_approval_ref": item.row["review_ref"]},
        ):
            item.approved(stamp("09:03"), **updates)
            self.assertEqual(self.receive("09:04"), [], updates)
        item.approved(stamp("09:05"))
        item.confirmation.chmod(0o644)
        self.assertEqual(self.receive("09:06"), [])
        item.confirmation.chmod(0o600)
        self.assertEqual(self.receive("09:07"), [k])
        other = trigger(self.e, stamp("09:08"))
        Receipt(self.e, other, stamp("09:09")).review(stamp("09:10")).approved(
            stamp("09:11"), mu_approval_ref="synthetic-" + item.key
        )
        self.assertEqual(self.receive("09:12"), [])
        self.assertEqual(guard.outstanding(self.b, stamp("09:12"), "AAA", "PART2")[0][0], other)
        self.reopen()
        self.assertEqual(self.status("09:12")["incidents"][0]["progress"]["stage"], "REUSED")

    def test_background_loop_reads_external_approval_without_an_inbox_change(self):
        from unittest.mock import patch, Mock
        from trading_system.runtime import service, workspace

        self.setup_day("09:32:08")
        key = trigger(self.e, stamp("09:32:11"))
        r = Receipt(self.e, key, stamp("09:32:12"))
        self.b.close()
        clock = [et(FIRST, "09:32:13")]
        records = []

        def connect(*args, notify, stopped, runtime, **kwargs):
            def elapse(_):
                records.append(runtime.copy())
                if len(records) == 1:
                    r.review(stamp("09:32:14"))
                    clock[0] = et(FIRST, "09:32:15")
                elif len(records) == 2:
                    r.approved(stamp("09:32:16"))
                    clock[0] = et(FIRST, "09:32:17")
                elif len(records) == 3:
                    clock[0] = et(FIRST, "09:34:08")
                else:
                    stopped.set()

            notify.wait = elapse
            return Mock()

        with patch.object(service, "now", side_effect=lambda: clock[0]), patch.object(
            workspace, "now", side_effect=lambda: clock[0]
        ), patch.object(service.signal, "signal"), patch.object(
            service, "server", side_effect=connect
        ), patch.object(
            service, "Book", side_effect=lambda *args: Book(self.path, "fixture")
        ), patch.object(
            service, "Engine", side_effect=lambda book, first, last, **kwargs: Engine(book, first, last)
        ), patch.object(
            service, "intake", return_value={}
        ):
            service.serve(self.home, 0, self.home / "unused", reader=False, fetch=False)
        self.b = Book(self.path, "fixture")
        self.assertEqual(len(records), 4)
        self.assertTrue(all(x["status"] == "ready" and x["orders"] is False for x in records), records)
        self.assertEqual(self.b.read("attestation", r.key)["seen"], stamp("09:32:15"))
        self.assertEqual(self.status("09:32:17")["clearances"][0]["clearance"]["at"], stamp("09:32:17"))
        self.assertFalse(self.b.history("inbox", stamp("09:34:08")))
        self.assertIn("WAIT_NEW_SLOT", self.status("09:32:17")["live"]["prediction"]["gaps"])
        self.assertIsNotNone(self.b.read("slot", FIRST + "/0")["prediction"]["mean_bps"])
        self.assertIsNotNone(self.status("09:34:08")["live"]["prediction"]["mean_bps"])
        self.b.verify()

    def test_asof_hold_uses_the_detection_instant_within_the_job(self):
        self.setup_day("09:32:08")
        part, symbol = "PART2", "AAA"
        start = stamp("09:32:09")
        detected = stamp("09:32:09.006")
        early = stamp("09:32:09.005")
        self.b.once("during", start, lambda: guard.trip(self.b, detected, part, symbol, ["LATE_COMPUTE"]))
        self.assertFalse(guard.outstanding(self.b, early, symbol, part))
        self.assertFalse(self.status("09:32:09.005")["incidents"])
        self.assertFalse(guard.withdrawn_since(self.b, symbol, start, early))
        self.assertTrue(guard.outstanding(self.b, detected, symbol, part))
        self.assertTrue(guard.withdrawn_since(self.b, symbol, early, detected))
        self.assertTrue(self.status("09:32:09.006")["incidents"])

    def test_clearance_after_shadow_activation_cannot_load_a_missing_model(self):
        s = Sample(self.b)
        k = trigger(s.e, stamp("08:55", DAY), scope="AA")
        row = s.activate()
        self.assertTrue(row["issued"])
        self.assertFalse(row["slot_ready"])
        Receipt(s.e, k, stamp("09:00:12", DAY)).review(stamp("09:01", DAY)).approved(stamp("09:02", DAY))
        s.deliver(0)
        value = s.slot(0)
        self.assertEqual(guard.outstanding(self.b, value["at"], "AA", "PART2"), [])
        self.assertIn("HOLD_PART2", value["forecast"]["reason_codes"])
        self.assertEqual(self.b.read("approved_day", DAY), row)
        live = approved_view.current(self.b, value["at"], enabled=True)
        self.assertFalse(live["daily"]["slot_ready"])
        self.assertNotIn("live", live)

    def test_same_clock_after_prediction_cannot_reopen_prior_value(self):
        self.setup_day("09:32:08")
        previous = self.b.read("slot", FIRST + "/0")
        key = trigger(self.e, previous["at"])
        self.assertIn("HOLD_PART2", self.status("09:32:08")["live"]["prediction"]["gaps"])
        item = (
            Receipt(self.e, key, stamp("09:32:11")).review(stamp("09:32:12")).approved(stamp("09:32:13"))
        )
        self.e.feed.put(
            dict(kind="review_receipt", fixture=True, record=item.row, available_at=stamp("09:32:14"))
        )
        self.assertEqual(self.receive("09:32:15"), [key])
        self.reopen()
        restored = self.status("09:32:16")
        self.assertEqual(
            instant(restored["clearances"][0]["clearance"]["health_seen"]), instant(stamp("09:32:11"))
        )
        self.assertIn("WAIT_NEW_SLOT", restored["live"]["prediction"]["gaps"])
        self.assertIsNone(restored["live"]["prediction"]["mean_bps"])
        self.e.run(through=stamp("09:34:08"))
        self.assertIsNotNone(self.status("09:34:08")["live"]["prediction"]["mean_bps"])
        self.assertEqual(self.b.read("slot", FIRST + "/0"), previous)

    def test_distinct_receipts_cannot_share_a_reference_even_with_a_retry(self):
        self.setup_day()
        key = trigger(self.e, stamp("09:30"))
        item = (
            Receipt(self.e, key, stamp("09:30:01")).review(stamp("09:30:02")).approved(stamp("09:30:03"))
        )
        self.e.feed.put(
            dict(kind="review_receipt", fixture=True, record=item.row, available_at=stamp("09:30:04"))
        )
        Receipt(self.e, key, stamp("09:30:05"), health_ref="different")
        self.assertFalse(self.receive("09:31"))
        self.assertEqual(self.status("09:31")["incidents"][0]["progress"]["stage"], "REUSED")
        self.e.run(through=stamp("09:32:08"))
        self.assertIn("HOLD_AAA", self.status("09:32:08")["live"]["prediction"]["gaps"])

    def test_alternate_response_cannot_hide_reused_evidence_for_another_part(self):
        self.setup_day()
        k2 = trigger(self.e, stamp("09:31"))
        k1 = trigger(self.e, stamp("09:31:01"), part="PART1", reason="T16_COVERAGE")
        for i in range(5):
            k = k2 if i in (0, 1, 2) else k1
            t = lambda offset: stamp(f"09:31:{10*i+2+offset:02d}")
            item = Receipt(self.e, k, t(1), review_ref=f"r{i}", health_ref=f"h{i if i!=3 else 0}")
            item.review(t(2)).approved(t(3), mu_approval_ref=f"m{i if i!=4 else 1}")
        self.e.run(through=stamp("09:32:08"))
        state = self.status("09:32:08")
        self.assertEqual([x["clearance"]["review_ref"] for x in state["clearances"]], ["r2"])
        self.assertEqual(state["incidents"][0]["ref"], k1)
        self.assertEqual(state["incidents"][0]["progress"]["stage"], "REUSED")
        self.assertIn("HOLD_PART1", state["live"]["prediction"]["gaps"])
        self.reopen()
        self.assertFalse(self.receive("09:33"))
        self.assertEqual(self.status("09:33")["incidents"][0]["progress"]["stage"], "REUSED")
        Receipt(self.e, k1, stamp("09:33:01")).review(stamp("09:33:02")).approved(stamp("09:33:03"))
        self.e.run(through=stamp("09:34:08"))
        self.assertIsNotNone(self.status("09:34:08")["live"]["prediction"]["mean_bps"])

    def test_unavailable_or_changed_review_requires_fresh_evidence_across_restart(self):
        self.setup_day()
        key = trigger(self.e, stamp("09:30"))
        for n in range(3):
            t = lambda offset: stamp(f"09:30:{10*n+offset:02d}")
            fresh = dict(health_ref=f"health-{n}", review_ref=f"proof-{n}")
            item = Receipt(self.e, key, t(1), **fresh).review(t(2))
            self.assertEqual(self.receive(t(3)[11:19]), [])
            item.approved(t(4))
            if n == 0:
                item.pin.rename(item.pin.with_suffix(".away"))
            elif n == 1:
                item.pin.chmod(0o644)
            else:
                item.review(t(5), decision="withdrawn")
            self.reopen()
            self.assertFalse(self.e.receive_clearances(t(6), SETTINGS))
            self.assertEqual(self.b.read("recovery_change", item.key)["at"], t(6))
            self.assertEqual(self.status(t(3)[11:19])["incidents"][0]["progress"]["stage"], "MU")
            item.review(t(2))
            self.assertFalse(self.e.receive_clearances(t(7), SETTINGS))
        self.e.run(through=stamp("09:32:08"))
        state = self.status("09:32:08")
        self.assertEqual(state["incidents"][0]["progress"]["stage"], "CHANGED")
        self.assertIn("HOLD_AAA", state["live"]["prediction"]["gaps"])
        Receipt(self.e, key, stamp("09:32:14")).review(stamp("09:32:16")).approved(stamp("09:33"))
        self.e.run(through=stamp("09:34:08"))
        self.assertIsNotNone(self.status("09:34:08")["live"]["prediction"]["mean_bps"])

    def test_future_health_day_is_not_a_recovery(self):
        self.setup_day()
        key = trigger(self.e, stamp("09:30"))
        Receipt(self.e, key, stamp("09:30:01"), day="2099-12-31").review(stamp("09:30:02")).approved(
            stamp("09:30:03")
        )
        self.e.run(through=stamp("09:32:08"))
        self.assertIn("HOLD_AAA", self.status("09:32:08")["live"]["prediction"]["gaps"])

    def test_recovered_guard_does_not_unfreeze_a_withdrawn_approved_slot(self):
        s = Sample(self.b)
        s.activate()
        s.deliver(0)
        issue = s.slot(0)
        k = trigger(s.e, issue["at"], scope="AA")
        Receipt(s.e, k, stamp("09:32:12", DAY)).review(stamp("09:32:13", DAY)).approved(
            stamp("09:32:15", DAY)
        )
        now = stamp("09:32:16", DAY)
        self.assertEqual(guard.recover(self.b, s.e.feed, now, "AA"), [k])
        view = approved_view.current(self.b, now, enabled=True)
        self.assertNotIn("live", view)
        self.assertEqual(view["gaps"], ["WAIT_NEW_SLOT"])
        old = approved_view.project(self.b, now, symbol="AA", day=DAY, slot=0)
        self.assertEqual(old["issue"]["forecast"], issue["forecast"])
        s.deliver(1)
        new = s.slot(1)
        self.assertEqual(
            approved_view.current(self.b, new["at"], enabled=True)["live"]["forecast"], new["forecast"]
        )

    def test_existing_approved_model_resumes_only_a_new_slot_and_scores_its_true_window(self):
        s = Sample(self.b)
        day = s.activate()
        k = trigger(s.e, stamp("09:31", DAY), scope="AA")
        s.deliver(0)
        old = s.slot(0)
        self.assertEqual(old["forecast"]["kind"], "NO_PREDICTION")
        Receipt(s.e, k, stamp("09:32:12", DAY)).review(stamp("09:33", DAY)).approved(
            stamp("09:34:01", DAY)
        )
        s.deliver(1)
        rec = s.slot(1)
        self.assertEqual(rec["forecast"]["kind"], "PREDICTION")
        self.assertEqual(rec["forecast"]["prior_card_id"], day["prior"]["prior_card_id"])
        self.assertEqual(
            approved_view.current(self.b, rec["at"], enabled=True)["live"]["forecast"], rec["forecast"]
        )
        s.deliver(4)
        last = s.slot(4)
        view = approved_view.project(self.b, last["at"], symbol="AA", day=DAY, slot=1)
        self.assertEqual(view["status"], "mature")
        self.assertEqual(view["issue"]["forecast"], rec["forecast"])
        self.assertEqual(self.b.read("approved_forecast", DAY + "/0"), old)
        self.b.verify()
