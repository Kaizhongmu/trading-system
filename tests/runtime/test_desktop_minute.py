"""Desktop launch through the normal polling loop with a disposable fixture and a virtual clock."""
from math import log
from pathlib import Path
import shlex
import sys
from unittest import TestCase
from unittest.mock import Mock, patch

import test_minute_stream as source
from trading_system.runtime import __main__ as cli, service, workspace
from trading_system.runtime.book import Book
from trading_system.runtime.engine import Engine
from trading_system.runtime.result import project
from trading_system.runtime.clock import et

DAY, END, MINUTE, SECOND = source.DAY, source.END, source.MINUTE, source.SECOND
BASIC = "start-analysis.command"
STREAM = "start-minute-analysis.command"
SHADOW = "start-approved-shadow.command"
SOURCES = dict(subscription=True, public_filings=True, collect_originals=True,
               search_roles=["agent1", "agent2", "agent3", "learning"])


def command(name):
    path = Path(__file__).resolve().parents[2] / "desktop" / name
    assert path.stat().st_mode & 0o100
    (row,) = [line for line in path.read_text().splitlines() if line.startswith("./trade ")]
    args = shlex.split(row)
    assert args[-1] == "$@"
    return args[:-1]


def cold_start(name, home):
    args = command(name) + ["--root", str(home), "--archive", str(home / "unavailable")]
    # The detached service is invoked synchronously below. No external source or real port here.
    ready = dict(
        reader=True,
        automatic_daily=True,
        minute_stream=name != BASIC,
        prior_producer=name == SHADOW,
        feature_producer=name == SHADOW,
        approved_shadow=name == SHADOW,
        **SOURCES,
    )
    with patch.object(cli, "contact", side_effect=[None, ready]), patch.object(cli, "show"), patch.object(
        cli.subprocess, "Popen"
    ) as process, patch.object(cli.time, "sleep"), patch.object(sys, "argv", args):
        process.return_value.poll.return_value = None
        cli.main()
        service_command = process.call_args.args[0]
    with patch.object(sys, "argv", service_command[3:]), patch.object(cli, "serve") as serve:
        cli.main()
    return serve.call_args


