"""A dry preflight cannot launch a review, infer permission or reorder the batch."""
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict, replace
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from unittest import TestCase
from unittest.mock import patch

from trading_system import __main__ as cli
from trading_system.ax_input import plan_input
from trading_system.screen_summary import screen_summary

if __package__:
    from .budget_probe import _requests
    from .test_screen_plan import FLAGS, request
else:
    from budget_probe import _requests
    from test_screen_plan import FLAGS, request


def encode(rows, *, approved=None, **extras):
    data = dict(FLAGS, independent=True, unstarted=True) | extras
    data["requests"] = list(map(asdict, rows))
    data["approved"] = list(map(asdict, rows if approved is None else approved))
    return json.dumps(data).encode()


def child(raw):
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run([sys.executable, "-B", "-S", "-m", "trading_system", "screen-plan"],
                            cwd=root, env={"PYTHONPATH": str(root / "src")},
                            input=raw, capture_output=True, check=False)
    return result.returncode, result.stdout, result.stderr


class PlanCommand(TestCase):
    def test_seven_sources_and_no_action_directly_from_the_approved_plan(self):
        raw = encode(_requests(), batch_ref="b")
        code, out, err = child(raw)
        self.assertEqual((code, err), (0, b""))
        report = json.loads(out)
        expected = screen_summary(_requests(), approved=_requests(), **(FLAGS | {"batch_ref": "b"}),
                                  independent=True, unstarted=True)
        self.assertEqual(report, json.loads(json.dumps(expected)))
        self.assertEqual((report["requests"], report["screens"], report["publishers"]), (42, 21, 7))
        self.assertFalse(report["authorized"] or report["delivered"] or report["coverage_verified"])

    def test_original_scroll_and_rescan_remain_joint_even_with_a_later_shared_name(self):
        initial = request("a", shared="alias")
        later = replace(initial, plan=replace(initial.plan, origin="b"))
        rows = (initial, later, request("c", "scroll", after="b"), request("d", "rescan"),
                request("e", publisher="next"), request("f"))
        raw = encode(rows)
        summary = plan_input(raw)
        self.assertEqual(summary["status"], "joint_required")
        self.assertEqual(summary["sources"], ())
        self.assertEqual([s["action"] for s in summary["steps"]],
                         ["search", "scroll", "rescan", "search", "search"])
        step = summary["steps"][1]
        self.assertEqual((step["after"], step["prior_screen"]), (1, 0))
        data = json.loads(encode(rows[:2]))
        data.pop("independent")
        data.pop("unstarted")
        self.assertEqual(plan_input(json.dumps(data).encode())["status"], "joint_required")

    def test_cli_permission_failure_identifies_only_the_first_known_original_position(self):
        rows = (request("a"), request("b", query="private-marker"))
        self.assertEqual(child(encode(rows, approved=rows[:1])),
                         (1, b"", b"SCREEN_PERMISSION at request 1. No work dispatched.\n"))
        self.assertEqual(child(encode(rows, approved=rows + (request("c"),))),
                         (1, b"", b"Invalid intake plan. No work dispatched.\n"))

    def test_no_partial_command_output_on_bad_declarations_and_extra_payload(self):
        rows = [request("a"), request("b")]
        good = encode(rows)
        for value in (encode(rows, independent=1), encode(rows, untouched=False),
                      encode(rows, unstarted=None), encode(rows, no_retries=0),
                      encode(rows, batch_started=0), encode(rows, body="private-marker"),
                      good.replace(b'"draft": true', b'"draft": true, "draft": true'),
                      good.replace(b'"query": "q"', b'"query": "\\ud800"'),
                      good.replace(b'"after": null', b'"after": null, "extra": 0'),
                      good + good, good[:-1]):
            with patch.object(sys, "argv", ["cli", "screen-plan"]), patch.object(sys, "stdin") as stream, \
                    redirect_stdout(StringIO()) as out, redirect_stderr(StringIO()) as err:
                stream.buffer.read.return_value = value
                with self.assertRaises(SystemExit) as result:
                    cli.main()
                self.assertEqual((result.exception.code, out.getvalue(), err.getvalue()),
                                 (1, "", "Invalid intake plan. No work dispatched.\n"))
