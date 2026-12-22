"""Offline shortlist boundary checks. Positions are the only returned identities."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from itertools import chain, repeat
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic
import unittest
from unittest.mock import patch

from trading_system import __main__ as cli


LOCAL_CLOCK = sys.platform == "darwin" and sys.version_info < (3, 10)
UNAVAILABLE = ("shortlist requires macOS Python 3.10+ across processes. "
               "Use HeadlineReview in the original process.\n")


def packet(start):
    plan = dict(origin="a", channel="apple_news", publisher="p", query="q",
                state_ref="s", window_ref="w", tab_ref="tab")
    common = dict(window_ref="w", tab_ref="tab", frontmost=True, publisher="p", query="q")
    card = dict(publisher="p", title="private-marker", target_ref="r", version_ref="v")
    plans = [plan, dict(plan, origin="b")]
    screens = [dict(search_view=dict(common, surface="search", query_focused=True),
                    view=dict(common, surface="results", screen_ref=ref),
                    cards=[card.copy()]) for ref in ("x", "y")]
    return dict(plans=plans, approved=[p.copy() for p in plans], source_started={"p": start},
                batch_started=start, source_seconds=300, batch_seconds=3600, retries=1,
                screens=screens, verified=[["p", "private-marker", "r", "v"]])


def encode(data):
    return json.dumps(data).encode()


def command(raw):
    root = Path(__file__).resolve().parents[2]
    return subprocess.run([sys.executable, "-B", "-S", "-m", "trading_system", "shortlist"],
                          cwd=root, env=dict(os.environ, PYTHONPATH=str(root / "src")),
                          input=raw, capture_output=True, check=False)


class ShortlistTests(unittest.TestCase):
    def test_process_uses_only_a_shared_clock_domain(self):
        data = encode(packet(monotonic()))
        self.assertEqual(cli.shortlist(data)["status"], "review")
        result = command(data)
        if LOCAL_CLOCK:
            self.assertEqual((result.returncode, result.stdout, result.stderr),
                             (1, b"", UNAVAILABLE.encode()))
            return
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        self.assertEqual(json.loads(result.stdout),
                         dict(offline_only=True, status="review", groups=[[[0, 0], [1, 0]]],
                              conflicts=[], delivered=False, coverage_verified=False,
                              foreground_halted=False))

    def test_process_rejects_unknown_fields_and_bad_json_without_echo(self):
        bad = packet(monotonic())
        bad["screens"][0]["cards"] = []
        bad["screens"][1]["cards"][0]["body"] = "private-marker"
        for raw in (encode(bad), b'{"a":"private-marker","a":1}', b'\xffprivate-marker',
                    encode(dict(packet(monotonic()), clock="private-marker"))):
            result = command(raw)
            self.assertEqual((result.returncode, result.stdout), (1, b""))
            expected = UNAVAILABLE.encode() if LOCAL_CLOCK else b"Invalid intake plan. No work dispatched.\n"
            self.assertEqual(result.stderr, expected)

    def test_unsupported_command_does_not_read_stdin(self):
        with patch.object(cli, "_SHARED_MONOTONIC", False), \
                patch.object(sys, "argv", ["x", "shortlist"]), patch.object(sys, "stdin") as inp, \
                redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr:
            with self.assertRaises(SystemExit) as error:
                cli.main()
            inp.buffer.read.assert_not_called()
        self.assertEqual((error.exception.code, stdout.getvalue(), stderr.getvalue()),
                         (1, "", UNAVAILABLE))

    def test_optional_proofs_and_late_collision(self):
        data = packet(monotonic())
        del data["verified"]
        report = cli.shortlist(encode(data))
        self.assertEqual(report["groups"], [[(0, 0)], [(1, 0)]])
        data["screens"][1]["cards"][0]["title"] = "other"
        report = cli.shortlist(encode(data))
        self.assertEqual(report["groups"], [])
        self.assertEqual(report["conflicts"], [(0, 0), (1, 0)])

    def test_reject_unplanned_positions_bad_types_and_clock_overrides(self):
        base = packet(monotonic())
        for field, bad in (("plans", "ab"), ("approved", "ab"), ("approved", []),
                           ("screens", "ab"), ("screens", base["screens"][:1]),
                           ("clock", 1), ("now", 1), ("batch_started", True),
                           ("source_started", {"p": "1"}), ("verified", "ab"),
                           ("verified", ["abcd"]), ("verified", [["a", "b", "c", " "]]),
                           ("verified", [["a", "b", "c", True]]),
                           ("verified", [["a", "b", "c"]])):
            with self.subTest(field=field), self.assertRaises(ValueError):
                cli.shortlist(encode(dict(base, **{field: bad})))
        for section, key, bad in (("plans", "title", "extra"), ("approved", "query", "Q"),
                                  ("screens", "view", "x"), ("screens", "cards", "text"),
                                  ("screens", "extra", "x"), ("view", "frontmost", 1),
                                  ("view", "body", "private-marker"), ("search_view", "query", 1)):
            data = packet(monotonic())
            row = data[section][0] if section in data else data["screens"][0][section]
            row[key] = bad
            with self.subTest(section=section, key=key), self.assertRaises(ValueError):
                cli.shortlist(encode(data))

    def test_no_partial_output_on_empty_wrong_or_expired_screen(self):
        for change, status in (("empty", "AX_MISMATCH"), ("window", "AX_MISMATCH"),
                               ("source", "SOURCE_TIMEOUT"), ("batch", "BATCH_TIMEOUT")):
            data = packet(1)
            if change == "empty":
                data["screens"][1]["cards"] = []
            if change == "window":
                data["screens"][1]["view"]["window_ref"] = "other"
            now = dict(source=301, batch=3601).get(change, 3)
            with patch.object(cli, "monotonic", return_value=now):
                report = cli.shortlist(encode(data))
            self.assertEqual(report, dict(offline_only=True, status=status, groups=[],
                                          foreground_halted=status == "AX_MISMATCH",
                                          conflicts=[], delivered=False, coverage_verified=False))

    @patch.object(cli, "_SHARED_MONOTONIC", True)
    def test_read_delay_cannot_hide_a_future_start(self):
        now = [10]
        data = packet(9)
        data["source_started"]["p"] = 11

        def read():
            now[0] = 12
            return encode(data)

        with patch.object(cli, "monotonic", side_effect=lambda: now[0]), \
                patch.object(sys, "argv", ["x", "shortlist"]), patch.object(sys, "stdin") as inp, \
                redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr:
            inp.buffer.read.side_effect = read
            with self.assertRaises(SystemExit) as error:
                cli.main()
        self.assertEqual((error.exception.code, stdout.getvalue()), (1, ""))
        self.assertEqual(stderr.getvalue(), "Invalid intake plan. No work dispatched.\n")

    def test_handoff_must_still_be_timely_and_monotonic(self):
        data = encode(packet(1))
        with patch.object(cli, "monotonic", return_value=10) as clock:
            self.assertEqual(cli.shortlist(data)["status"], "review")
        for last in (9, 301):
            times = chain(repeat(10, clock.call_count - 1), repeat(last))
            with patch.object(cli, "monotonic", side_effect=times):
                if last == 9:
                    with self.assertRaises(ValueError):
                        cli.shortlist(data)
                else:
                    report = cli.shortlist(data)
                    self.assertEqual((report["status"], report["groups"]), ("SOURCE_TIMEOUT", []))

    @patch.object(cli, "_SHARED_MONOTONIC", True)
    def test_encoding_time_is_part_of_the_cli_budget(self):
        raw = encode(packet(1))
        dumps = json.dumps
        for end in (301, 9):
            now = [10]

            def delayed(report):
                self.assertEqual(report["status"], "review")
                now[0] = end
                return dumps(report)

            with patch.object(cli, "monotonic", side_effect=lambda: now[0]), \
                    patch.object(cli.json, "dumps", side_effect=delayed), \
                    patch.object(sys, "argv", ["x", "shortlist"]), patch.object(sys, "stdin") as inp, \
                    redirect_stdout(StringIO()) as stdout, redirect_stderr(StringIO()) as stderr:
                inp.buffer.read.return_value = raw
                with self.assertRaises(SystemExit) as error:
                    cli.main()
            self.assertEqual((error.exception.code, stdout.getvalue()), (1, ""))
            self.assertEqual(stderr.getvalue(), "Invalid intake plan. No work dispatched.\n")