def run_clock(
    sample,
    name,
    *,
    witness=True,
    missing=False,
    cross=False,
    late=False,
    recover_opening=False,
    separate=False
):
    """Only source traffic and wall time are supplied here. The service drives every tick."""
    c = sample.c
    home = c.home
    if separate:
        sample.separate()
    invocation = cold_start(name, home)
    if missing:
        (home / "minutes.json").rename(home / "withheld.json")
    c.book.close()
    c.book = Book(home / "fixture", "fixture")
    c.book.select(et(DAY, "00:00").isoformat(), **source.SETTINGS)
    c.engine = Engine(c.book, DAY, source.base.LAST)
    source.base.fill(c.engine, n=0)
    c.engine.run(through=et(DAY, "09:30").isoformat())
    now = END - MINUTE
    frames = {}
    if recover_opening:
        opening = c.verifier / "opening.json"
        waiting = c.verifier / "waiting"
        opening.rename(waiting)
        now -= 10 * SECOND

    def arrivals():
        if recover_opening:
            waiting.rename(opening)
            yield END - MINUTE
        for i in range(8):
            end = END + i * MINUTE
            if separate:
                a, b, d = sample.lines(end)
                sample.append(a, path=sample.files["AAA"])
                sample.append(b, path=sample.files["BBB"])
                yield end + SECOND / 2
                sample.append(d, path=sample.files["CCC"])
            else:
                sample.append(*sample.lines(end))
            yield end + SECOND
            if cross and witness and i == 1:
                # The loop starts before dispatch and crosses it during other work.
                yield end + 7.95 * SECOND
                if late:
                    c.observe(end, verified_at=(end + 8.1 * SECOND).isoformat())
                    yield end + 8.5 * SECOND
                continue
            if witness and name != BASIC and not missing:
                # A withheld first minute leaves no later capture to witness.
                if (c.root / (source.base.prefix(end) + ".capture")).is_file():
                    c.observe(end)
            yield end + 3 * SECOND
            yield end + 8 * SECOND
            if not witness:
                yield end + 10 * SECOND

    times = arrivals()

    def server(*args, stopped, notify, runtime, **kwargs):
        def advance(_):
            nonlocal now
            if runtime["status"] == "fault":
                stopped.set()
                return
            frames[now] = runtime.copy()
            tick = next(times, None)
            if tick is None:
                stopped.set()
            else:
                now = tick
                c.m3.now.return_value = now

        notify.wait = advance
        return Mock()

    def engine(book, first, last, *, intake, clock, shadow):
        # The fixture uses scheduled timestamps. Real clock mode rejects fixture rows.
        return Engine(book, first, last, shadow=shadow)

    poll = source.base.MinutePoll.tick

    def receive(bridge, engine, current, settings):
        nonlocal now
        result = poll(bridge, engine, current, settings)
        if cross and witness and current == END + MINUTE + 7.95 * SECOND:
            if not late:
                c.observe(END + MINUTE, verified_at=(END + MINUTE + 7.98 * SECOND).isoformat())
            now = END + MINUTE + 8 * SECOND
            c.m3.now.return_value = now
        return result

    clock = lambda: now
    with patch.object(source.base.MinutePoll, "tick", receive), patch.object(
        service, "now", side_effect=clock
    ), patch.object(workspace, "now", side_effect=clock), patch.object(
        service.signal, "signal"
    ), patch.object(
        service, "Book", return_value=c.book
    ), patch.object(
        service, "server", side_effect=server
    ), patch.object(
        service, "Engine", side_effect=engine
    ), patch.object(
        service, "intake"
    ), patch.object(
        service, "_dispatch"
    ), patch(
        "trading_system.runtime.subscription.preflight", side_effect=AssertionError("unexpected call")
    ), patch(
        "trading_system.runtime.brief_material.NightIntake.tick", return_value=False
    ), patch(
        "trading_system.runtime.daily_refresh.DailyRefresh.request", side_effect=AssertionError("unexpected fetch")
    ), patch(
        "trading_system.runtime.daily_refresh.complete_refresh", return_value=True
    ):
        service.serve(*invocation.args, **invocation.kwargs)
    c.book = Book(home / "fixture", "fixture")
    assert not c.book.latest("fault", now.isoformat()), c.book.latest("fault", now.isoformat())
    assert now >= END + 7 * MINUTE + 8 * SECOND
    return frames


