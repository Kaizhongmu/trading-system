"""An anonymous, append-only source feeding the real MinutePoll and M3 bridge."""
from math import log
import os
from unittest import TestCase
from unittest.mock import patch

import test_minute_producer as base
from trading_system.core import canonical, decode, digest, instant
from trading_system.runtime import minute_stream
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from trading_system.runtime.result import project
from trading_system.slots import MINUTE

END, SECOND, DAY, SETTINGS = base.END, base.SECOND, base.FIRST, base.SETTINGS


class Stream(TestCase):
    def setUp(self):
        self.c = base.Producer()
        self.addCleanup(self.c.doCleanups)
        self.c.setUp()
        self.c.configure()
        self.path = self.c.exports / (DAY + ".jsonl")
        self.attach()

    def attach(self):
        self.c.poller = base.MinutePoll(self.c.home, stream=True)

    def reopen(self):
        self.c.book.close()
        self.c.open()
        self.attach()

    def lines(self, end=END, **changes):
        # Use the independent supplier fixture without ever creating split files.
        lines = []
        with patch.object(base, "store_new", side_effect=lambda path, raw: lines.append(raw)):
            self.c.publish(end, **changes)
        return lines

    def separate(self):
        profile = self.c.home / "minute-producer.json"
        profile.write_bytes(canonical({DAY: dict(self.c.profile, layout="by_symbol")}))
        self.files = {k: self.c.exports / (DAY + "." + k + ".jsonl") for k in base.KEYS}

    def append(self, *lines, path=None):
        with os.fdopen(
            os.open(path or self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab"
        ) as stream:
            stream.writelines(lines)
            stream.flush()
            os.fsync(stream.fileno())

    def tick(self, end=END, delay=1):
        at = end + delay * SECOND
        self.c.m3.now.return_value = at
        return self.c.poller.producer.tick(
            self.c.engine, at, SETTINGS, root=self.c.root, approval_pin=self.c.pin
        )

    def deliver(self, end=END, *extra):
        self.append(*extra, *self.lines(end))
        self.assertIsNone(self.c.poll(end))
        self.c.observe(end)
        result = self.c.poll(end, 3)
        self.assertEqual(result["rows"], 3, result)
        return result

    def test_before_first_close_checks_admission_without_reading_bars_or_claiming_receipt(self):
        c = self.c
        t = END - MINUTE

        def opening(at, settings=SETTINGS):
            c.m3.now.return_value = at
            self.assertIsNone(c.poller.tick(c.engine, at, settings))
            return c.poller.notice

        with patch.object(minute_stream, "_tail", side_effect=AssertionError("premature stream read")):
            early = opening(t - 2 * MINUTE)
            self.assertEqual(early["reason_codes"], ["PRODUCER_OPENING"])
            ready = opening(t)
            self.assertEqual(ready["stage"], "waiting_bars")
            self.assertEqual(ready["missing"], [])
            self.assertEqual(ready["reason_codes"], [])
            wrong = opening(t + SECOND, dict(SETTINGS, sector="DDD"))
            self.assertEqual(wrong["reason_codes"], ["MINUTE_SELECTION"])
            self.assertEqual(opening(t + 2 * SECOND)["stage"], "waiting_bars")
            self.assertFalse(self.path.exists())
            self.assertIsNone(c.book.latest("minute_pull", t.isoformat()))
            self.assertEqual(c.book.verify()["imports"], 0)
        self.assertEqual(self.deliver(END)["rows"], 3)

    def test_preopen_missing_witness_can_recover_and_an_earlier_success_does_not_authorize_intake(self):
        c = self.c
        opening = c.verifier / "opening.json"
        moved = c.verifier / "waiting"
        t = END - MINUTE
        opening.rename(moved)
        c.m3.now.return_value = t
        c.poller.tick(c.engine, t, SETTINGS)
        self.assertEqual(c.poller.notice["stage"], "opening")
        self.assertIn("PRODUCER_OPENING_MISSING_OR_UNSAFE", c.poller.notice["reason_codes"])
        moved.rename(opening)
        c.m3.now.return_value = t + 5 * SECOND
        c.poller.tick(c.engine, t + 5 * SECOND, SETTINGS)
        self.assertEqual(c.poller.notice["stage"], "waiting_bars")
        opening.write_bytes(b"{}")
        self.append(*self.lines(END))
        refused = c.poll(END)
        self.assertEqual(refused["reason_codes"], ["PRODUCER_OPENING_PIN"])
        self.assertEqual(c.book.verify()["imports"], 0)

    def test_bridge_checks_the_actual_approval_pin_before_reporting_readiness(self):
        c = self.c
        t = END - MINUTE
        c.m3.now.return_value = t
        poll = base.MinutePoll(c.home)
        poll.tick(c.engine, t, SETTINGS)
        self.assertEqual(poll.notice["stage"], "waiting_bars")
        (c.root / "approval.json").write_bytes(b"{}")
        poll.tick(c.engine, t + 6 * SECOND, SETTINGS)
        self.assertEqual(poll.notice["stage"], "approval")
        self.assertEqual(poll.notice["reason_codes"], ["APPROVAL_PIN"])
        self.assertFalse(self.path.exists())

    def test_synchronized_lines_feed_visible_prediction_and_same_window_error(self):
        self.c.book.select(et(DAY, "00:00").isoformat(), **SETTINGS)
        base.fill(self.c.engine, n=0)
        self.c.engine.run(through=et(DAY, "09:30").isoformat())
        for i in range(8):
            end = END + i * MINUTE
            cursor = self.deliver(end)["stream"]
            self.assertEqual(cursor["rows"], 3)
            self.assertEqual(cursor["stop"], self.path.stat().st_size)
            self.assertNotIn("AAA", str(cursor))
            at = (end + 8 * SECOND).isoformat()
            self.c.engine.run(through=at)
            if i == 1:
                pending = project(self.c.book, at, symbol="AAA", day=DAY, slot=0)
                self.assertEqual(pending["status"], "pending")
                self.assertIsNone(pending["points"][0]["actual_bps"])
                self.assertTrue(all(b["receipt"] for b in pending["input_bars"]))
                self.reopen()
                self.assertIsNone(self.c.poll(end, 9))
        result = project(self.c.book, at, symbol="AAA", day=DAY, slot=0)
        self.assertEqual(result["status"], "mature")
        self.assertEqual(result["prediction_ref"], pending["prediction_ref"])
        point = result["points"][0]
        actual = 10000 * log(75.14 / 75.02)
        self.assertAlmostEqual(point["actual_bps"], actual, places=9)
        self.assertAlmostEqual(point["model"]["error_bps"], actual - point["model"]["mean_bps"], places=9)
        self.assertEqual(self.c.book.verify()["imports"], 8)
        self.reopen()
        self.assertEqual(project(self.c.book, at, symbol="AAA", day=DAY, slot=0), result)

    def test_separate_delivery_synchronizes_every_close_and_reopens_all_receipts(self):
        self.separate()
        c = self.c
        c.book.select(et(DAY, "00:00").isoformat(), **SETTINGS)
        base.fill(c.engine, n=0)
        c.engine.run(through=et(DAY, "09:30").isoformat())
        for i in range(8):
            end = END + i * MINUTE
            a, b, d = self.lines(end)
            self.append(a, path=self.files["AAA"])
            self.append(b, b, path=self.files["BBB"])
            self.assertIsNone(c.poll(end, 0.5))
            self.assertEqual(c.poller.notice["waiting_roles"], ["sector_index"])
            self.assertEqual(c.book.verify()["imports"], i)
            self.append(d[:-2], path=self.files["CCC"])
            self.assertIsNone(c.poll(end, 1))
            self.assertEqual(c.poller.notice["reason_codes"], ["STREAM_INCOMPLETE_LINE"])
            self.assertEqual(c.poller.notice["waiting_roles"], ["sector_index"])
            self.assertFalse((c.root / (base.prefix(end) + ".capture")).exists())
            self.append(d[-2:], path=self.files["CCC"])
            self.assertIsNone(c.poll(end, 1.5))
            self.assertEqual(c.poller.notice["reason_codes"], ["MINUTE_VERIFICATION_PENDING"])
            c.observe(end)
            row = c.poll(end, 3)
            cursor = row["stream"]
            self.assertEqual(
                (cursor["layout"], cursor["rows"], cursor["duplicates"]), ("by_symbol", 3, 1)
            )
            self.assertEqual(instant(cursor["published_at"]["equity"]), end + SECOND / 4)
            self.assertEqual(instant(row["producer"]["received_at"]["equity"]), end + 1.5 * SECOND)
            for k, path in self.files.items():
                self.assertEqual(cursor["files"][k]["stop"], path.stat().st_size)
            at = (end + 8 * SECOND).isoformat()
            c.engine.run(through=at)
            if i == 1:
                pending = project(c.book, at, symbol="AAA", day=DAY, slot=0)
                self.assertIsNone(pending["points"][0]["actual_bps"])
                self.reopen()
                self.assertIsNone(c.poll(end, 9))
        final = project(c.book, at, symbol="AAA", day=DAY, slot=0)
        self.assertEqual(final["status"], "mature")
        self.assertEqual(final["prediction_ref"], pending["prediction_ref"])
        actual = 10000 * log(75.14 / 75.02)
        point = final["points"][0]
        self.assertAlmostEqual(point["actual_bps"], actual, places=9)
        self.assertAlmostEqual(point["model"]["error_bps"], actual - point["model"]["mean_bps"], places=9)
        self.assertEqual(c.book.verify()["imports"], 8)

    def test_edited_prefix_after_restart_is_rejected_before_capture(self):
        self.separate()
        a, b, c = self.lines()
        self.append(a, path=self.files["AAA"])
        self.append(b, path=self.files["BBB"])
        self.assertIsNone(self.c.poll(delay=0.5))
        self.reopen()
        self.files["AAA"].write_bytes(canonical(dict(decode(a), volume=101)) + b"\n")
        self.append(c, path=self.files["CCC"])
        self.assertEqual(self.c.poll(delay=1)["reason_codes"], ["STREAM_TAIL_CHANGED"])
        self.assertEqual(self.c.book.verify()["inputs"], 0)
        self.assertFalse(list(self.c.root.glob("*.capture")))

    def test_unchanged_partial_after_restart_is_completed_without_double_capture(self):
        a, b, c = self.lines()
        self.append(a, b, c[:16])
        self.assertIsNone(self.c.poll(delay=0.5))
        self.reopen()
        self.append(c[16:])
        self.assertIsNone(self.c.poll())
        self.c.observe()
        self.assertEqual(self.c.poll(delay=3)["rows"], 3)
        self.assertEqual(self.c.book.verify()["imports"], 1)

    def test_earlier_leg_changes_while_last_leg_is_read(self):
        self.separate()
        a, b, c = self.lines()
        for key, raw in zip(base.KEYS, (a, b, c)):
            self.append(raw, path=self.files[key])
        self.assertIsNone(self.c.poll())
        self.c.observe()
        old = minute_stream._tail

        def advance(*args, **kwargs):
            result = old(*args, **kwargs)
            if args[1] == self.files["BBB"].name:
                self.append(canonical(dict(decode(a), volume=101)) + b"\n", path=self.files["AAA"])
            return result

        with patch.object(minute_stream, "_tail", side_effect=advance):
            row = self.c.poll(delay=3)
        self.assertEqual((row["status"], row["reason_codes"]), ("BLOCKED", ["STREAM_CONFLICT"]))
        self.assertEqual(self.c.book.verify()["imports"], 0)

    def test_conflict_during_final_import_rolls_back_every_leg(self):
        lines = self.lines()
        self.append(*lines)
        self.assertIsNone(self.c.poll())
        self.c.observe()
        put = self.c.engine.feed.put

        def interleave(item, **kw):
            put(item, **kw)
            if item["symbol"] == "CCC":
                self.append(canonical(dict(decode(lines[0]), volume=101)) + b"\n")

        with patch.object(self.c.engine.feed, "put", side_effect=interleave):
            row = self.c.poll(delay=3)
        self.assertEqual(row["reason_codes"], ["STREAM_CONFLICT"])
        self.assertEqual(self.c.book.verify()["inputs"], 0)

    def _replace_while_polling(self, variant):
        from trading_system.runtime.minute_resume import window_veto

        self.deliver()
        end = END + MINUTE
        original = self.path.read_bytes()
        line = self.lines(end if variant == "new" else END)[0]
        changed = canonical(dict(decode(line), volume=101)) + b"\n"
        self.assertEqual(len(line), len(changed))
        self.assertNotEqual(line, changed)
        if variant == "sealed":
            self.path.write_bytes(original.replace(line, changed, 1))
        else:
            self.append(line)
            self.assertIsNone(self.c.poll(end, 1))
            self.reopen()
            self.path.write_bytes(original + changed)
        result = self.c.poll(end, 2)
        self.assertEqual(result["status"], "BLOCKED")
        reason = "STREAM_PREFIX_CHANGED" if variant == "sealed" else "STREAM_TAIL_CHANGED"
        self.assertEqual(result["reason_codes"], [reason])
        self.path.write_bytes(original)
        self.reopen()
        seen = instant(result["as_of"])
        prior = window_veto(self.c.book, END, END, seen.isoformat())
        if variant == "new":
            self.assertIsNone(prior)
            self.assertNotIn("conflicting_end", result)
        else:
            self.assertEqual(instant(result["conflicting_end"]), END)
            self.assertEqual(prior, "MARKET_MINUTE_CONFLICT")
            self.assertIsNone(window_veto(self.c.book, END, END, (seen - SECOND).isoformat()))
        self.assertIsNone(window_veto(self.c.book, end, end, seen.isoformat()))
        self.assertEqual(self.c.book.verify()["imports"], 1)

    def test_sealed_previous_close_changed_in_place(self):
        self._replace_while_polling("sealed")

    def test_changed_previous_retry_after_wait_and_restart(self):
        self._replace_while_polling("previous")

    def test_changed_new_partial_does_not_retract_previous_close(self):
        self._replace_while_polling("new")

    def test_old_open_rewrite_blocks_dependent_learning_beyond_settlement_window(self):
        self._altered_prefix(False)

    def test_cross_feed_rewrites_keep_all_original_minutes_after_restart(self):
        self._altered_prefix(True)

    def _altered_prefix(self, multiple):
        from trading_system.runtime import desk
        from trading_system.runtime.minute_resume import window_veto

        self._at_settlement(repeat=True)
        c = self.c
        for i in (8, 9):
            end = END + i * MINUTE
            for key, raw in zip(base.KEYS, self.lines(end)):
                self.append(raw, path=self.files[key])
            self.assertIsNone(c.poll(end))
            c.observe(end)
            self.assertEqual(c.poll(end, 3)["rows"], 3)
        originals = {k: path.read_bytes() for k, path in self.files.items()}
        # The first file visited contains the latest rewrite.
        changes = [(0, 0)] if not multiple else [(0, 8), (1, 0), (0, 3)]
        for leg, i in changes:
            path = self.files[base.KEYS[leg]]
            first = self.lines(END + i * MINUTE)[leg]
            row = decode(first)
            if leg == 0:
                row["volume"] += 1
            else:
                row["high"] = round(row["high"] + 0.001, 3)
            changed = canonical(row) + b"\n"
            self.assertEqual(len(first), len(changed))
            path.write_bytes(path.read_bytes().replace(first, changed, 1))
        if multiple:
            self.reopen()
        at = (end + 8 * SECOND).isoformat()
        c.engine.run(through=at)
        self.assertIn("MARKET_MINUTE_EVIDENCE", c.book.read("slot", DAY + "/4")["prediction"]["gaps"])
        for k, path in self.files.items():
            path.write_bytes(originals[k])
        self.reopen()
        view = desk.project(c.book, at=at)
        self.assertEqual(instant(view["minute_evidence_gap"]), END)
        self.assertIsNone(view["minute_conflict"])
        for _, i in changes:
            moment = END + i * MINUTE
            self.assertEqual(window_veto(c.book, moment, moment, at), "MARKET_MINUTE_EVIDENCE")
        self.assertIsNone(window_veto(c.book, END + MINUTE, END + MINUTE, at))
        self.assertIsNone(window_veto(c.book, end, end, at))
        self.assertEqual(c.engine._samples(SETTINGS, at), [])
        self.assertEqual(list(c.engine._observed(SETTINGS, at)), [])
        self.assertEqual(project(c.book, at, symbol="AAA", day=DAY, slot=0)["status"], "mature")

    def test_conflict_targets_only_the_original_minute_during_final_commit(self):
        from trading_system.runtime.minute_resume import window_veto

        previous = decode(self.lines()[0])
        self.deliver()
        end = END + MINUTE
        self.append(*self.lines(end))
        self.assertIsNone(self.c.poll(end))
        self.c.observe(end)
        put = self.c.engine.feed.put

        def interleave(item, **kw):
            put(item, **kw)
            if item["symbol"] == "CCC":
                self.append(canonical(dict(previous, volume=previous["volume"] + 1)) + b"\n")

        with patch.object(self.c.engine.feed, "put", side_effect=interleave):
            result = self.c.poll(end, 3)
        self.assertEqual(result["reason_codes"], ["STREAM_CONFLICT"])
        self.assertEqual(self.c.book.verify()["inputs"], 3)
        self.reopen()
        at = (end + 4 * SECOND).isoformat()
        self.assertEqual(window_veto(self.c.book, END, END, at), "MARKET_MINUTE_CONFLICT")
        self.assertIsNone(window_veto(self.c.book, end, end, at))

    def test_two_different_new_bars_do_not_invalidate_the_previous_close(self):
        self.deliver()
        current = self.lines(END + MINUTE)
        self.append(*current, canonical(dict(decode(current[0]), volume=101)) + b"\n")
        result = self.c.poll(END + MINUTE)
        self.assertEqual(result["reason_codes"], ["STREAM_CONFLICT"])
        self.assertNotIn("conflicting_end", result)
        self.assertIsNone(self.c.book.latest("minute_veto", result["as_of"]))

    def _at_settlement(self, *, late=False, repeat=False, conflict=False):
        self.separate()
        c = self.c
        c.book.select(et(DAY, "00:00").isoformat(), **SETTINGS)
        base.fill(c.engine, n=0)
        c.engine.run(through=et(DAY, "09:30").isoformat())
        for i in range(8):
            end = END + i * MINUTE
            a, b, d = self.lines(end)
            for key, line in zip(base.KEYS, (a, b, d)):
                self.append(line, path=self.files[key])
            self.assertIsNone(c.poll(end))
            c.observe(end)
            self.assertEqual(c.poll(end, 3)["rows"], 3)
            if i == 7:
                # One tick within the original high/low, after independent receipt.
                value = decode(a)
                value["close"] -= 0.001
                tail = repeat if isinstance(repeat, bytes) else a if repeat else canonical(value) + b"\n"
                self.append(tail, path=self.files["AAA"])
                self.reopen()
                if late:
                    from trading_system.runtime.outcomes import settle_minutes

                    overdue = (end + MINUTE + 10 * SECOND).isoformat()
                    c.book.once(
                        "late-settlement", overdue, lambda: settle_minutes(c.book, c.engine.feed, overdue)
                    )
                    return project(c.book, overdue, symbol="AAA", day=DAY, slot=0)
            at = (end + 8 * SECOND).isoformat()
            c.engine.run(through=at)
        record = project(c.book, at, symbol="AAA", day=DAY, slot=0)
        fresh = project(c.book, at, symbol="AAA", day=DAY, slot=3)
        if repeat and not conflict:
            self.assertEqual(fresh["status"], "pending")
        else:
            self.assertEqual(fresh["status"], "stopped")
            self.assertIn("MARKET_MINUTE_CONFLICT", fresh["gaps"])
            self.files["AAA"].write_bytes(self.files["AAA"].read_bytes()[: -len(tail)])
            self.reopen()
            later = (end + 3 * MINUTE).isoformat()
            c.engine.run(through=later)
            self.assertEqual(c.book.verify()["labels"], 0)
            self.assertEqual(
                project(c.book, later, symbol="AAA", day=DAY, slot=0)["reason"], "MARKET_MINUTE_CONFLICT"
            )
        return record

    def test_late_conflict_withholds_current_issue_and_settlement_across_restarts(self):
        row = self._at_settlement()
        self.assertEqual(row["reason"], "MARKET_MINUTE_CONFLICT")
        self.assertIsNone(row["points"][0]["actual_bps"])
        self.assertTrue(row["prediction_ref"])

    def test_late_settlement_after_sleep_still_checks_the_end_price(self):
        row = self._at_settlement(late=True)
        self.assertEqual(row["reason"], "MARKET_MINUTE_CONFLICT")
        self.assertIsNone(row["points"][0]["actual_bps"])

    def test_identical_line_after_receipt_keeps_prediction_and_correct_label(self):
        row = self._at_settlement(repeat=True)
        self.assertEqual(row["status"], "mature")
        self.assertAlmostEqual(row["points"][0]["actual_bps"], 10000 * log(75.14 / 75.02), places=9)

    def test_late_dispute_removes_only_dependent_rows_from_the_next_fit(self):
        self._at_settlement(repeat=True)
        end = END + 7 * MINUTE
        old = decode(self.lines(end)[0])
        self.append(canonical(dict(old, volume=old["volume"] + 1)) + b"\n", path=self.files["AAA"])
        result = self.c.poll(end + MINUTE)
        self.assertEqual(result["reason_codes"], ["STREAM_CONFLICT"])
        self.reopen()
        engine = self.c.engine
        seen = instant(result["as_of"])
        for when, expected, samples in (
            (seen - SECOND, [0, 1, 2, 3], [0]),
            (seen, [0, 1, 2], []),
            (seen - SECOND, [0, 1, 2, 3], [0]),
        ):
            cutoff = when.isoformat()
            self.assertEqual([f["slot"] for f in engine._observed(SETTINGS, cutoff)], expected)
            self.assertEqual([r["slot"] for r in engine._samples(SETTINGS, cutoff)], samples)
        from trading_system.runtime import desk

        dashboard = desk.project(self.c.book, at=seen.isoformat())
        self.assertEqual(dashboard["slot_status"]["state"], "STOPPED")
        self.assertIsNone(dashboard["live"]["prediction"]["mean_bps"])
        self.assertIsNone(dashboard["live"]["frozen"])
        self.assertFalse(dashboard["live"]["factors"])
        self.assertIn("MARKET_MINUTE_CONFLICT", dashboard["live"]["prediction"]["gaps"])
        archive = desk.project(self.c.book, at=seen.isoformat(), day=DAY, slot=3)
        self.assertIsNotNone(archive["live"]["prediction"]["mean_bps"])
        first = project(self.c.book, seen.isoformat(), symbol="AAA", day=DAY, slot=0)
        self.assertEqual(first["status"], "mature")
        self.assertAlmostEqual(first["points"][0]["actual_bps"], 10000 * log(75.14 / 75.02), places=9)

    def test_previous_close_retry_after_receipt_is_honored_through_next_minute(self):
        previous = self.lines(END + 6 * MINUTE)[0]
        result = self._at_settlement(repeat=previous)
        self.assertEqual(result["status"], "mature")
        self.assertAlmostEqual(result["points"][0]["actual_bps"], 10000 * log(75.14 / 75.02), places=9)
        self.reopen()
        end = END + 8 * MINUTE
        for key, raw in zip(base.KEYS, self.lines(end)):
            self.append(raw, path=self.files[key])
        self.assertIsNone(self.c.poll(end))
        self.c.observe(end)
        next_row = self.c.poll(end, 3)
        self.assertEqual((next_row["rows"], next_row["stream"]["duplicates"]), (3, 1))
        self.assertEqual(self.c.book.verify()["imports"], 9)
        # A fresh retry of that old minute, even with identical bytes, now falls
        # outside the previous-minute policy and cannot use the old allowance.
        self.append(previous, path=self.files["AAA"])
        self.assertEqual(self.tick(end + MINUTE)["reason_codes"], ["STREAM_INTERVAL"])

    def test_observed_retry_cannot_be_replaced_before_next_minute(self):
        previous = self.lines(END + 6 * MINUTE)[0]
        self._at_settlement(repeat=previous)
        self.reopen()
        self.files["AAA"].write_bytes(self.files["AAA"].read_bytes()[: -len(previous)])
        self.assertEqual(self.tick(END + 8 * MINUTE)["reason_codes"], ["STREAM_TAIL_CHANGED"])
        self.assertEqual(self.c.book.verify()["labels"], 1)

    def test_previous_retry_during_final_import_skips_only_the_checked_bytes(self):
        previous = self.lines()[1]
        self.deliver()
        end = END + MINUTE
        self.append(*self.lines(end))
        self.assertIsNone(self.c.poll(end))
        self.c.observe(end)
        put = self.c.engine.feed.put

        def interleave(item, **kw):
            put(item, **kw)
            if item["symbol"] == "CCC":
                self.append(previous)

        with patch.object(self.c.engine.feed, "put", side_effect=interleave):
            row = self.c.poll(end, 3)
        self.assertEqual(row["rows"], 3)
        self.reopen()
        self.assertEqual(self.deliver(end + MINUTE)["stream"]["duplicates"], 1)

    def test_newly_seen_old_minute_is_not_an_authorized_prefix(self):
        previous = self.lines()[1]
        self.deliver()
        self.deliver(END + MINUTE)
        self.append(previous, *self.lines(END + 2 * MINUTE))
        self.assertEqual(self.tick(END + 2 * MINUTE)["reason_codes"], ["STREAM_INTERVAL"])

    def test_changed_previous_close_after_receipt_vetoes_current_issue(self):
        previous = decode(self.lines(END + 6 * MINUTE)[0])
        previous["volume"] += 1
        row = self._at_settlement(repeat=canonical(previous) + b"\n", conflict=True)
        self.assertEqual(row["reason"], "MARKET_MINUTE_CONFLICT")
        self.assertIsNone(row["points"][0]["actual_bps"])

    def test_wrong_file_never_fills_another_role(self):
        self.separate()
        a, b, d = self.lines()
        for path, line in zip(self.files.values(), (a, d, b)):
            self.append(line, path=path)
        self.assertEqual(self.c.poll()["reason_codes"], ["STREAM_SCOPE"])
        self.assertFalse(list(self.c.exports.glob("*.json")))
        self.assertEqual(self.c.book.verify()["imports"], 0)

    def test_late_leg_and_overwritten_partial_never_form_a_complete_minute(self):
        self.separate()
        a, b, d = self.lines()
        self.append(a, path=self.files["AAA"])
        self.append(d, path=self.files["CCC"])
        self.assertIsNone(self.c.poll())
        self.assertEqual(self.c.poller.notice["waiting_roles"], ["market_index"])
        self.files["AAA"].write_bytes(a.replace(b"75.0", b"74.0", 1))
        self.assertEqual(self.tick(delay=3)["reason_codes"], ["STREAM_TAIL_CHANGED"])
        self.files["AAA"].write_bytes(a)
        result = self.c.poll(delay=10.3)
        self.assertEqual(result["last_wait"]["waiting_roles"], ["market_index"])
        self.append(b, path=self.files["BBB"])
        self.reopen()
        self.assertIsNone(self.c.poll(delay=11))
        self.assertEqual(self.c.book.verify()["inputs"], 0)

    def test_separate_streams_detect_layout_switch_and_old_leg_edit_on_restore(self):
        from trading_system.runtime.minute_resume import RestoredMinutes

        self.separate()
        for path, line in zip(self.files.values(), self.lines()):
            self.append(line, path=path)
        self.assertIsNone(self.c.poll())
        self.c.observe()
        self.assertEqual(self.c.poll(delay=3)["rows"], 3)
        self.reopen()
        at = (END + 5 * SECOND).isoformat()

        def gap():
            return RestoredMinutes(self.c.engine.feed).gap(SETTINGS, at, DAY, END)

        self.assertIsNone(gap())
        (self.c.home / "minute-producer.json").write_bytes(canonical({DAY: self.c.profile}))
        self.assertEqual(gap(), "MARKET_MINUTE_EVIDENCE")
        self.assertEqual(self.tick(END + MINUTE)["reason_codes"], ["STREAM_LAYOUT_CHANGED"])
        self.separate()
        self.reopen()
        path = self.files["BBB"]
        path.write_bytes(b" " + path.read_bytes()[1:])
        self.assertEqual(gap(), "MARKET_MINUTE_EVIDENCE")
        self.assertEqual(self.tick(END + MINUTE)["reason_codes"], ["STREAM_PREFIX_CHANGED"])
        self.assertEqual(self.c.book.verify()["imports"], 1)

    def test_poll_at_slot_reads_receipt_seen_after_the_throttle_started(self):
        c = self.c
        c.book.select(et(DAY, "00:00").isoformat(), **SETTINGS)
        base.fill(c.engine, n=0)
        c.engine.run(through=et(DAY, "09:30").isoformat())
        self.deliver(END)
        end = END + MINUTE
        self.append(*self.lines(end))
        self.assertIsNone(c.poll(end))
        self.assertIsNone(c.poll(end, 7.95))
        c.observe(end, verified_at=(end + 7.98 * SECOND).isoformat())
        self.assertIsNone(c.poll(end, 7.99))
        self.assertEqual(c.poller.last, end + 7.95 * SECOND)
        result = c.poll(end, 8)
        self.assertIsNotNone(result)
        self.assertEqual(result["rows"], 3)
        self.assertEqual(result["producer"]["elapsed_ms"], 8000)
        self.assertIsNone(c.poll(end, 8.01))
        at = (end + 8 * SECOND).isoformat()
        c.engine.run(through=at)
        point = project(c.book, at, symbol="AAA", day=DAY, slot=0)
        self.assertEqual(point["status"], "pending")
        self.assertIsNone(point["points"][0]["actual_bps"])
        self.assertEqual(c.book.verify()["imports"], 2)

    def test_incomplete_line_out_of_order_retry_and_resume(self):
        a, b, c = self.lines()
        self.append(c, c, a, b[:-5])
        self.assertEqual(self.tick()["reason_codes"], ["STREAM_INCOMPLETE_LINE"])
        self.assertFalse(list(self.c.exports.glob("*.json")))
        self.append(b[-5:])
        self.assertIsNone(self.c.poll(delay=1.5))
        paths = {key: self.c.exports / (base.prefix(END) + "." + key + ".json") for key in base.KEYS}
        self.assertEqual([p.read_bytes() for p in paths.values()], [a, b, c])
        original = [p.stat().st_mtime_ns for p in paths.values()]
        self.reopen()
        self.c.observe()
        result = self.c.poll(delay=3)
        self.assertEqual(result["status"], "MINUTE_ONLY", result)
        self.assertEqual(result["stream"]["duplicates"], 1)
        self.assertEqual(result["stream"]["digest"], digest(c + c + a + b))
        self.assertEqual(instant(result["producer"]["last_received_at"]), END + 1.5 * SECOND)
        self.assertEqual(instant(result["stream"]["last_read_at"]), END + 3 * SECOND)
        self.assertEqual(original, [p.stat().st_mtime_ns for p in paths.values()])
        self.assertIsNone(self.c.poll(delay=4))
        self.assertEqual(self.c.book.verify()["inputs"], 3)
        self.assertEqual(self.deliver(END + MINUTE, b, c)["stream"]["duplicates"], 2)

    def test_unchanged_current_prefix_only_reads_prior_range_after_restart(self):
        self.deliver()
        previous = self.deliver(END + MINUTE)["stream"]
        self.reopen()
        with patch.object(minute_stream.os, "pread", wraps=os.pread) as pread, patch.object(
            os, "listdir", side_effect=AssertionError("no scans")
        ):
            self.deliver(END + 2 * MINUTE)
        self.assertTrue(pread.called)
        self.assertEqual({c.args[2] for c in pread.call_args_list}, {previous["start"], previous["stop"]})
        self.assertGreater(previous["start"], 0)

    def test_poll_crossing_deadline_keeps_only_the_last_observation_from_this_minute(self):
        self.append(*self.lines()[:2])
        self.assertIsNone(self.c.poll(delay=1))
        self.assertEqual(self.c.poller.notice["reason_codes"], ["STREAM_INCOMPLETE_MINUTE"])
        self.append(self.lines()[2])
        self.assertIsNone(self.c.poll(delay=9.90))
        final = self.c.poll(delay=10.35)
        self.assertEqual(final["reason_codes"], ["LATE_MINUTE"])
        previous = final["last_wait"]
        self.assertEqual(previous["reason_codes"], ["MINUTE_VERIFICATION_PENDING"])
        self.assertEqual(instant(previous["as_of"]), END + 9.9 * SECOND)
        self.assertEqual(instant(previous["end"]), END)
        self.reopen()
        self.assertEqual(self.c.book.latest("minute_pull", (END + 11 * SECOND).isoformat()), final)
        self.assertIsNone(self.c.poll(delay=11))
        self.assertNotIn("last_wait", self.c.poll(END + MINUTE, delay=10.35))
        self.assertEqual(self.c.book.verify()["imports"], 0)

    def test_partial_write_is_never_consumed_at_deadline(self):
        a, b, c = self.lines()
        self.append(a, b, c[:-1])
        self.assertIsNone(self.c.poll())
        final = self.c.poll(delay=10)
        self.assertEqual(final["reason_codes"], ["STREAM_INCOMPLETE_LINE", "MINUTE_DEADLINE"])
        self.append(b"\n")
        self.reopen()
        self.assertIsNone(self.c.poll(delay=11))
        self.append(*self.lines(END + MINUTE))
        self.assertEqual(self.c.poll(END + MINUTE)["reason_codes"], ["STREAM_GAP"])
        self.assertFalse(list(self.c.exports.glob("*.json")))
        self.assertEqual(self.c.book.verify()["inputs"], 0)

    def test_lost_tail_while_waiting_rejects_the_first_observation(self):
        a, b, c = self.lines()
        self.append(a, b)
        self.assertEqual(self.tick()["reason_codes"], ["STREAM_INCOMPLETE_MINUTE"])
        self.path.write_bytes(a + c)
        self.assertEqual(self.tick(delay=2)["reason_codes"], ["STREAM_TAIL_CHANGED"])
        self.assertFalse(list(self.c.exports.glob("*.json")))

    def test_conflict_does_not_overwrite_a_source_or_create_any_inputs(self):
        a, b, c = self.lines()
        conflicting = canonical(dict(decode(a), close=75.001)) + b"\n"
        self.append(a, b, c, conflicting)
        self.assertEqual(self.c.poll()["reason_codes"], ["STREAM_CONFLICT"])
        self.assertFalse(list(self.c.exports.glob("*.json")))
        self.assertEqual(self.c.book.verify()["inputs"], 0)

    def test_preexisting_split_record_is_never_replaced(self):
        a, b, c = self.lines()
        self.append(a, b, c)
        target = self.c.exports / (base.prefix(END) + ".CCC.json")
        base.store_new(target, c + b" ")
        self.assertEqual(self.c.poll()["reason_codes"], ["STREAM_EXPORT_CONFLICT"])
        self.assertEqual(target.read_bytes(), c + b" ")
        self.assertEqual(list(self.c.exports.glob("*.json")), [target])

    def test_no_manual_or_trusted_approval_inference(self):
        self.append(*self.lines())
        self.assertEqual(self.tick()["reason_codes"], ["MINUTE_VERIFICATION_PENDING"])
        self.assertFalse(list(self.c.root.glob("*.batch")))
        self.assertEqual(
            self.c.poll(delay=10)["reason_codes"], ["MINUTE_VERIFICATION_PENDING", "MINUTE_DEADLINE"]
        )
        self.assertEqual(self.c.book.verify()["inputs"], 0)

    def test_future_backfill_wrong_feed_or_changed_basis_never_exported(self):
        for update, reason in (
            (dict(is_backfill=True), "EXPORT_SCOPE"),
            (dict(fixture=False), "EXPORT_SCOPE"),
            (dict(kind="etf"), "EXPORT_SCOPE"),
            (dict(symbol="OUTSIDE"), "STREAM_SCOPE"),
            (dict(published_at=(END + 2 * SECOND).isoformat()), "EXPORT_CLOCK"),
            (dict(end=(END + MINUTE).isoformat()), "STREAM_INTERVAL"),
            (dict(adjustment_version="old"), "EXPORT_SCOPE"),
        ):
            with self.subTest(change=update):
                self.attach()
                self.path.write_bytes(b"".join(self.lines(AAA=update)))
                self.path.chmod(0o600)
                self.assertEqual(self.tick()["reason_codes"], [reason])
                self.assertFalse(list(self.c.exports.glob("*.json")))

    def test_next_receipt_does_not_certify_a_rewritten_open_or_settled_prefix(self):
        from trading_system.runtime import approved_settlement, minute_resume

        self.separate()
        c = self.c
        for i in range(2):
            end = END + i * MINUTE
            for key, raw in zip(base.KEYS, self.lines(end)):
                self.append(raw, path=self.files[key])
            self.assertIsNone(c.poll(end))
            c.observe(end)
            self.assertEqual(c.poll(end, 3)["rows"], 3)
        at = (end + 8 * SECOND).isoformat()
        day = c.engine.dates[DAY]
        self.assertIsNone(approved_settlement.endpoint_gap(c.book, day, at, settling=True))
        path = self.files["AAA"]
        first = path.read_bytes().splitlines(keepends=True)[0]
        row = decode(first)
        replacement = canonical(dict(row, open=row["close"], close=row["open"])) + b"\n"
        self.assertNotEqual(first, replacement)
        self.assertEqual(len(first), len(replacement))
        with path.open("r+b") as f:
            f.write(replacement)
        self.reopen()
        with patch.object(minute_stream.os, "pread", wraps=os.pread) as reads:
            self.assertEqual(minute_resume.stream_veto(c.book, END, at), "MARKET_MINUTE_EVIDENCE")
        self.assertTrue(reads.called)
        self.assertTrue(all(x.args[2] == 0 for x in reads.call_args_list))
        self.assertEqual(
            approved_settlement.endpoint_gap(c.book, day, at, settling=True), "MARKET_MINUTE_EVIDENCE"
        )

    def _rewritten_bar(self, index):
        from trading_system.runtime.outcomes import settle_minutes

        c = self.c
        c.book.select(et(DAY, "00:00").isoformat(), **SETTINGS)
        base.fill(c.engine, n=0)
        c.engine.run(through=et(DAY, "09:30").isoformat())
        for i in range(8):
            end = END + i * MINUTE
            self.deliver(end)
            if i < 7:
                c.engine.run(through=(end + 8 * SECOND).isoformat())
        at = (end + 8 * SECOND).isoformat()
        data = self.path.read_bytes()
        lines = data.splitlines(keepends=True)
        first = lines[3 * index]
        row = decode(first)
        changed = canonical(dict(row, open=row["close"], close=row["open"])) + b"\n"
        self.assertNotEqual(changed, first)
        self.assertEqual(len(changed), len(first))
        self.path.write_bytes(data.replace(first, changed, 1))
        c.book.once("test-settlement", at, lambda: settle_minutes(c.book, c.engine.feed, at))
        value = project(c.book, at, symbol="AAA", day=DAY, slot=0)
        self.assertEqual(value["reason"], "MARKET_MINUTE_EVIDENCE")
        self.assertIsNone(value["points"][0]["actual_bps"])
        self.assertTrue(value["prediction_ref"])
        self.path.write_bytes(data)
        self.reopen()
        later = (end + MINUTE).isoformat()
        c.book.once("test-again", later, lambda: settle_minutes(c.book, c.engine.feed, later))
        self.assertEqual(c.book.verify()["labels"], 0)

    def test_anchor_modified_after_issue_is_not_scored(self):
        self._rewritten_bar(1)

    def test_interior_modified_after_receipt_is_not_scored(self):
        self._rewritten_bar(4)

    def test_rotated_same_bytes_and_changed_last_minute_rejected(self):
        self.deliver()
        prior = self.path.read_bytes()
        self.reopen()
        self.path.write_bytes(prior[:-1])
        self.assertEqual(self.tick(END + MINUTE)["reason_codes"], ["STREAM_TRUNCATED"])
        self.path.write_bytes(prior.replace(b"75.0", b"74.0", 1))
        self.assertEqual(self.tick(END + MINUTE)["reason_codes"], ["STREAM_PREFIX_CHANGED"])
        self.path.rename(self.c.exports / "retired")
        self.append(prior, *self.lines(END + MINUTE))
        self.assertEqual(self.tick(END + MINUTE)["reason_codes"], ["STREAM_REPLACED"])
        self.assertEqual(self.c.book.verify()["imports"], 1)

    def test_owner_only_links_approvals_and_actual_clock(self):
        self.assertEqual(self.tick()["reason_codes"], ["STREAM_MISSING"])
        self.append(*self.lines())
        self.assertEqual(self.tick(delay=10.001)["reason_codes"], ["LATE_MINUTE"])
        self.path.chmod(0o644)
        self.assertEqual(self.tick()["reason_codes"], ["STREAM_FILE"])
        self.path.chmod(0o600)
        os.link(self.path, self.c.exports / "other")
        self.assertEqual(self.tick()["reason_codes"], ["STREAM_FILE"])
        self.assertFalse(list(self.c.exports.glob("*.json")))

    def test_stream_never_feeds_replay(self):
        replay = Book(self.c.home / "replay", "replay")
        self.addCleanup(replay.close)
        self.append(*self.lines())
        report = self.c.poller.producer.tick(
            Engine(replay, DAY, DAY), END, SETTINGS, root=self.c.root, approval_pin=self.c.pin
        )
        self.assertEqual(report["reason_codes"], ["COPY_SEALED_OBSERVATIONS"])
        self.assertFalse(list(self.c.exports.glob("*.json")))

    def test_clocked_export_without_verifier_never_gains_credit_after_restart(self):
        self.append(*self.lines())
        self.assertIsNone(self.c.poll())
        self.reopen()
        self.assertIsNone(self.c.poll(delay=3))
        self.assertFalse(list(self.c.root.glob("*.batch")))
        self.assertEqual(self.c.book.verify()["imports"], 0)

    def test_fully_formed_future_record_cannot_hide_behind_a_partial_line(self):
        a, b, _ = self.lines(AAA=dict(published_at=(END + 2 * SECOND).isoformat()))
        self.append(a, b[:12])
        self.assertEqual(self.c.poll()["reason_codes"], ["EXPORT_CLOCK"])
        self.assertFalse(list(self.c.exports.glob("*.json")))

    def test_incompatible_approval_stops_before_reading_the_stream(self):
        self.append(*self.lines())
        path = self.c.verifier / "opening.json"
        path.write_bytes(path.read_bytes() + b" ")
        with patch.object(minute_stream, "_tail", side_effect=AssertionError("read without approval")):
            self.assertEqual(self.c.poll()["reason_codes"], ["PRODUCER_OPENING_PIN"])
        self.assertFalse(list(self.c.exports.glob("*.json")))

    def test_late_capture_after_reading_must_not_export(self):
        self.append(*self.lines())
        times = [END + SECOND] * 2 + [END + 11 * SECOND] * 2
        with patch("trading_system.minute_intake._now", side_effect=times):
            self.assertEqual(self.tick()["reason_codes"], ["LATE_MINUTE"])
        self.assertFalse(list(self.c.exports.glob("*.json")))

    def test_publish_latency_counts_even_if_the_exports_are_already_visible(self):
        self.append(*self.lines())
        times = [END + SECOND] * 3 + [END + 11 * SECOND] * 2
        with patch("trading_system.minute_intake._now", side_effect=times):
            self.assertEqual(self.tick()["reason_codes"], ["LATE_MINUTE"])
        self.assertEqual(len(list(self.c.exports.glob("*.json"))), 3)
        self.assertFalse(list(self.c.root.glob("*.capture")))
        self.assertEqual(self.c.book.verify()["inputs"], 0)


def measure():
    """Optional local timing run, independent of the fast unit suite."""
    from statistics import median
    from time import perf_counter

    sample = Stream()
    times = {k: [] for k in ("capture", "witness_and_pull", "slot_or_settle")}
    try:
        sample.setUp()
        c = sample.c
        c.book.select(et(DAY, "00:00").isoformat(), **SETTINGS)
        base.fill(c.engine, n=0)
        c.engine.run(through=et(DAY, "09:30").isoformat())
        for i in range(210):
            end = END + i * MINUTE
            sample.append(*sample.lines(end))
            start = perf_counter()
            sample.assertIsNone(c.poll(end))
            middle = perf_counter()
            c.observe(end)
            sample.assertEqual(c.poll(end, 3)["rows"], 3)
            finish = perf_counter()
            times["capture"].append((middle - start) * 1000)
            times["witness_and_pull"].append((finish - middle) * 1000)
            if i % 2:
                c.engine.run(through=(end + 8 * SECOND).isoformat())
                times["slot_or_settle"].append((perf_counter() - finish) * 1000)
            if i == 99:
                sample.reopen()
                sample.assertIsNone(c.poll(end, 9))
        c.engine.run(through=et(DAY, "13:02").isoformat())
        counts = c.book.read("review", DAY)["counts"]
        sample.assertEqual(c.book.verify()["imports"], 210)
        sample.assertEqual([counts[k] for k in ("planned", "issued", "labeled")], [102] * 3)
        print("fixture: 210 synchronized minutes, 102 forecasts and labels")
        for k, rows in times.items():
            print(k, len(rows), "median_ms", round(median(rows), 2), "max_ms", round(max(rows), 2))
    finally:
        sample.doCleanups()


if __name__ == "__main__":
    measure()
