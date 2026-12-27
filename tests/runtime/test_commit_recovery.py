"""Kill the isolated scheduler at SQLite's commit boundary, including a lost ack."""
from contextlib import closing
from math import log
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from trading_system.core import instant
from trading_system.runtime import result, workspace
from trading_system.runtime.book import Book
from trading_system.runtime.clock import et
from trading_system.runtime.engine import Engine
from trading_system.runtime.metrics import report
from trading_system.runtime.replay_request import ReplayRequest
from test_application import FIRST, LAST, SETTINGS, fill


def at(t):
    return et(FIRST, t).isoformat()


KEY = FIRST + "/0"
ISSUE = at("09:32:08")
MATURE = at("09:38:08")


class _CrashOnCommit:
    """Child only. No exception cleanup, rollback, close, or manual WAL checkpoint."""

    def __init__(self, db, target, phase):
        self.db, self.target, self.phase = db, target, phase

    def __getattr__(self, name):
        return getattr(self.db, name)

    def execute(self, sql, *args):
        if sql == "COMMIT":
            query = (
                "SELECT 1 FROM pending WHERE id=?"
                if self.target == "issue"
                else "SELECT 1 FROM labels WHERE topic='slot' AND id=?"
            )
            if self.db.execute(query, (KEY,)).fetchone():
                if self.phase == "before":
                    os._exit(81)
                self.db.execute(sql)
                os._exit(82)
        return self.db.execute(sql, *args)


def _prepare(book):
    engine = Engine(book, FIRST, LAST)
    book.select(at("00:00"), **SETTINGS)
    fill(engine, n=8)
    return engine


def _worker(folder, target, phase):
    # Only elapsed-time telemetry is constant so full chain heads are comparable.
    with closing(Book(folder, "fixture")) as book, patch(
        "trading_system.runtime.engine.monotonic", return_value=0
    ):
        book.verify()
        engine = _prepare(book)
        if phase != "resume":
            book.conn = _CrashOnCommit(book.conn, target, phase)
        engine.run(through=MATURE)
        book.verify()


def _head(book):
    counts = book.verify()
    return counts, book.conn.execute("SELECT version FROM seals ORDER BY seq DESC LIMIT 1").fetchone()[0]


class CommitRecovery(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        with closing(Book(self.home / "local", "local")) as local:
            local.select(at("00:00"), **dict(SETTINGS, minutes=6))
            self.original = _head(local)

    def _child(self, folder, target, phase):
        child = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                "import sys, test_commit_recovery as test; test._worker(*sys.argv[1:])",
                str(folder),
                target,
                phase,
            ],
            cwd=Path(__file__).resolve().parents[2],
            env=dict(os.environ, PYTHONPATH=os.pathsep.join(["src", "tests/runtime"])),
            timeout=45,
        )
        self.assertEqual(child.returncode, {"before": 81, "after": 82, "resume": 0}[phase])

    def _settled(self, book):
        def read(stamp):
            return result.project(book, stamp, symbol="AAA", day=FIRST, slot=0)

        self.assertEqual(read(at("09:32:07"))["status"], "missing")
        issued, settled = read(ISSUE), read(MATURE)
        self.assertEqual(issued["status"], "pending")
        self.assertIsNotNone(issued["points"][0]["model"]["mean_bps"])
        self.assertEqual(instant(issued["start"]), et(FIRST, "09:32"))
        self.assertEqual(instant(issued["end"]), et(FIRST, "09:38"))
        self.assertEqual(read(at("09:38:07"))["status"], "pending")
        self.assertIsNone(book.recorded("slot", KEY, at("09:38:07")))
        self.assertEqual((settled["status"], settled["label_at"]), ("mature", MATURE))
        self.assertEqual(issued["prediction_ref"], settled["prediction_ref"])
        self.assertEqual([key for key, _, _ in book.rows("slot", MATURE, labeled=True)], [KEY])
        expected = 10000 * log(settled["prices"]["last"]["close"] / issued["input_bars"][0]["close"])
        self.assertAlmostEqual(settled["points"][0]["actual_bps"], expected)
        review = report(book, FIRST, FIRST, MATURE)
        counts = review["counts"]
        self.assertEqual((counts["checked"], counts["issued"], counts["labeled"]), (4, 4, 1))
        self.assertEqual(review["six_minutes"]["model"]["n"], 1)
        self.assertEqual((counts["paired_days"], review["live_shadow_days"]), (0, 0))
        self.assertFalse(review["production"] or review["orders"])
        return settled

    def test_process_loss_before_commit_and_after_commit_before_ack(self):
        heads = {}
        with closing(Book(self.home / "continuous", "fixture")) as book, patch(
            "trading_system.runtime.engine.monotonic", return_value=0
        ):
            engine = _prepare(book)
            for target, before, after in (
                ("issue", at("09:32:07"), ISSUE),
                ("label", at("09:38:07"), MATURE),
            ):
                engine.run(through=before)
                heads[target, "before"] = _head(book)
                self.assertIsNone(book.recorded("slot", KEY, MATURE))
                engine.run(through=after)
                heads[target, "after"] = _head(book)
            expected = self._settled(book)

        for (target, phase), prefix in heads.items():
            with self.subTest(target=target, phase=phase):
                folder = self.home / (target + "-" + phase)
                self._child(folder, target, phase)
                with closing(Book(folder, "fixture")) as book:
                    self.assertEqual(_head(book), prefix)
                for _ in range(2):
                    self._child(folder, target, "resume")
                    with closing(Book(folder, "fixture", readonly=True)) as book:
                        self.assertEqual(_head(book), heads["label", "after"])
                        self.assertEqual(self._settled(book), expected)
                with closing(Book(self.home / "local", "local", readonly=True)) as local:
                    self.assertEqual(_head(local), self.original)

    def test_closed_session_resume_uses_frozen_selection_and_plan_clock(self):
        # Fixture bars are forbidden in replay. Test the actual request boundary separately.
        run = "study-20261127-AAA-0123456789abcdef"
        frozen = dict(SETTINGS, minutes=6)
        workspace.replay(
            self.home,
            run,
            settings=frozen,
            start="2026-11-14",
            end=FIRST,
            as_of=at("13:00:01"),
            stop=lambda: True,
        )
        with closing(Book(self.home / "local", "local")) as local:
            local.select(at("13:01"), **dict(SETTINGS, symbol="FFF"))
            changed = _head(local)
        for clock, reason in (("12:59:59", "NOT_CLOSED"), ("13:00:00", "REPLAY_DATES")):
            request = ReplayRequest(self.home, None, False, lambda: et(FIRST, clock), Event())
            with self.assertRaisesRegex(ValueError, reason):
                request.start(dict(resume=run))
        request = ReplayRequest(self.home, None, False, lambda: et(FIRST, "13:02"), Event())
        self.assertEqual(request.options()["settings"]["symbol"], "FFF")
        self.assertEqual(request.start(dict(resume=run))["symbol"], "AAA")
        request.close()
        task = request.options()["task"]
        self.assertEqual(task["status"], "done", task)
        with closing(Book(self.home / "replays" / run, "replay", readonly=True)) as book:
            book.verify()
            self.assertEqual(book.read("daily", FIRST)["settings"], frozen)
        with closing(Book(self.home / "local", "local", readonly=True)) as local:
            self.assertEqual(_head(local), changed)