class Desktop(TestCase):
    def setUp(self):
        self.sample = source.Stream()
        self.addCleanup(self.sample.doCleanups)
        self.sample.setUp()
        self.c = self.sample.c

    def test_existing_worker_must_not_claim_unrequested_features_or_be_restarted(self):
        for name in (STREAM, SHADOW):
            active = dict(reader=True, automatic_daily=True, minute_stream=name == SHADOW)
            with patch.object(cli, "contact", return_value=active) as call, patch.object(
                cli, "show"
            ) as report, patch.object(cli.subprocess, "Popen") as process, patch.object(
                sys, "argv", command(name) + ["--root", str(self.c.home)]
            ):
                with self.assertRaises(SystemExit) as err:
                    cli.main()
                self.assertEqual(err.exception.code, 2)
                self.assertIn(
                    "minute_stream" if name == STREAM else "feature_producer",
                    report.call_args.args[0]["inactive"],
                )
                process.assert_not_called()
                self.assertEqual(call.call_count, 1)
                self.assertTrue(call.call_args.kwargs["ready"])
        self.assertEqual(
            {k for k, v in cold_start(SHADOW, self.c.home).kwargs.items() if v},
            {"fetch", "reader", "stream", "features", "drafts", "approved_shadow",
             "subscription", "search_roles", "filings", "originals"},
        )

    def test_basic_desktop_requires_daily_and_reader_without_altering_a_running_worker(self):
        for missing in ({"reader", "automatic_daily"}, {"reader"}, {"automatic_daily"}, set()):
            ready = {key: key not in missing for key in ("reader", "automatic_daily", "minute_stream")}
            ready.update(SOURCES)
            with self.subTest(missing=missing), patch.object(
                cli, "contact", return_value=ready
            ) as call, patch.object(cli, "show") as report, patch.object(
                cli.subprocess, "Popen"
            ) as process, patch.object(
                sys, "argv", command(BASIC) + ["--root", str(self.c.home)]
            ):
                if missing:
                    with self.assertRaises(SystemExit) as failed:
                        cli.main()
                    self.assertEqual(failed.exception.code, 2)
                    self.assertEqual(set(report.call_args.args[0]["inactive"]), missing)
                else:
                    cli.main()
                    self.assertNotIn("inactive", report.call_args.args[0])
                    self.assertTrue(report.call_args.args[0]["status"]["minute_stream"])
                process.assert_not_called()
                self.assertEqual(call.call_count, 1)
                self.assertTrue(call.call_args.kwargs["ready"])
        self.assertEqual(
            {k for k, v in cold_start(BASIC, self.c.home).kwargs.items() if v},
            {"fetch", "reader", "subscription", "search_roles", "filings", "originals"},
        )

    def test_default_stays_off_despite_complete_input_files(self):
        frames = run_clock(self.sample, BASIC)
        self.assertFalse(frames[max(frames)]["minute_bridge"])
        self.assertEqual(len(self.sample.path.read_bytes().splitlines()), 24)
        self.assertEqual(self.c.book.verify()["imports"], 0)
        self.assertEqual(
            project(self.c.book, max(frames).isoformat(), symbol="AAA", day=DAY, slot=0)["status"],
            "stopped",
        )

    def test_minute_start_writes_prediction_and_mature_label_only_after_independent_receipt(self):
        frames = run_clock(self.sample, STREAM)
        self.assertEqual(frames[END - MINUTE]["minute_notice"]["missing"], [])
        self.assertEqual(frames[END - MINUTE]["minute_notice"]["stage"], "waiting_bars")
        self.assertEqual(
            frames[END + SECOND]["minute_notice"]["reason_codes"], ["MINUTE_VERIFICATION_PENDING"]
        )
        self.assertIsNone(frames[END + 3 * SECOND]["minute_notice"])
        self.assertFalse(frames[max(frames)]["approved_shadow"])
        self.assertEqual(self.c.book.verify()["imports"], 8)

        def view(at):
            return project(self.c.book, at.isoformat(), symbol="AAA", day=DAY, slot=0)

        earlier = view(END + MINUTE + 8 * SECOND)
        self.assertEqual(earlier["status"], "pending")
        self.assertIsNone(earlier["points"][0]["actual_bps"])
        final = view(max(frames))
        self.assertEqual(final["status"], "mature")
        self.assertEqual(final["prediction_ref"], earlier["prediction_ref"])
        point = final["points"][0]
        self.assertAlmostEqual(point["actual_bps"], 10000 * log(75.14 / 75.02), places=9)
        self.assertAlmostEqual(
            point["model"]["error_bps"], point["actual_bps"] - point["model"]["mean_bps"], places=9
        )

    def test_three_tails_use_the_same_scheduler_and_need_the_last_index(self):
        frames = run_clock(self.sample, STREAM, separate=True)
        self.assertEqual(frames[END + SECOND / 2]["minute_notice"]["waiting_roles"], ["sector_index"])
        self.assertEqual(
            frames[END + SECOND]["minute_notice"]["reason_codes"], ["MINUTE_VERIFICATION_PENDING"]
        )
        final = project(self.c.book, max(frames).isoformat(), symbol="AAA", day=DAY, slot=0)
        self.assertEqual(final["status"], "mature")
        self.assertAlmostEqual(final["points"][0]["actual_bps"], 10000 * log(75.14 / 75.02), places=9)
        self.assertEqual(self.c.book.verify()["imports"], 8)

    def test_restored_index_holds_survive_the_first_minute_and_stop_labels(self):
        configure = source.base.Producer.configure
        for key in ("BBB", "CCC", "ZZZ"):
            with self.subTest(key=key):
                sample = source.Stream()
                self.addCleanup(sample.doCleanups)
                held = {"global": None, "instruments": {key: ["HELD"]}}
                with patch.object(source.base.Producer, "configure", lambda c: configure(c, guard=held)):
                    sample.setUp()
                frames = run_clock(sample, STREAM)
                book = sample.c.book
                first = book.latest("minute_pull", (END + 4 * SECOND).isoformat())
                pre = frames[END - MINUTE]["minute_notice"]
                final = project(book, max(frames).isoformat(), symbol="AAA", day=DAY, slot=0)
                if key == "ZZZ":
                    self.assertEqual(pre["stage"], "waiting_bars")
                    self.assertEqual(first["rows"], 3)
                    self.assertEqual(book.verify()["imports"], 8)
                    self.assertEqual(final["status"], "mature")
                else:
                    self.assertEqual(pre["reason_codes"], ["OPENING_HOLD"])
                    self.assertEqual(first["reason_codes"], ["GLOBAL_GUARD"])
                    self.assertEqual(first["rows"], 0)
                    last = book.latest("minute_pull", max(frames).isoformat())
                    self.assertEqual(last["reason_codes"], ["GLOBAL_GUARD"])
                    self.assertEqual(book.verify()["imports"], 0)
                    self.assertEqual(final["status"], "stopped")

    def test_normal_desktop_refresh_recovers_the_opening_before_first_close(self):
        frames = run_clock(self.sample, STREAM, recover_opening=True)
        before = frames[END - MINUTE - 10 * SECOND]["minute_notice"]
        self.assertEqual(before["reason_codes"], ["PRODUCER_OPENING_MISSING_OR_UNSAFE"])
        self.assertEqual(frames[END - MINUTE]["minute_notice"]["stage"], "waiting_bars")
        self.assertEqual(self.c.book.verify()["imports"], 8)
        result = project(self.c.book, max(frames).isoformat(), symbol="AAA", day=DAY, slot=0)
        self.assertEqual(result["status"], "mature")

    def test_service_crossing_slot_after_last_poll_reads_the_actual_receipt(self):
        frames = run_clock(self.sample, STREAM, cross=True)
        moment = END + MINUTE + 8 * SECOND
        self.assertIsNone(frames[moment]["minute_notice"])
        receipt = self.c.book.latest("minute_pull", moment.isoformat())
        self.assertEqual(receipt["producer"]["elapsed_ms"], 8000)
        self.assertEqual(receipt["rows"], 3)
        self.assertEqual(self.c.book.verify()["imports"], 8)
        earlier = project(self.c.book, moment.isoformat(), symbol="AAA", day=DAY, slot=0)
        self.assertEqual(earlier["status"], "pending")
        self.assertIsNone(earlier["points"][0]["actual_bps"])
        final = project(self.c.book, max(frames).isoformat(), symbol="AAA", day=DAY, slot=0)
        self.assertEqual(final["status"], "mature")
        self.assertEqual(final["prediction_ref"], earlier["prediction_ref"])
        self.assertAlmostEqual(final["points"][0]["actual_bps"], 10000 * log(75.14 / 75.02), places=9)

    def test_check_arriving_after_dispatch_cannot_reopen_a_stopped_slot(self):
        frames = run_clock(self.sample, STREAM, cross=True, late=True)
        moment = END + MINUTE + 8 * SECOND
        self.assertEqual(frames[moment]["minute_notice"]["reason_codes"], ["MINUTE_VERIFICATION_PENDING"])
        self.assertEqual(self.c.book.verify()["imports"], 8)
        for at in (moment, max(frames)):
            point = project(self.c.book, at.isoformat(), symbol="AAA", day=DAY, slot=0)
            self.assertEqual(point["status"], "stopped")

    def test_stream_request_without_daily_permission_never_reads_raw_rows(self):
        frames = run_clock(self.sample, STREAM, missing=True)
        self.assertEqual(frames[END - MINUTE]["minute_notice"]["missing"], ["minutes.json"])
        self.assertEqual(self.c.book.verify()["imports"], 0)
        last = self.c.book.latest("minute_pull", max(frames).isoformat())
        self.assertEqual(last["status"], "NO_APPROVED_MINUTE_SOURCE")
        self.assertFalse(list(self.c.exports.glob("*.json")))

    def test_supplied_lines_never_replace_the_independent_check(self):
        frames = run_clock(self.sample, STREAM, witness=False)
        self.assertEqual(self.c.book.verify()["imports"], 0)
        first = self.c.book.latest("minute_pull", (END + 10 * SECOND).isoformat())
        self.assertIn("MINUTE_VERIFICATION_PENDING", first["reason_codes"])
        self.assertIn("MINUTE_DEADLINE", first["reason_codes"])
        self.assertIsNone(frames[END + 10 * SECOND]["minute_notice"])
