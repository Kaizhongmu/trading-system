"""Small boundary probes, using opaque routing tokens only."""
import ast
import unittest
from pathlib import Path

from trading_system import core
from trading_system.__main__ import prepare, match
from trading_system.core import canonical, decode, instant, validate
from trading_system.intake import disposition, EvidenceIndex


class Intake(unittest.TestCase):
    def test_strict_clock(self):
        t = "2026-11-01T01:30:00"
        self.assertLess(instant(t + "-04:00"), instant(t + "-05:00"))
        self.assertEqual(instant(t + "-04:00"), instant("2026-11-01T05:30:00Z"))
        for bad in (t, t + "-00:00", t + ".0000001Z", "2026-03-08T02:30:00-05:00",
                    t + "+24:01", t + "Z\n"):
            with self.assertRaises(ValueError):
                instant(bad)

    def test_derived_clock_after_information_cutoff(self):
        from trading_system.observations import _derived_clock
        t = [f"2000-01-01T00:00:0{i}Z" for i in range(5)]
        _derived_clock(instant(t[0]), instant(t[1]), t[2], t[3], instant(t[4]))
        for i in range(4):
            v = list(t)
            v[i:i+2] = v[i:i+2][::-1]
            with self.assertRaises(ValueError):
                _derived_clock(instant(v[0]), instant(v[1]), v[2], v[3], instant(v[4]))

    def test_research_timeline(self):
        from trading_system.observations import _research_clock
        early, end = "2000-01-01T00:00:00Z", "2000-01-01T00:00:01Z"
        _research_clock(instant(end), early, [early], [early])
        for source, filing in [(early, end), (end, early), (early, None)]:
            with self.assertRaises(ValueError):
                _research_clock(instant(end), early, [source], [filing])

    def test_ambiguous_json(self):
        for raw in (b'{"a":1,"a":2}', b'{"a":Infinity}', b'{"a":1e9999}',
                    b'{"a":[{"a":1,"a":2}]}', b'[]', b'{"a":NaN}'):
            with self.assertRaises(ValueError):
                decode(raw)
        with self.assertRaises(ValueError):
            validate("../news.article", {})

    def test_publication_and_body(self):
        t = "2000-01-01T00:00:00Z"
        for level in ("lead", "headline"):
            self.assertEqual(disposition("exact", t, level, verified=True), "lead")
        for extra in (dict(related=True), dict(duplicate=True), dict(conflict=True)):
            self.assertEqual(disposition("exact", t, "body", verified=True, **extra), "pending")
        self.assertEqual(disposition("exact", t, "body"), "pending")
        self.assertEqual(disposition("exact", t, "body", verified=True), "evidence")
        with self.assertRaises(ValueError):
            disposition("unknown", t, "body")

    def test_no_release_on_empty_input(self):
        t = "2000-01-01T00:00:00Z"
        index = EvidenceIndex([], cutoff=t, frozen_at=t, verified_bodies=(),
                              conflicts=(), authorized_sources=())
        self.assertFalse(index.report["delivery"])
        with self.assertRaises(ValueError):
            index.require("", t)
        with self.assertRaises(ValueError):
            index.registration("", t)
        with self.assertRaises(ValueError):
            prepare(b'{"requests":[]}')

    def test_plan_keeps_positions_and_no_content(self):
        opts = dict(publisher="P", channel="C", target_ref="X", state_ref="S", version_ref="V")
        requests = [dict(opts, origin=str(i)) for i in range(3)]
        requests[1]["version_ref"] = None
        plan = prepare(canonical({"requests": requests}))
        self.assertEqual(plan, {"requested": 3, "planned_reads": 2, "foreground_serial": [],
                                "other": [[0, 2], [1]], "delivered": False})
        with self.assertRaises(ValueError):
            prepare(canonical({"requests": requests * 2}))

    def test_unconfirmed_screen_never_proves_empty(self):
        keys = dict(origin="A", publisher="P", title="T", state_ref="S")
        data = {"targets": [keys], "cards": [], "screen_ref": "R"}
        report = match(canonical(data))
        self.assertEqual(report["missing"], [0])
        self.assertFalse(report["coverage_verified"])
        data["cards"].append(dict(publisher="P", title="T", target_ref="X"))
        data["targets"].append(dict(keys, origin="B"))
        self.assertEqual(match(canonical(data))["matches"], [[0, 1]])

    def test_errors_do_not_echo_inputs(self):
        from contextlib import redirect_stderr
        from io import StringIO
        parser = core.SafeParser()
        parser.add_argument("--count", type=int)
        output = StringIO()
        with redirect_stderr(output), self.assertRaises(SystemExit):
            parser.parse_args(["--count", "sensitive-marker"])
        self.assertNotIn("sensitive-marker", output.getvalue())

    def test_label_import_isolation(self):
        for path in Path(core.__file__).parent.glob("*.py"):
            if path.stem == "labels":
                continue
            for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(n, (ast.Import, ast.ImportFrom)):
                    names = [getattr(n, "module", "") or ""] + [a.name for a in n.names]
                    self.assertNotIn("labels", [v.split(".")[-1] for v in names], path.stem)
